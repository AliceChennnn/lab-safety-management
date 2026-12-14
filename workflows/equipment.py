"""Foreground B06 writes. Only trusted entry points supply RequestContext."""
from contextlib import suppress
from dataclasses import replace

from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput,
    PostCommitError, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from equipment import services
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from notice import services as notice
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader
from org.selectors import get_effective_leader_user_ids


_REVIEW = (Action.EQUIPMENT_POLICY_APPROVED, Action.EQUIPMENT_POLICY_REJECTED)
_CREATE = (Action.EQUIPMENT_CREATED, Action.EQUIPMENT_CATEGORY_CREATED)
_POLICY_ACTION = {
    "PENDING": Action.EQUIPMENT_POLICY_SUBMITTED,
    "APPROVED": Action.EQUIPMENT_POLICY_APPROVED,
    "REJECTED": Action.EQUIPMENT_POLICY_REJECTED,
    "INVALIDATED": Action.EQUIPMENT_POLICY_INVALIDATED,
}


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _lock_targets(request_ctx, lab_id, action, fields):
    if not _valid_id(lab_id):
        raise InvalidInput()
    for key in ("request_id", "category_id", "equipment_id"):
        if key in fields and not _valid_id(fields[key]):
            raise InvalidInput()
    ids = {request_ctx.actor_id}
    if action in _CREATE:
        # Include disabled formal leaders in the lock plan. They still preclude the exception.
        ids.update(LabMembership.objects.filter(
            lab_id=lab_id, role=LabMembership.Role.LEADER, status=LabMembership.Status.ACTIVE,
        ).values_list("user_id", flat=True))
    if action in _REVIEW:
        requests = EquipmentPolicyRequest.objects.filter(lab_id=lab_id, pk=fields["request_id"])
        ids.update(requests.values_list("requested_by_id", flat=True))

    lock_users(user_ids=ids)
    lock_session(request_ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    list(LabMembership.objects.select_for_update().filter(
        lab_id=lab_id, user_id__in=ids,
    ).order_by("pk").values_list("pk", flat=True))
    target = None
    category_id = fields.get("category_id")
    if action in _REVIEW:
        target = requests.select_for_update().first()
        if target and isinstance(target.proposed_changes, dict):
            category_id = target.proposed_changes.get("category_id")
    elif action is Action.EQUIPMENT_EDITED:
        target = Equipment.objects.select_for_update().filter(lab_id=lab_id, pk=fields["equipment_id"]).first()
        if target:
            category_id = target.category_id
    if _valid_id(category_id):
        category = EquipmentCategory.objects.select_for_update().filter(lab_id=lab_id, pk=category_id).first()
        if action is Action.EQUIPMENT_CATEGORY_EDITED:
            target = category
    return ids, target


def _record(ctx, action, target_type, pk, after, before=None):
    log = audit.record_event(ctx=ctx, action=action, target_type=target_type, target_id=pk,
                             result=Result.SUCCESS, before_data=before, after_data=after)
    if log is None:
        raise ServiceUnavailable()


def _complete_policy(ctx, action, row, target, locked):
    pending = action in _CREATE
    if pending:
        if (row.status != "PENDING" or row.requested_by_id != ctx.actor_id or row.created_at != ctx.now):
            raise StateConflict()
        recipients = [pk for pk in get_effective_leader_user_ids(ctx.lab_id) if pk != ctx.actor_id]
    else:
        if (target.pk != row.pk or target.requested_by_id != row.requested_by_id
                or target.status != "PENDING" or row.status == "PENDING"):
            raise StateConflict()
        if row.status != "INVALIDATED" and (
            _POLICY_ACTION[row.status] != action or row.reviewed_by_id != ctx.actor_id or row.reviewed_at != ctx.now
        ):
            raise StateConflict()
        recipients = [row.requested_by_id]
    if not recipients or not locked.issuperset(recipients):
        raise StateConflict()
    event = _POLICY_ACTION[row.status]
    after = {"status": row.status}
    if row.status == "APPROVED":
        model = EquipmentCategory if row.target_type == "CATEGORY" else Equipment
        created = model.objects.filter(lab_id=ctx.lab_id, pk=row.target_id).first()
        if created is None or _creation_values(created) != target.proposed_changes:
            raise StateConflict()
        after["target_id"] = row.target_id
    _record(ctx, event, "EQUIPMENT_POLICY_REQUEST", row.pk, after, None if pending else {"status": "PENDING"})
    suffix = "1:submitted" if pending else f"2:{row.status.lower()}"
    key = f"equipment_policy_request:{row.pk}:{suffix}"
    deliveries = notice.create_notifications(
        recipient_ids=recipients, event_type=event.value, event_key=key, data={}, ctx=replace(ctx, event_key=key),
        target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk,
    )
    if [item.recipient_id for item in deliveries] != recipients:
        raise notice.NotificationContractError("Incomplete equipment notifications.")


def _creation_values(row):
    if isinstance(row, EquipmentCategory):
        names = ("name", "description", "requires_qualification", "approval_mode", "training_requirement")
    else:
        names = ("name", "description", "asset_code", "category_id", "location", "model")
    return {name: getattr(row, name) for name in names}


def _complete(ctx, action, result, target, locked, fields):
    category_action = action in (Action.EQUIPMENT_CATEGORY_CREATED, Action.EQUIPMENT_CATEGORY_EDITED)
    model = EquipmentCategory if category_action else Equipment
    if action in _REVIEW or (action in _CREATE and isinstance(result, EquipmentPolicyRequest)):
        model = EquipmentPolicyRequest
    if not isinstance(result, model) or not _valid_id(result.pk):
        raise StateConflict()
    row = model.objects.filter(pk=result.pk, lab_id=ctx.lab_id).first()
    if row is None:
        raise StateConflict()
    if action in _CREATE:
        expected = {key: value for key, value in fields.items() if key != "reason"}
        expected["name"] = expected["name"].strip()
        if isinstance(row, EquipmentPolicyRequest):
            if row.proposed_changes != expected or row.reason != fields["reason"].strip():
                raise StateConflict()
        elif _creation_values(row) != expected:
            raise StateConflict()
    if isinstance(row, EquipmentPolicyRequest):
        _complete_policy(ctx, action, row, target, locked)
        return row
    category = isinstance(row, EquipmentCategory)
    target_type = "EQUIPMENT_CATEGORY" if category else "EQUIPMENT"
    if action in _CREATE:
        policy = row if category else EquipmentCategory.objects.get(pk=row.category_id, lab_id=ctx.lab_id)
        after = {
            "requires_qualification": policy.requires_qualification,
            "approval_path": "DIRECT" if policy.requires_qualification else "SOLE_LEADER",
            "reason": fields["reason"].strip(),
        }
        if category:
            after["approval_mode"] = policy.approval_mode
        else:
            after.update(category_id=row.category_id, status=row.status, booking_open=row.booking_open)
    else:
        if row.pk != target.pk or type(target) is not type(row):
            raise StateConflict()
        names = ("name", "description") if category else ("name", "location", "description")
        after = {"changed_fields": [name for name in names if getattr(target, name) != getattr(row, name)]}
    _record(ctx, action, target_type, row.pk, after)
    return row


def _unsuccessful(request_ctx, identity, action, error):
    if identity is None or isinstance(error, AuthRequired):
        identity = DeniedAuditContext(None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, timezone.now(),
                                      request_ctx.request_id, request_ctx.source_ip)
    if isinstance(error, ExpectedBusinessError):
        result, reason = Result.DENIED, error.code
    elif isinstance(error, TransactionManagementError):
        result, reason = Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR"
    else:
        result, reason = Result.FAILED, "SERVICE_UNAVAILABLE"
    audit.record_denial(ctx=identity, action=action, result=result, reason_code=reason)


def _run(request_ctx, lab_id, action, service, **fields):
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    receipt = identity = None
    try:
        with business_transaction(request_id=request_ctx.request_id) as receipt:
            locked, target = _lock_targets(request_ctx, lab_id, action, fields)
            now = timezone.now()
            user = revalidate_session(request_ctx, now=now)
            role = ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
            identity = DeniedAuditContext(user.pk, role, Scope.PLATFORM, None, now,
                                          request_ctx.request_id, request_ctx.source_ip)
            if user.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            require_lab_leader(user.pk, lab_id)
            if action not in _CREATE and target is None:
                raise ResourceNotFound()
            if action in _REVIEW and target.requested_by_id not in locked:
                raise StateConflict()
            ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                                   request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
            with business_savepoint():
                refresh_locked_session(request_ctx, now=now)
                result = service(ctx=ctx, **fields)
                return _complete(ctx, action, result, target, locked, fields)
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        if ((receipt is None and not isinstance(error, TransactionManagementError))
                or (receipt is not None and receipt.outcome is TransactionOutcome.ROLLED_BACK)):
            with suppress(Exception):
                _unsuccessful(request_ctx, identity, action, error)
        raise


def create_category(*, request_ctx, lab_id, name, requires_qualification, reason, approval_mode="AUTO",
                    description="", training_requirement=""):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_CATEGORY_CREATED, services.create_category,
                name=name, requires_qualification=requires_qualification, reason=reason, approval_mode=approval_mode,
                description=description, training_requirement=training_requirement)


def add_equipment(*, request_ctx, lab_id, category_id, name, asset_code, reason, model="", location="", description=""):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_CREATED, services.add_equipment, category_id=category_id,
                name=name, asset_code=asset_code, reason=reason, model=model, location=location, description=description)


def edit_category_details(*, request_ctx, lab_id, category_id, name, description):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_CATEGORY_EDITED, services.edit_category_details,
                category_id=category_id, name=name, description=description)


def edit_equipment_details(*, request_ctx, lab_id, equipment_id, name, location, description):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_EDITED, services.edit_equipment_details,
                equipment_id=equipment_id, name=name, location=location, description=description)


def approve_creation_request(*, request_ctx, lab_id, request_id):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_POLICY_APPROVED, services.approve_creation_request,
                request_id=request_id)


def reject_creation_request(*, request_ctx, lab_id, request_id, reason):
    return _run(request_ctx, lab_id, Action.EQUIPMENT_POLICY_REJECTED, services.reject_creation_request,
                request_id=request_id, reason=reason)
