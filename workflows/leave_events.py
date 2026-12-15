"""Atomic LEAVE/RES event delivery for already locked and authorized rows."""
from dataclasses import replace

from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.exceptions import ServiceUnavailable
from leave.models import LeaveRequest
from leave.services import synchronize_due_leaves
from notice import services as notice
from reservation import services as reservations
from reservation.models import Reservation


def _audit(ctx, action, target, pk, old, after, reason=None):
    log = audit.record_event(
        ctx=ctx, action=action, target_type=target, target_id=pk, result=Result.SUCCESS,
        before_data={"status": old} if old else None, after_data=after, reason_code=reason,
    )
    if log is None:
        raise ServiceUnavailable()


def _notify(ctx, event, target, pk, recipients, *, data=None):
    purpose = event.lower() if target == "LEAVE_REQUEST" else event.removeprefix("RESERVATION_").lower()
    key = f"{target.lower()}:{pk}:1:{purpose}"
    rows = notice.create_notifications(
        ctx=replace(ctx, event_key=key), event_type=event, event_key=key, data=data or {},
        target_type=target, target_id=pk, recipient_ids=sorted(recipients),
    )
    if (not rows or len(rows) != len(recipients)
            or {r.recipient_id for r in rows} != set(recipients)
            or any((r.event_key, r.event_type, r.target_type, r.target_id, r.lab_id)
                   != (key, event, target, pk, ctx.lab_id) for r in rows)):
        raise notice.NotificationContractError("Incomplete or inconsistent event delivery.")


def leave_event(ctx, action, row, old, *, leaders=()):
    after = {"status": str(row.status)}
    if action in (Action.LEAVE_SUBMITTED, Action.LEAVE_APPROVED, Action.LEAVE_AUTO_APPROVED):
        after["approval_method"] = str(row.approval_method)
    if action in (Action.LEAVE_CANCELLED, Action.LEAVE_EARLY_ENDED):
        after["termination_reason"] = row.termination_reason
    _audit(ctx, action, "LEAVE_REQUEST", row.pk, old, after)
    owner = row.membership.user_id
    if action in (Action.LEAVE_APPROVED, Action.LEAVE_REJECTED, Action.LEAVE_EXPIRED):
        _notify(ctx, action.value, "LEAVE_REQUEST", row.pk, {owner})
    elif action in (Action.LEAVE_SUBMITTED, Action.LEAVE_EARLY_ENDED):
        recipients = set(leaders) - {owner}
        if action == Action.LEAVE_SUBMITTED or recipients:
            event = "LEAVE_ENDED_EARLY" if action == Action.LEAVE_EARLY_ENDED else action.value
            _notify(ctx, event, "LEAVE_REQUEST", row.pk, recipients)


def expire_leaves(ctx, snapshot):
    changed = synchronize_due_leaves(ctx=ctx, leave_ids=list(snapshot))
    for row in LeaveRequest.objects.filter(pk__in=changed).select_related("membership").order_by("pk"):
        action = Action.LEAVE_EXPIRED if row.status == "EXPIRED" else Action.LEAVE_COMPLETED
        leave_event(ctx, action, row, snapshot[row.pk])
    return changed


def reservation_events(ctx, member, snapshot, *, expire):
    """Snapshot contains only scoped unstarted rows. RES owns status and slot writes."""
    if not snapshot:
        return set()
    ids = list(snapshot)
    if expire:
        action = Action.RESERVATION_EXPIRED
        reason = None
        changed = reservations.expire_reservations(now=ctx.now, reservation_ids=ids, ctx=ctx)
    else:
        action = Action.RESERVATION_CANCELLED
        reason = "LEAVE_APPROVED"
        changed = reservations.cancel_unstarted_reservations(
            reservation_ids=ids, reason_code=reason, ctx=ctx,
        )
    actual = Reservation.objects.filter(
        membership=member, membership__lab_id=ctx.lab_id, pk__in=changed,
    ).in_bulk()
    if len(actual) != len(changed) or (not expire and actual.keys() != snapshot.keys()):
        raise ServiceUnavailable()
    for pk in changed:
        row = actual[pk]
        if (pk not in snapshot or (expire and row.status != "EXPIRED")
                or (not expire and (row.status != "CANCELLED" or row.cancel_reason != reason
                                    or row.cancelled_by_id != ctx.actor_id))):
            raise ServiceUnavailable()
        _audit(ctx, action, "RESERVATION", pk, snapshot[pk], {"status": row.status}, reason)
        _notify(ctx, action.value, "RESERVATION", pk, {member.user_id},
                data={"reason_code": reason} if reason else {})
    return set(changed)
