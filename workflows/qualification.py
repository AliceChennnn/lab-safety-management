"""M2.B11 first-qualification workflows.

Each entry point owns the outer business transaction: the global write lock, the
necessary User rows in primary-key order, the current Session, the laboratory and
its membership rows, and finally the real request, grant and category rows.
Identity, membership, leader role and the actual business objects are revalidated
afterwards and the service time is sampled there. Business change, success audit,
required notification and the legal Session renewal share one savepoint, so any
failure rolls the whole operation back.
"""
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
from equipment.models import EquipmentCategory
from notice import services as notice
from org.models import Lab, LabMembership
from org.permissions import require_lab_member
from org.selectors import get_effective_leader_user_ids
from qualification import services
from qualification.models import Qualification, QualificationRequest


# A pending request is always handled manually by another effective local leader.
_REVIEW = (Action.QUALIFICATION_APPROVED, Action.QUALIFICATION_REJECTED)
_ID_FIELDS = ("request_id", "category_id", "beneficiary_membership_id")


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _lock_targets(request_ctx, lab_id, action, fields):
    """Take the public lock order and return the locked identity and objects."""
    if not _valid_id(lab_id):
        raise InvalidInput()
    for key in _ID_FIELDS:
        if key in fields and not _valid_id(fields[key]):
            raise InvalidInput()
    users = {request_ctx.actor_id}
    if action is Action.QUALIFICATION_SUBMITTED:
        # Every effective leader receives the review request, so all are lock-plan members.
        users.update(get_effective_leader_user_ids(lab_id))
    requests = candidate = None
    if action in _REVIEW:
        requests = QualificationRequest.objects.filter(
            pk=fields["request_id"], beneficiary_membership__lab_id=lab_id, category__lab_id=lab_id,
        )
        # The beneficiary identity is read before locking only to plan the lock set.
        candidate = requests.values_list("beneficiary_membership__user_id", flat=True).first()
    elif action is Action.QUALIFICATION_GRANTED:
        candidate = LabMembership.objects.filter(
            pk=fields["beneficiary_membership_id"], lab_id=lab_id,
        ).values_list("user_id", flat=True).first()
    if candidate is not None:
        users.add(candidate)
    try:
        locked = lock_users(user_ids=users)
    except ResourceNotFound:
        # A revoked account that no longer exists cannot hold a verified identity.
        if not User.objects.filter(pk=request_ctx.actor_id).exists():
            raise AuthRequired() from None
        raise
    lock_session(request_ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    # Lock every planned membership row in primary-key order before the business rows.
    locked_memberships = list(LabMembership.objects.select_for_update().filter(
        lab_id=lab_id, user_id__in=users,
    ).order_by("pk").values_list("pk", "user_id"))
    request = requests.select_for_update().first() if requests is not None else None
    if request is not None:
        # The stored beneficiary must still be the planned account of this laboratory.
        if request.beneficiary_membership.user_id != candidate or candidate not in locked:
            raise StateConflict()
        if (request.beneficiary_membership_id, candidate) not in locked_memberships:
            raise StateConflict()
    category_id = request.category_id if request is not None else fields.get("category_id")
    if category_id is not None:
        # Lock the real category so a concurrent policy or training change cannot slip in.
        EquipmentCategory.objects.select_for_update().filter(pk=category_id, lab_id=lab_id).first()
    return locked, request, candidate


def _publish(ctx, action, target_type, target_id, before, after, recipients, event_key, locked):
    """Write the success audit and the required notification inside the savepoint."""
    if not recipients or any(user_id not in locked for user_id in recipients):
        # Never append a User lock after the lock plan; refuse an unplanned recipient.
        raise StateConflict()
    log = audit.record_event(ctx=ctx, action=action, target_type=target_type, target_id=target_id,
                             result=Result.SUCCESS, before_data=before, after_data=after)
    if log is None:
        raise ServiceUnavailable()
    sent = notice.create_notifications(recipient_ids=recipients, event_type=action.value, event_key=event_key,
                                       data={}, ctx=replace(ctx, event_key=event_key),
                                       target_type=target_type, target_id=target_id)
    if [row.recipient_id for row in sent] != recipients:
        raise notice.NotificationContractError("Incomplete qualification notifications.")


def _load_request(ctx, pk):
    return QualificationRequest.objects.filter(
        pk=pk, beneficiary_membership__lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
    ).select_related("beneficiary_membership").first()


def _complete_submission(ctx, result, locked, fields):
    row = _load_request(ctx, result.pk) if isinstance(result, QualificationRequest) else None
    if (row is None or row.status != "PENDING" or row.requested_by_id != ctx.actor_id
            or row.beneficiary_membership.user_id != ctx.actor_id
            or row.category_id != fields["category_id"] or row.created_at != ctx.now):
        raise StateConflict()
    _publish(ctx, Action.QUALIFICATION_SUBMITTED, "QUALIFICATION_REQUEST", row.pk, None,
             {"status": "PENDING"}, get_effective_leader_user_ids(ctx.lab_id),
             f"qualification_request:{row.pk}:1:submitted", locked)
    return row


def _complete_review(ctx, action, result, before, locked, candidate):
    row = _load_request(ctx, result.pk) if isinstance(result, QualificationRequest) else None
    expected_status = "APPROVED" if action is Action.QUALIFICATION_APPROVED else "REJECTED"
    if (row is None or before is None or before.pk != row.pk or before.status != "PENDING"
            or row.beneficiary_membership.user_id != candidate
            or row.beneficiary_membership_id != before.beneficiary_membership_id
            or row.category_id != before.category_id or row.status != expected_status
            or row.reviewed_by_id != ctx.actor_id or row.reviewed_at != ctx.now
            # First acquisition is self-service only, even though a leader reviews it.
            or row.requested_by_id != candidate):
        raise StateConflict()
    after = {"status": expected_status}
    if action is Action.QUALIFICATION_APPROVED:
        grant = Qualification.objects.filter(
            pk=row.granted_qualification_id, membership_id=row.beneficiary_membership_id,
            category_id=row.category_id, granted_by_id=ctx.actor_id, granted_at=ctx.now, status="ACTIVE",
        ).first()
        if grant is None or grant.training_version != row.expected_training_version:
            raise StateConflict()
        after["qualification_id"] = grant.pk
    _publish(ctx, action, "QUALIFICATION_REQUEST", row.pk, {"status": "PENDING"}, after, [candidate],
             f"qualification_request:{row.pk}:2:{expected_status.lower()}", locked)
    return row


def _complete_grant(ctx, result, locked, fields, candidate):
    row = (
        Qualification.objects.filter(pk=result.pk, membership__lab_id=ctx.lab_id, category__lab_id=ctx.lab_id)
        .filter(membership__user_id=candidate).first()
        if isinstance(result, Qualification) else None
    )
    if (row is None or row.membership_id != fields["beneficiary_membership_id"]
            or row.category_id != fields["category_id"] or row.granted_by_id != ctx.actor_id
            or row.granted_at != ctx.now or row.status != "ACTIVE"):
        raise StateConflict()
    _publish(ctx, Action.QUALIFICATION_GRANTED, "QUALIFICATION", row.pk, None, {"status": "ACTIVE"},
             [candidate], f"qualification:{row.pk}:1:granted", locked)
    return row


def _complete(ctx, action, result, before, locked, fields, candidate):
    if action is Action.QUALIFICATION_SUBMITTED:
        return _complete_submission(ctx, result, locked, fields)
    if action in _REVIEW:
        return _complete_review(ctx, action, result, before, locked, candidate)
    return _complete_grant(ctx, result, locked, fields, candidate)


def _record_failure(request_ctx, identity, action, error):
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
            locked, request, candidate = _lock_targets(request_ctx, lab_id, action, fields)
            now = timezone.now()
            user = revalidate_session(request_ctx, now=now)
            role = (ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN
                    else ActorRole.BUSINESS_USER)
            identity = DeniedAuditContext(user.pk, role, Scope.PLATFORM, None, now,
                                          request_ctx.request_id, request_ctx.source_ip)
            if user.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            member = require_lab_member(user.pk, lab_id)
            if action in _REVIEW and request is None:
                raise ResourceNotFound()
            ctx = OperationContext(user.pk, ActorRole(member.role), Scope.LAB, lab_id, now,
                                   request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
            with business_savepoint():
                refresh_locked_session(request_ctx, now=now)
                result = service(ctx=ctx, **fields)
                return _complete(ctx, action, result, request, locked, fields, candidate)
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        if ((receipt is None and not isinstance(error, TransactionManagementError))
                or (receipt is not None and receipt.outcome is TransactionOutcome.ROLLED_BACK)):
            with suppress(Exception):
                _record_failure(request_ctx, identity, action, error)
        raise


def submit_qualification_request(*, request_ctx, lab_id, category_id, trainer, training_date, training_evidence,
                                 requested_expires_at=None):
    return _run(request_ctx, lab_id, Action.QUALIFICATION_SUBMITTED, services.submit_qualification_request,
                category_id=category_id, trainer=trainer, training_date=training_date,
                training_evidence=training_evidence, requested_expires_at=requested_expires_at)


def approve_qualification_request(*, request_ctx, lab_id, request_id):
    return _run(request_ctx, lab_id, Action.QUALIFICATION_APPROVED, services.approve_qualification_request,
                request_id=request_id)


def reject_qualification_request(*, request_ctx, lab_id, request_id, review_reason):
    return _run(request_ctx, lab_id, Action.QUALIFICATION_REJECTED, services.reject_qualification_request,
                request_id=request_id, review_reason=review_reason)


def grant_qualification(*, request_ctx, lab_id, beneficiary_membership_id, category_id, trainer, training_date,
                        training_evidence, expires_at=None):
    return _run(request_ctx, lab_id, Action.QUALIFICATION_GRANTED, services.grant_qualification,
                beneficiary_membership_id=beneficiary_membership_id, category_id=category_id, trainer=trainer,
                training_date=training_date, training_evidence=training_evidence, expires_at=expires_at)