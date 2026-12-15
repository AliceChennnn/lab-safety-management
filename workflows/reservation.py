"""Authenticated reservation writes and their required audit and notifications."""

from dataclasses import replace

from audit import services as audit
from audit.models import Result
from audit.services import Action
from audit.reservation_contract import validate_reservation_fields
from common.exceptions import ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment, EquipmentCategory
from equipment.selectors import get_equipment_in_lab
from notice import services as notice
from org.selectors import get_effective_leader_user_ids
from reservation import services
from reservation.models import Reservation
from reservation.selectors import _UNSTARTED_STATUSES, _reservations_in_lab

from .c_context import (
    AuditAttempt, LockPlan, expire_in_scope, lab_operation, require_audit_actions, require_planned_users, valid_id,
)


def _device_reservations(lab_id, equipment_id):
    return tuple(_reservations_in_lab(lab_id).filter(
        equipment_id=equipment_id, status__in=_UNSTARTED_STATUSES,
    ).order_by("pk").values_list("pk", "membership__user_id"))


def _publish(ctx, reservation, *, action, before=None, include_method=False, reason_code=None,
             notice_event=None, recipients=(), purpose=None):
    after = {"status": str(reservation.status)}
    if include_method:
        after["approval_method"] = str(reservation.approval_method)
    written = audit.record_event(
        ctx=ctx, action=action, target_type="RESERVATION", target_id=reservation.pk,
        result=Result.SUCCESS, reason_code=reason_code, before_data=before, after_data=after,
    )
    if written is None:
        raise ServiceUnavailable()
    if notice_event is None:
        return
    if not recipients:
        raise notice.NotificationContractError("No eligible reservation notification recipient.")
    require_planned_users(*recipients)
    event_key = f"reservation:{reservation.pk}:1:{purpose}"
    sent = notice.create_notifications(
        recipient_ids=recipients, event_type=notice_event, event_key=event_key, data={},
        ctx=replace(ctx, event_key=event_key), target_type="RESERVATION", target_id=reservation.pk,
    )
    if [row.recipient_id for row in sent] != list(recipients):
        raise notice.NotificationContractError("Incomplete reservation notifications.")


def submit_reservation(*, request_ctx, lab_id, equipment_id, start_at, end_at) -> Reservation:
    valid_id(equipment_id)
    candidates = ()

    def plan(_actor_id):
        nonlocal candidates
        equipment = Equipment.objects.filter(
            pk=equipment_id, lab_id=lab_id, category__lab_id=lab_id,
        )
        candidates = _device_reservations(lab_id, equipment_id)
        users = {user_id for _, user_id in candidates}
        if equipment.filter(category__approval_mode=EquipmentCategory.ApprovalMode.MANUAL).exists():
            users.update(get_effective_leader_user_ids(lab_id))
        return LockPlan(
            user_ids=tuple(sorted(users)), equipment_ids=(equipment_id,),
            reservation_ids=tuple(pk for pk, _ in candidates),
        )

    with lab_operation(
        request_ctx=request_ctx, lab_id=lab_id, plan=plan,
        attempt=AuditAttempt(Action.RESERVATION_SUBMITTED),
    ) as ctx:
        get_equipment_in_lab(ctx.lab_id, equipment_id)
        expire_in_scope(ctx=ctx, reservation_ids=tuple(pk for pk, _ in candidates))
        with business_savepoint():
            require_audit_actions("RESERVATION_SUBMITTED")
            reservation = services.submit_reservation(
                equipment_id=equipment_id, start_at=start_at, end_at=end_at, ctx=ctx,
            )
            if reservation.status == Reservation.Status.PENDING:
                _publish(
                    ctx, reservation, action="RESERVATION_SUBMITTED", include_method=True,
                    notice_event="MANUAL_RESERVATION_SUBMITTED",
                    recipients=tuple(pk for pk in get_effective_leader_user_ids(ctx.lab_id) if pk != ctx.actor_id),
                    purpose="submitted",
                )
            else:
                _publish(ctx, reservation, action="RESERVATION_SUBMITTED", include_method=True)
            return reservation


