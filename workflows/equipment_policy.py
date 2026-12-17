"""B02 foreground equipment policy and ordinary archive workflows."""
from dataclasses import replace

from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint, business_transaction, lock_users
from equipment import policy, services
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from notice import services as notice
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader
from org.selectors import get_effective_leader_user_ids
from qualification.models import Qualification, QualificationRequest
from qualification.selectors import is_qualification_requirement_satisfied
from reservation.models import Reservation
from reservation.validation import START_GRACE_PERIOD
from reservation.selectors import list_unstarted_reservation_details
from reservation.services import cancel_unstarted_reservations
from usage.models import ActiveUsage, UsageRecord
from usage.selectors import list_actual_usage_details

from .qualification_expiry import process_due_qualifications
from .reservation_expiry import process_due_reservations
from .usage_overdue import mark_usage_anomalies_with_events


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _success(ctx, action, target_type, pk, after, before=None, reason=""):
    log = audit.record_event(
        ctx=ctx, action=action, target_type=target_type, target_id=pk,
        result=Result.SUCCESS, reason_code=reason, before_data=before, after_data=after,
    )
    if log is None:
        raise ServiceUnavailable()
    return log


def _notify(ctx, recipient_id, event_type, key, target_type, target_id, data=None):
    record = notice.create_notification(
        recipient_id=recipient_id, event_type=event_type, event_key=key, data=data or {},
        ctx=replace(ctx, event_key=key), target_type=target_type, target_id=target_id,
    )
    if record.recipient_id != recipient_id:
        raise ServiceUnavailable()


def _pre_expire(kind, target_id):
    """Commit independent natural expiry facts before the user's rejectable savepoint."""
    now = timezone.now()
    if kind in policy._CATEGORY_KINDS:
        category = EquipmentCategory.objects.filter(pk=target_id).first()
        if category is None:
            return
        while True:
            ids = list(Qualification.objects.filter(
                category_id=target_id, category__lab_id=category.lab_id,
                status=Qualification.Status.ACTIVE, expires_at__isnull=False, expires_at__lte=now,
            ).order_by("pk").values_list("pk", flat=True)[:100])
            if not ids:
                break
            process_due_qualifications(lab_id=category.lab_id, qualification_ids=ids)
        lab_id = category.lab_id
        scope = {"category_id": target_id}
    else:
        equipment = Equipment.objects.filter(pk=target_id).first()
        if equipment is None:
            return
        scope = {"equipment_id": target_id}
        lab_id = equipment.lab_id
    while True:
        details = list_unstarted_reservation_details(lab_id=lab_id, **scope, limit=100)
        due = [
            row["id"] for row in details
            if (row["status"] == Reservation.Status.PENDING and row["start_at"] <= now)
            or (row["status"] == Reservation.Status.APPROVED
                and row["start_at"] + START_GRACE_PERIOD <= now)
        ]
        if not due:
            break
        if not process_due_reservations(lab_id=lab_id, reservation_ids=due):
            break


