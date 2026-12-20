"""Leader decisions for an existing fault. Every effect shares the business savepoint."""
from dataclasses import dataclass, replace
from enum import StrEnum

from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable
from common.transactions import business_savepoint
from fault import lifecycle, selectors
from fault.models import FaultReport
from notice.announcement_events import AnnouncementEventConflict
from org.permissions import require_lab_leader
from reservation.models import Reservation
from reservation.selectors import list_unstarted_reservation_ids
from reservation.services import cancel_unstarted_reservations
from usage.selectors import get_active_usage

from .announcements import publish_system_announcement
from .c_context import AuditAttempt, LockPlan, expire_in_scope, lab_operation, require_planned_users, valid_id
from .fault import notify_fault_recipients, plan_fault_report
from .usage import synchronize_overdue_usage


class Decision(StrEnum):
    CONFIRM = "confirm"
    DISMISS = "dismiss"
    REPAIR = "repair"
    REPAIR_AND_REOPEN = "repair_and_reopen"
    REOPEN = "reopen"
    SCRAP = "scrap"


@dataclass(frozen=True, slots=True)
class FaultConfirmation:
    equipment_name: str
    cancelled_ids: tuple[int, ...]
    cancellation_notices: int
    announcement_id: int
    occupied: bool


def _plan(lab_id, fault_id, decision):
    # Resolve the device through the report, never from a browser-supplied device ID.
    fault = selectors.local_fault_reports(lab_id).filter(pk=fault_id).first()
    if fault is None:
        return LockPlan()
    base = plan_fault_report(lab_id=lab_id, equipment_id=fault.equipment_id)
    ids = list_unstarted_reservation_ids(lab_id=lab_id, equipment_id=fault.equipment_id)
    users = set(base.user_ids)
    users.update(Reservation.objects.filter(pk__in=ids).values_list("membership__user_id", flat=True))
    if decision == Decision.DISMISS:
        users.update(selectors.get_fault_dismissal_subject_ids(lab_id=lab_id, fault_id=fault_id))
    return replace(base, user_ids=tuple(sorted(users)), fault_ids=(fault_id,),
                   reservation_ids=(*base.reservation_ids, *ids))


def _record(ctx, action, target_type, pk, before, after, reason=""):
    try:
        log = audit.record_event(
            ctx=ctx, action=action, target_type=target_type, target_id=pk, result=Result.SUCCESS,
            before_data=before, after_data=after, reason_code=reason,
        )
    except ValueError as error:
        raise ServiceUnavailable() from error
    if (log is None or log.pk is None or log.result != Result.SUCCESS
            or (log.action, log.target_type, log.target_id, log.lab_id, log.actor_id, log.request_id)
            != (action, target_type, pk, ctx.lab_id, ctx.actor_id, ctx.request_id)):
        raise ServiceUnavailable()


def _publish(ctx, fault_id, event, recovery=None):
    key = f"fault:{fault_id}:1:{event.lower()}"
    data = {"fault_id": fault_id}
    if recovery is not None:
        data["recovery_id"] = recovery.pk
    try:
        row = publish_system_announcement(lab_id=ctx.lab_id, event_type=event, event_key=key,
                                          data=data, ctx=replace(ctx, event_key=key))
    except AnnouncementEventConflict as error:
        raise ServiceUnavailable() from error
    if row is None or row.pk is None or row.lab_id != ctx.lab_id or row.event_key != key:
        raise ServiceUnavailable()
    return row.pk


def _cancel_bookings(ctx, equipment_id):
    ids = list_unstarted_reservation_ids(lab_id=ctx.lab_id, equipment_id=equipment_id)
    notices = 0
    for offset in range(0, len(ids), 100):
        batch = ids[offset:offset + 100]
        before = list(Reservation.objects.filter(pk__in=batch).order_by("pk").values_list(
            "pk", "status", "membership__user_id",
        ))
        require_planned_users(*(owner for _, _, owner in before))
        changed = cancel_unstarted_reservations(reservation_ids=batch, reason_code="FAULT_CONFIRMED", ctx=ctx)
        if changed != batch or len(before) != len(batch):
            raise ServiceUnavailable()
        for pk, status, owner_id in before:
            event = replace(ctx, event_key=f"reservation:{pk}:1:cancelled_by_fault")
            _record(event, Action.RESERVATION_CANCELLED, "RESERVATION", pk,
                    {"status": status}, {"status": "CANCELLED"}, "FAULT_CONFIRMED")
            notices += notify_fault_recipients(ctx=event, recipient_ids=(owner_id,),
                                               event_type="RESERVATION_CANCELLED_BY_FAULT",
                                               target_type="RESERVATION", target_id=pk)
    return tuple(ids), notices