def _existing_write(request_ctx, lab_id, reservation_id, *, operation, reason=None):
    valid_id(reservation_id)
    candidates = ()
    planned_target = None
    review = operation != "cancel"

    def plan(_actor_id):
        nonlocal candidates, planned_target
        planned_target = _reservations_in_lab(lab_id).filter(pk=reservation_id).values_list(
            "equipment_id", "membership_id", "membership__user_id",
        ).first()
        if planned_target is None:
            return LockPlan()
        equipment_id, _, owner_id = planned_target
        candidates = (
            _device_reservations(lab_id, equipment_id)
            if operation == "approve" else ((reservation_id, owner_id),)
        )
        user_ids = {user_id for _, user_id in candidates}
        user_ids.add(owner_id)
        reservation_ids = {pk for pk, _ in candidates}
        reservation_ids.add(reservation_id)
        return LockPlan(user_ids=tuple(sorted(user_ids)), equipment_ids=(equipment_id,),
                        reservation_ids=tuple(sorted(reservation_ids)))

    action = {
        "approve": Action.RESERVATION_APPROVED,
        "reject": Action.RESERVATION_REJECTED,
        "cancel": Action.RESERVATION_CANCELLED,
    }[operation]
    attempt = AuditAttempt(action)
    with lab_operation(
        request_ctx=request_ctx, lab_id=lab_id, plan=plan, attempt=attempt,
    ) as ctx:
        target = services.require_reservation_access(reservation_id, ctx=ctx, review=review)
        owner_id = target.membership.user_id
        if (target.equipment_id, target.membership_id, owner_id) != planned_target:
            raise ServiceUnavailable()
        require_planned_users(owner_id)
        attempt.target_type, attempt.target_id = "RESERVATION", target.pk
        expired_ids = expire_in_scope(ctx=ctx, reservation_ids=tuple(pk for pk, _ in candidates))
        with business_savepoint():
            allowed = (Reservation.Status.PENDING,) if review else _UNSTARTED_STATUSES
            if reservation_id in expired_ids or target.status not in allowed:
                raise StateConflict()
            before = {"status": str(target.status)}
            if operation == "approve":
                require_audit_actions("RESERVATION_APPROVED")
                reservation = services.approve_reservation(reservation_id=reservation_id, ctx=ctx)
                _publish(
                    ctx, reservation, action="RESERVATION_APPROVED", before=before,
                    notice_event="MANUAL_RESERVATION_APPROVED", recipients=(owner_id,), purpose="approved",
                )
            elif operation == "reject":
                require_audit_actions("RESERVATION_REJECTED")
                reservation = services.reject_reservation(reservation_id=reservation_id, reason=reason, ctx=ctx)
                _publish(
                    ctx, reservation, action="RESERVATION_REJECTED", before=before,
                    notice_event="MANUAL_RESERVATION_REJECTED", recipients=(owner_id,), purpose="rejected",
                )
            else:
                require_audit_actions("RESERVATION_CANCELLED")
                try:
                    validate_reservation_fields(
                        ctx, "RESERVATION_CANCELLED", Result.SUCCESS,
                        services.reservation_cancellation_reason(target, ctx=ctx),
                    )
                except ValueError:
                    raise ServiceUnavailable() from None
                reservation = services.cancel_reservation(reservation_id=reservation_id, ctx=ctx, reason=reason or "")
                _publish(
                    ctx, reservation, action="RESERVATION_CANCELLED", before=before,
                    reason_code=reservation.cancel_reason,
                    notice_event="RESERVATION_CANCELLED" if owner_id != ctx.actor_id else None,
                    recipients=(owner_id,), purpose="cancelled",
                )
            return reservation


def approve_reservation(*, request_ctx, lab_id, reservation_id) -> Reservation:
    return _existing_write(request_ctx, lab_id, reservation_id, operation="approve")


def reject_reservation(*, request_ctx, lab_id, reservation_id, reason) -> Reservation:
    return _existing_write(request_ctx, lab_id, reservation_id, operation="reject", reason=reason)


def cancel_reservation(*, request_ctx, lab_id, reservation_id, reason="") -> Reservation:
    return _existing_write(request_ctx, lab_id, reservation_id, operation="cancel", reason=reason)
