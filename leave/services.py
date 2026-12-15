"""Internal only. Caller owns business_transaction, audit and notification.

Human operations acquire their own row locks under SystemWriteLock. A triggering
workflow must prelock all affected users, session and records and supply verified
OperationContext with post-lock time. Run independent SYSTEM expiry outside the
human savepoint and catch expected refusals before leaving the outer transaction.
"""
from datetime import UTC, datetime

from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint, lock_users
from org.models import Lab, LabMembership
from org.permissions import (
    ReviewAction, SoleLeaderAction, is_sole_leader_exception_applicable,
    require_active_lab, require_cross_approval, require_lab_leader, require_lab_member,
)
from org.selectors import get_effective_leader_user_ids

from .models import LeaveRequest
from .selectors import has_leave_request_conflict

Status = LeaveRequest.Status


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()
    return value


def _text(field, value):
    if (not isinstance(value, str) or not value.strip()
            or len(value) > LeaveRequest._meta.get_field(field).max_length):
        raise InvalidInput()
    return value.strip()


def _minute(value):
    try:
        if not isinstance(value, datetime) or timezone.is_naive(value):
            raise InvalidInput()
        instant = value.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise InvalidInput() from error
    if instant.second or instant.microsecond or instant.year < 1000:
        raise InvalidInput()
    return instant


def _human(ctx, lab_id, *, leave_id=None, membership_id=None, review=False):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    _id(lab_id)
    users = {_id(ctx.actor_id)}
    # Pre-read only to plan the single ordered User lock pass.
    if leave_id is not None:
        rows = LeaveRequest.objects.filter(pk=_id(leave_id), membership__lab_id=lab_id)
        users.update(rows.values_list("membership__user_id", flat=True))
    else:
        _id(membership_id)
    locked = lock_users(user_ids=users)
    lock_session(ctx)
    row = None
    if leave_id is not None:
        row = rows.select_for_update().first()
        membership_id = row.membership_id if row is not None else None
    member = LabMembership.objects.select_for_update().filter(
        pk=membership_id, lab_id=lab_id,
    ).first()
    now = timezone.now()
    actor = revalidate_session(ctx, now=now)
    if actor.account_type != User.AccountType.BUSINESS:
        raise AccessDenied()
    authorize = require_lab_leader if review else require_lab_member
    actor_member = authorize(actor.pk, lab_id)
    if member is None:
        raise ResourceNotFound()
    if not review and member.pk != actor_member.pk:
        raise ResourceNotFound()
    if member.user_id not in locked:
        # Never acquire another User lock after Session or business locks.
        raise StateConflict()
    if review:
        require_cross_approval(
            lab_id=lab_id, reviewer_user_id=actor.pk, action=ReviewAction.LEAVE,
            beneficiary_membership_id=member.pk,
        )
    return member, row, now


def submit_manual_leave(*, ctx: RequestContext, lab_id, membership_id, start_at, end_at, reason):
    with business_savepoint():
        member, _, now = _human(ctx, lab_id, membership_id=membership_id)
        start, end = _minute(start_at), _minute(end_at)
        if not now < start < end:
            raise InvalidInput()
        reason = _text("reason", reason)
        if is_sole_leader_exception_applicable(
            lab_id=lab_id, actor_user_id=ctx.actor_id, beneficiary_membership_id=member.pk,
            action=SoleLeaderAction.SUBMIT_LEAVE,
        ):
            raise StateConflict()
        # No review path yet for a lab without another available reviewer.
        if not set(get_effective_leader_user_ids(lab_id)) - {ctx.actor_id}:
            raise StateConflict()
        if has_leave_request_conflict(
            membership_id=member.pk, start_at=start, end_at=end, now=now,
        ):
            raise StateConflict()
        return LeaveRequest.objects.create(
            membership=member, start_at=start, end_at=end, effective_end_at=end,
            reason=reason, status=Status.PENDING, created_at=now,
            approval_method=LeaveRequest.ApprovalMethod.MANUAL,
            lab_name_snapshot=require_active_lab(lab_id).name,
        )


def _transition(row, status, **changes):
    row.status = status
    for field, value in changes.items():
        setattr(row, field, value)
    row.save(update_fields=["status", *changes])
    return row


def _pending(row, now):
    if (row.status != Status.PENDING or row.start_at <= now
            or row.approval_method != LeaveRequest.ApprovalMethod.MANUAL):
        raise StateConflict()


def reject_leave(*, ctx: RequestContext, lab_id, leave_id, review_reason):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id), review=True)
        _pending(row, now)
        return _transition(
            row, Status.REJECTED, reviewed_by_id=ctx.actor_id, reviewed_at=now,
            review_reason=_text("review_reason", review_reason),
        )


def withdraw_leave(*, ctx: RequestContext, lab_id, leave_id):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id))
        _pending(row, now)
        return _transition(row, Status.WITHDRAWN)


def end_leave_early(*, ctx: RequestContext, lab_id, leave_id):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id))
        if row.status != Status.APPROVED or not row.start_at <= now < row.effective_end_at:
            raise StateConflict()
        return _transition(
            row, Status.COMPLETED, effective_end_at=now,
            terminated_at=now, termination_reason="EARLY_END",
        )


def _context(ctx):
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()


def _due_status(row, now):
    if row.status == Status.PENDING and row.start_at <= now:
        return Status.EXPIRED
    if row.status == Status.APPROVED and row.effective_end_at <= now:
        return Status.COMPLETED
    return None


def synchronize_due_leaves(*, ctx: OperationContext, leave_ids) -> set[int]:
    """Use only the caller's explicit IDs. Never synchronize implicitly on read."""
    with business_savepoint():
        _context(ctx)
        if ctx.actor_role is not ActorRole.SYSTEM:
            raise AccessDenied()
        if not isinstance(leave_ids, (list, tuple, set, frozenset)):
            raise InvalidInput()
        rows = LeaveRequest.objects.filter(pk__in={_id(pk) for pk in leave_ids})
        if ctx.scope is Scope.LAB:
            rows = rows.filter(membership__lab_id=ctx.lab_id)
        changed = set()
        for row in rows.select_for_update().order_by("pk"):
            status = _due_status(row, ctx.now)
            if status is not None:
                _transition(row, status)
                changed.add(row.pk)
        return changed