def _lock_scope(request_ctx, lab_id, *, request_id=None, target_id=None):
    if not _valid_id(lab_id):
        raise InvalidInput()
    ids = set(LabMembership.objects.filter(lab_id=lab_id).values_list("user_id", flat=True))
    ids.add(request_ctx.actor_id)
    request_row = None
    if request_id is not None:
        request_row = EquipmentPolicyRequest.objects.filter(pk=request_id, lab_id=lab_id).first()
        if request_row:
            ids.add(request_row.requested_by_id)
    lock_users(user_ids=ids)
    lock_session(request_ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    list(LabMembership.objects.select_for_update().filter(
        lab_id=lab_id, user_id__in=ids,
    ).order_by("pk").values_list("pk", flat=True))
    if request_row:
        request_row = EquipmentPolicyRequest.objects.select_for_update().get(pk=request_row.pk)
    return ids, request_row


def _related_scope(ctx, result):
    if result.target_type == EquipmentPolicyRequest.Target.CATEGORY:
        return {"category_id": result.target_id}
    return {"equipment_id": result.target_id}


def _cancel_for_policy(ctx, result):
    cancel_all = result.kind in (
        EquipmentPolicyRequest.Kind.CHANGE_TRAINING,
        EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY,
    ) or (
        result.kind is EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION
        and result.before.get("requires_qualification") is False
        and result.after.get("requires_qualification") is True
    )
    if not cancel_all:
        return
    rows = list_unstarted_reservation_details(lab_id=ctx.lab_id, **_related_scope(ctx, result), limit=100)
    ids = [row["id"] for row in rows]
    if not ids:
        return
    cancelled = cancel_unstarted_reservations(reservation_ids=ids, reason_code="POLICY_CHANGED", ctx=ctx)
    if cancelled != ids:
        raise ServiceUnavailable()
    owners = dict(LabMembership.objects.filter(pk__in={row["membership_id"] for row in rows})
                  .values_list("pk", "user_id"))
    for row in rows:
        _success(
            ctx, Action.RESERVATION_CANCELLED, "RESERVATION", row["id"],
            {"status": Reservation.Status.CANCELLED},
            {"status": row["status"]}, reason="POLICY_CHANGED",
        )
        _notify(
            ctx, owners[row["membership_id"]], "RESERVATION_CANCELLED",
            f"reservation:{row['id']}:1:cancelled", "RESERVATION", row["id"],
        )


def _finish_qualifications(ctx, result):
    for pk in sorted(result.qualification_ids):
        grant = Qualification.objects.select_related("membership").filter(pk=pk, category__lab_id=ctx.lab_id).first()
        if grant is None:
            raise ServiceUnavailable()
        _success(
            ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", pk,
            {"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
            {"status": "ACTIVE"},
        )
        _notify(
            ctx, grant.membership.user_id, "QUALIFICATION_INVALIDATED",
            f"qualification:{pk}:2:invalidated", "QUALIFICATION", pk,
        )
    for pk in sorted(result.qualification_request_ids):
        req = QualificationRequest.objects.filter(pk=pk, category__lab_id=ctx.lab_id).first()
        if req is None:
            raise ServiceUnavailable()
        _success(
            ctx, Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", pk,
            {"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
            {"status": "PENDING"},
        )
        _notify(
            ctx, req.requested_by_id, "QUALIFICATION_REQUEST_INVALIDATED",
            f"qualification_request:{pk}:2:invalidated", "QUALIFICATION_REQUEST", pk,
        )


def _recheck_usages(ctx, result):
    if not (
        result.kind in (
            EquipmentPolicyRequest.Kind.CHANGE_TRAINING,
            EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION,
            EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY,
        )
    ):
        return
    rows = list_actual_usage_details(lab_id=ctx.lab_id, **_related_scope(ctx, result), limit=100)
    if not rows:
        return
    usage_ids = [row["id"] for row in rows]
    list(UsageRecord.objects.select_for_update().filter(pk__in=usage_ids).order_by("pk").values_list("pk", flat=True))
    list(ActiveUsage.objects.select_for_update().filter(usage_id__in=usage_ids).order_by("pk").values_list("pk", flat=True))
    lost = [
        row["id"] for row in rows
        if not is_qualification_requirement_satisfied(
            membership_id=row["membership_id"], equipment_id=row["equipment_id"], now=ctx.now,
        )
    ]
    if lost:
        mark_usage_anomalies_with_events(
            ctx=ctx, usage_ids=lost, anomaly_type="POLICY_CHANGED", occurred_at=ctx.now,
        )


def _complete_policy_request(ctx, result, *, action, before):
    row = result.request
    if row is None:
        # Sole-leader direct policy change.
        target_type = "EQUIPMENT_CATEGORY" if result.target_type == "CATEGORY" else "EQUIPMENT"
        _success(ctx, Action.EQUIPMENT_POLICY_CHANGED, target_type, result.target_id,
                 {"policy_version": result.after.get("policy_version")},
                 {"policy_version": result.before.get("policy_version")})
        return
    if action is Action.EQUIPMENT_POLICY_SUBMITTED:
        _success(ctx, action, "EQUIPMENT_POLICY_REQUEST", row.pk, {"status": "PENDING"})
        recipients = [pk for pk in get_effective_leader_user_ids(ctx.lab_id) if pk != ctx.actor_id]
        if not recipients:
            raise StateConflict("需有其他有效负责人审批策略变更。")
        key = f"equipment_policy_request:{row.pk}:1:submitted"
        deliveries = notice.create_notifications(
            recipient_ids=recipients, event_type=action.value, event_key=key, data={},
            ctx=replace(ctx, event_key=key), target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk,
        )
        if [item.recipient_id for item in deliveries] != recipients:
            raise ServiceUnavailable()
        return
    if row.status == "INVALIDATED":
        event = Action.EQUIPMENT_POLICY_INVALIDATED
        after = {"status": "INVALIDATED"}
    elif row.status == "REJECTED":
        event = Action.EQUIPMENT_POLICY_REJECTED
        after = {"status": "REJECTED"}
    else:
        event = Action.EQUIPMENT_POLICY_APPROVED
        after = {"status": "APPROVED", "target_id": row.target_id}
    _success(ctx, event, "EQUIPMENT_POLICY_REQUEST", row.pk, after, {"status": "PENDING"})
    key = f"equipment_policy_request:{row.pk}:2:{row.status.lower()}"
    _notify(ctx, row.requested_by_id, event.value, key, "EQUIPMENT_POLICY_REQUEST", row.pk)


def _run_policy(request_ctx, lab_id, *, kind, target_id, submit, value=None,
                rejection_reason=None, request_id=None):
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    if not _valid_id(target_id):
        raise InvalidInput()
    _pre_expire(kind, target_id)
    with business_transaction(request_id=request_ctx.request_id):
        _, request_row = _lock_scope(request_ctx, lab_id, request_id=request_id)
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if user.account_type != User.AccountType.BUSINESS:
            raise AccessDenied()
        require_lab_leader(user.pk, lab_id)
        if request_id is not None and (request_row is None or request_row.lab_id != lab_id):
            raise ResourceNotFound()
        ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                               request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
        with business_savepoint():
            refresh_locked_session(request_ctx, now=now)
            if submit:
                result = policy.submit_policy_change(
                    ctx=ctx, kind=kind, target_id=target_id, value=value, reason=rejection_reason,
                )
                action = Action.EQUIPMENT_POLICY_SUBMITTED
            else:
                result = policy.review_policy_change(
                    ctx=ctx, request_id=request_id, rejection_reason=rejection_reason,
                )
                action = Action.EQUIPMENT_POLICY_REJECTED if rejection_reason is not None else Action.EQUIPMENT_POLICY_APPROVED
                if result.request is not None and result.request.status == "INVALIDATED":
                    action = Action.EQUIPMENT_POLICY_INVALIDATED
            _complete_policy_request(ctx, result, action=action, before=None)
            if result.changed:
                _finish_qualifications(ctx, result)
                _cancel_for_policy(ctx, result)
                _recheck_usages(ctx, result)
            return result


def submit_policy_change(*, request_ctx, lab_id, kind, target_id, value, reason):
    return _run_policy(request_ctx, lab_id, kind=kind, target_id=target_id, submit=True,
                       value=value, rejection_reason=reason)


def approve_policy_change(*, request_ctx, lab_id, request_id, kind, target_id):
    return _run_policy(request_ctx, lab_id, kind=kind, target_id=target_id, submit=False,
                       request_id=request_id)


def reject_policy_change(*, request_ctx, lab_id, request_id, kind, target_id, reason):
    return _run_policy(request_ctx, lab_id, kind=kind, target_id=target_id, submit=False,
                       request_id=request_id, rejection_reason=reason)


def archive_equipment(*, request_ctx, lab_id, equipment_id):
    if not isinstance(request_ctx, RequestContext) or not _valid_id(lab_id) or not _valid_id(equipment_id):
        raise InvalidInput()
    equipment = Equipment.objects.filter(pk=equipment_id, lab_id=lab_id).first()
    if equipment is not None:
        if equipment.booking_open:
            while True:
                rows = list_unstarted_reservation_details(lab_id=lab_id, equipment_id=equipment_id, limit=100)
                if not rows:
                    break
                now = timezone.now()
                due = [r["id"] for r in rows if (
                    r["status"] == Reservation.Status.PENDING and r["start_at"] <= now
                ) or (
                    r["status"] == Reservation.Status.APPROVED
                    and r["start_at"] + Reservation.START_GRACE_PERIOD <= now
                )]
                if not due or not process_due_reservations(lab_id=lab_id, reservation_ids=due):
                    break
    with business_transaction(request_id=request_ctx.request_id):
        _lock_scope(request_ctx, lab_id, target_id=equipment_id)
        equipment = Equipment.objects.select_for_update().select_related("category").filter(
            pk=equipment_id, lab_id=lab_id,
        ).first()
        if equipment is None:
            raise ResourceNotFound()
        list_unstarted_reservation_details(lab_id=lab_id, equipment_id=equipment_id, limit=100)
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if user.account_type != User.AccountType.BUSINESS:
            raise AccessDenied()
        require_lab_leader(user.pk, lab_id)
        ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                               request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
        with business_savepoint():
            refresh_locked_session(request_ctx, now=now)
            before_status = equipment.status
            services.archive_equipment(ctx=ctx, equipment_id=equipment.pk)
            _success(ctx, Action.EQUIPMENT_ARCHIVED, "EQUIPMENT", equipment.pk,
                     {"status": "ARCHIVED", "booking_open": False}, {"status": before_status})
            rows = list_unstarted_reservation_details(lab_id=lab_id, equipment_id=equipment_id, limit=100)
            ids = [row["id"] for row in rows]
            if ids:
                cancelled = cancel_unstarted_reservations(reservation_ids=ids, reason_code="POLICY_CHANGED", ctx=ctx)
                if cancelled != ids:
                    raise ServiceUnavailable()
                owners = dict(LabMembership.objects.filter(pk__in={row["membership_id"] for row in rows})
                              .values_list("pk", "user_id"))
                for row in rows:
                    _success(ctx, Action.RESERVATION_CANCELLED, "RESERVATION", row["id"],
                             {"status": Reservation.Status.CANCELLED}, {"status": row["status"]},
                             reason="POLICY_CHANGED")
                    _notify(ctx, owners[row["membership_id"]], "RESERVATION_CANCELLED",
                            f"reservation:{row['id']}:1:cancelled", "RESERVATION", row["id"])
            return equipment