def _apply(ctx, fault, decision, note, *, occupied):
    target = dict(ctx=ctx, fault_id=fault.pk, equipment_id=fault.equipment_id)
    recovery = None
    if decision == Decision.CONFIRM:
        lifecycle.confirm_fault_report(**target, confirmation_note=note)
        action, status = Action.FAULT_CONFIRMED, FaultReport.Status.CONFIRMED
    elif decision == Decision.DISMISS:
        lifecycle.dismiss_fault_report(**target, closure_note=note)
        action, status = Action.FAULT_DISMISSED, FaultReport.Status.DISMISSED
    elif decision == Decision.SCRAP:
        lifecycle.scrap_fault_report(**target, closure_note=note)
        action, status = Action.FAULT_SCRAPPED, FaultReport.Status.SCRAPPED
    elif decision == Decision.REOPEN:
        recovery = lifecycle.reopen_fault_booking(**target)
        if recovery is None:
            return None  # Already open, no new audit or announcement.
    elif decision in (Decision.REPAIR, Decision.REPAIR_AND_REOPEN):
        combined = decision == Decision.REPAIR_AND_REOPEN
        recovery = lifecycle.complete_fault_repair(**target, closure_note=note, reopen_booking=combined)
        if combined != (recovery is not None):
            raise ServiceUnavailable()
        action, status = Action.FAULT_RESOLVED, FaultReport.Status.RESOLVED
    else:
        raise InvalidInput()

    if decision != Decision.REOPEN:
        event = replace(ctx, event_key=f"fault_report:{fault.pk}:1:{status.lower()}")
        _record(event, action, "FAULT_REPORT", fault.pk, {"status": fault.status}, {"status": status})

    if decision == Decision.CONFIRM:
        cancelled, notices = _cancel_bookings(ctx, fault.equipment_id)
        announcement = _publish(ctx, fault.pk, "FAULT_CONFIRMED")
        return FaultConfirmation(fault.equipment.name, cancelled, notices, announcement, occupied)
    elif decision == Decision.DISMISS:
        owners = selectors.get_fault_dismissal_recipient_ids(lab_id=ctx.lab_id, fault_id=fault.pk, now=ctx.now)
        require_planned_users(*owners)
        notify_fault_recipients(ctx=event, recipient_ids=owners, event_type="FAULT_DISMISSED",
                                target_type="FAULT_REPORT", target_id=fault.pk)
    elif decision == Decision.REPAIR:
        _publish(ctx, fault.pk, "REPAIR_COMPLETED")
    elif recovery is not None:
        _record(ctx, Action.EQUIPMENT_BOOKING_REOPENED, "EQUIPMENT", fault.equipment_id,
                {"booking_open": False}, {"booking_open": True})
        _publish(ctx, fault.pk, "REPAIR_AND_REOPEN" if recovery.with_repair else "BOOKING_REOPENED", recovery)
    return None


def apply_fault_decision(*, request_ctx, lab_id, fault_id, decision, note="") -> FaultConfirmation | None:
    """Return facts from this committed confirmation, or None for a different decision."""
    valid_id(fault_id)
    try:
        decision = Decision(decision)
    except (TypeError, ValueError):
        raise InvalidInput() from None
    if decision == Decision.REOPEN and note:
        raise InvalidInput()
    actions = {
        Decision.CONFIRM: Action.FAULT_CONFIRMED,
        Decision.DISMISS: Action.FAULT_DISMISSED,
        Decision.REPAIR: Action.FAULT_RESOLVED,
        Decision.REPAIR_AND_REOPEN: Action.FAULT_RESOLVED,
        Decision.REOPEN: Action.EQUIPMENT_BOOKING_REOPENED,
        Decision.SCRAP: Action.FAULT_SCRAPPED,
    }
    with lab_operation(request_ctx=request_ctx, lab_id=lab_id,
                       plan=lambda _: _plan(lab_id, fault_id, decision),
                       attempt=AuditAttempt(actions[decision])) as ctx:
        require_lab_leader(ctx.actor_id, lab_id)
        fault = selectors.local_fault_reports(lab_id).filter(pk=fault_id).first()
        if fault is None:
            raise ResourceNotFound()
        ids = list_unstarted_reservation_ids(lab_id=lab_id, equipment_id=fault.equipment_id)
        expire_in_scope(ctx=ctx, reservation_ids=ids)
        active_usage = get_active_usage(fault.equipment_id)
        synchronize_overdue_usage(usage=active_usage, ctx=ctx)
        with business_savepoint():
            return _apply(ctx, fault, decision, note, occupied=active_usage is not None)


def handle_fault(*, request_ctx, lab_id, fault_id, decision, note="") -> list[int]:
    """Return the actual cancelled booking IDs for existing workflow consumers."""
    confirmation = apply_fault_decision(request_ctx=request_ctx, lab_id=lab_id, fault_id=fault_id,
                                       decision=decision, note=note)
    return list(confirmation.cancelled_ids) if confirmation is not None else []
