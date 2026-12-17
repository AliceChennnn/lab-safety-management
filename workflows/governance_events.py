"""Required ORG event writes. The caller owns the business transaction."""
from dataclasses import replace

from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.exceptions import ServiceUnavailable
from equipment import lifecycle as policies
from equipment.models import EquipmentPolicyRequest
from leave import lifecycle as leaves
from leave.models import LeaveRequest
from notice import services as notice
from qualification import lifecycle as qualifications
from reservation.models import Reservation
from reservation.services import cancel_unstarted_reservations


def success(ctx, action, target, pk, before, after, *, reason=None):
    log = audit.record_event(
        ctx=ctx, action=action, target_type=target, target_id=pk, result=Result.SUCCESS,
        before_data=before, after_data=after, reason_code=reason,
    )
    if log is None or not log.pk:
        raise ServiceUnavailable()
    return log


def deliver(ctx, event, target, pk, recipients, suffix):
    key = f"{target.lower()}:{pk}:{suffix}"
    bound = replace(ctx, event_key=key)
    if event == "LAB_DISSOLVED":
        rows = notice.notify_lab_dissolved(ctx=bound, recipient_ids=sorted(recipients))
    else:
        rows = notice.create_notifications(
            ctx=bound, event_type=event, event_key=key, data={},
            target_type=target, target_id=pk, recipient_ids=sorted(recipients),
        )
    if (len(rows) != len(recipients) or {r.recipient_id for r in rows} != recipients
            or any((r.event_key, r.event_type, r.target_type, r.target_id, r.lab_id)
                   != (key, event, target, pk, ctx.lab_id) for r in rows)):
        raise ServiceUnavailable()


def qualification_events(ctx, member, action, ids, reason=None):
    request = action == Action.QUALIFICATION_REQUEST_INVALIDATED
    target = "QUALIFICATION_REQUEST" if request else "QUALIFICATION"
    status = action.value.rsplit("_", 1)[1]
    after = {"status": status}
    if reason:
        after["invalidated_reason"] = reason
    for pk in sorted(ids):
        success(ctx, action, target, pk, {"status": "PENDING" if request else "ACTIVE"}, after)
        deliver(ctx, action.value, target, pk, {member.user_id}, f"2:{status.lower()}")


def policy_events(ctx, ids, allowed_users):
    rows = EquipmentPolicyRequest.objects.filter(
        pk__in=ids, lab_id=ctx.lab_id, status="INVALIDATED",
    ).in_bulk()
    if len(rows) != len(ids):
        raise ServiceUnavailable()
    for pk in ids:
        owner = rows[pk].requested_by_id
        if owner not in allowed_users:
            raise ServiceUnavailable()
        target = "EQUIPMENT_POLICY_REQUEST"
        action = Action.EQUIPMENT_POLICY_INVALIDATED
        success(ctx, action, target, pk, {"status": "PENDING"}, {"status": "INVALIDATED"})
        deliver(ctx, action.value, target, pk, {owner}, "2:invalidated")


def role_events(ctx, action, member, old):
    log = success(ctx, action, "LAB_MEMBERSHIP", member.pk, {"role": old}, {"role": member.role})
    if action == Action.LAB_LEADER_REMOVED:
        # #48 verifies this exact LAB_LEADER_REMOVED audit before invalidation.
        ids = policies.invalidate_demoted_leader_requests(ctx=ctx, membership_id=member.pk)
        policy_events(ctx, ids, {member.user_id})
        purpose = "removed"
    else:
        purpose = "appointed"
    deliver(ctx, action.value, "LAB_MEMBERSHIP", member.pk, {member.user_id}, f"{log.pk}:{purpose}")


def revoke_member(ctx, member, reason):
    result = qualifications.invalidate_ended_membership_qualifications(ctx=ctx, membership_id=member.pk)
    if result.expired_ids:
        raise ServiceUnavailable()  # Due facts must already be outside this savepoint.
    qualification_events(ctx, member, Action.QUALIFICATION_INVALIDATED, result.invalidated_ids, reason)
    qualification_events(ctx, member, Action.QUALIFICATION_REQUEST_INVALIDATED, result.request_ids, reason)
    if reason != "LAB_DISSOLVED":
        ids = policies.invalidate_ended_membership_requests(ctx=ctx, membership_id=member.pk)
        policy_events(ctx, ids, {member.user_id})


def terminate_leaves(ctx, member, snapshot, reason):
    if member is None:
        changes = leaves.terminate_lab_leaves(ctx=ctx, lab_id=ctx.lab_id)
    else:
        changes = leaves.terminate_membership_leaves(ctx=ctx, membership_id=member.pk)
    if changes.due_ids or changes.changed_ids != snapshot.keys():
        raise ServiceUnavailable()
    actual = LeaveRequest.objects.filter(
        pk__in=changes.changed_ids, membership__lab_id=ctx.lab_id, status="TERMINATED",
        terminated_at=ctx.now, termination_reason=reason,
    ).values_list("pk", "membership__user_id")
    if dict(actual) != {pk: owner for pk, (_, owner) in snapshot.items()}:
        raise ServiceUnavailable()
    for pk in sorted(changes.changed_ids):
        old, owner = snapshot[pk]
        success(ctx, Action.LEAVE_TERMINATED, "LEAVE_REQUEST", pk, {"status": old},
                {"status": "TERMINATED", "termination_reason": reason})
        deliver(ctx, "LEAVE_TERMINATED", "LEAVE_REQUEST", pk, {owner}, "1:leave_terminated")


def cancel_reservations(ctx, member, snapshot, reason):
    if not snapshot:
        return
    ids = cancel_unstarted_reservations(ctx=ctx, reservation_ids=list(snapshot), reason_code=reason)
    if len(ids) != len(snapshot) or set(ids) != snapshot.keys():
        raise ServiceUnavailable()
    if Reservation.objects.filter(
        membership=member, pk__in=ids, status="CANCELLED", cancelled_at=ctx.now,
        cancelled_by_id=ctx.actor_id, cancel_reason=reason,
    ).count() != len(ids):
        raise ServiceUnavailable()
    for pk in ids:
        success(ctx, Action.RESERVATION_CANCELLED, "RESERVATION", pk,
                {"status": snapshot[pk]}, {"status": "CANCELLED"}, reason=reason)
        deliver(ctx, "RESERVATION_CANCELLED", "RESERVATION", pk, {member.user_id}, "1:cancelled")
