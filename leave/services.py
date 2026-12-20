"""LEAVE writes under the caller's global lock. The workflow and individual
services share one preparation path. Locked helpers never acquire User locks.
"""
from dataclasses import dataclass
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
from usage.selectors import has_usage_leave_conflict

from .models import LeaveRequest
from .selectors import has_leave_request_conflict

Status = LeaveRequest.Status


class InvalidLeaveTime(InvalidInput):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


class OverlappingLeave(StateConflict):
    """The requested period overlaps an existing leave for this membership."""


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


@dataclass(frozen=True)
class HumanOperation:
    actor: LabMembership
    member: LabMembership
    row: LeaveRequest | None
    now: datetime
    leaders: frozenset[int]


def _prepare_human(ctx, lab_id, *, leave_id=None, membership_id=None, review=False,
                   notify_leaders=False, lock_related=None, on_identity=None):
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    _id(lab_id)
    users = {_id(ctx.actor_id)}
    leaders = frozenset(get_effective_leader_user_ids(lab_id)) if notify_leaders else frozenset()
    users.update(leaders)
    if leave_id is not None:
        rows = LeaveRequest.objects.filter(pk=_id(leave_id), membership__lab_id=lab_id)
        planned = rows.values_list("membership_id", "membership__user_id").first()
        if planned:
            users.add(planned[1])
    locked = lock_users(user_ids=users)
    lock_session(ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    members = LabMembership.objects.select_for_update().filter(lab_id=lab_id)
    current = members.filter(user_id=ctx.actor_id, status=LabMembership.Status.ACTIVE).first()
    row = None
    if leave_id is not None:
        row = rows.select_for_update().first()
        membership_id = row.membership_id if row else None
        member = members.filter(pk=membership_id).first()
    elif membership_id is not None:
        member = members.filter(pk=membership_id).first()
    else:
        member = current
    if member and lock_related:
        lock_related(member, row)

    now = timezone.now()
    actor = revalidate_session(ctx, now=now)
    if on_identity:
        on_identity(actor, now)
    if actor.account_type != User.AccountType.BUSINESS:
        raise AccessDenied()
    authorize = require_lab_leader if review else require_lab_member
    actor_member = authorize(actor.pk, lab_id)
    if member is None or (not review and member.pk != actor_member.pk):
        raise ResourceNotFound()
    if leave_id is not None and planned != (member.pk, member.user_id):
        raise StateConflict()
    if member.user_id not in locked or current is None or current.pk != actor_member.pk:
        raise StateConflict()
    if notify_leaders and leaders != set(get_effective_leader_user_ids(lab_id)):
        raise StateConflict()
    if review:
        require_cross_approval(
            lab_id=lab_id, reviewer_user_id=actor.pk, action=ReviewAction.LEAVE,
            beneficiary_membership_id=member.pk,
        )
    return HumanOperation(actor_member, member, row, now, leaders)


def _human(ctx, lab_id, **kwargs):
    op = _prepare_human(ctx, lab_id, **kwargs)
    return op.member, op.row, op.now


def _sole(member):
    return is_sole_leader_exception_applicable(
        lab_id=member.lab_id, actor_user_id=member.user_id,
        beneficiary_membership_id=member.pk, action=SoleLeaderAction.SUBMIT_LEAVE,
    )


def _interval(member, start_at, end_at, now, *, approving, exclude=None):
    start, end = _minute(start_at), _minute(end_at)
    if start <= now:
        raise InvalidLeaveTime("start_at", "开始时间已到，请选择将来的时间。")
    if end <= start:
        raise InvalidLeaveTime("end_at", "结束时间须晚于开始时间。")
    interval = dict(membership_id=member.pk, start_at=start, end_at=end, now=now)
    if has_leave_request_conflict(**interval, exclude_request_id=exclude):
        raise OverlappingLeave()
    if approving and has_usage_leave_conflict(**interval):
        raise StateConflict("请假与实际使用冲突，请在结束使用后重试。")
    return start, end


def _submit_locked(member, now, *, start_at, end_at, reason, auto):
    start, end = _interval(member, start_at, end_at, now, approving=auto)
    reason = _text("reason", reason)
    if auto != _sole(member):
        raise StateConflict()
    if not auto and not set(get_effective_leader_user_ids(member.lab_id)) - {member.user_id}:
        raise StateConflict("当前没有其他有效负责人可审批。")
    method = LeaveRequest.ApprovalMethod
    return LeaveRequest.objects.create(
        membership=member, start_at=start, end_at=end, effective_end_at=end,
        reason=reason, status=Status.APPROVED if auto else Status.PENDING, created_at=now,
        approval_method=method.SOLE_LEADER if auto else method.MANUAL,
        reviewed_by_id=member.user_id if auto else None, reviewed_at=now if auto else None,
        lab_name_snapshot=require_active_lab(member.lab_id).name,
    )


def submit_manual_leave(*, ctx: RequestContext, lab_id, membership_id, start_at, end_at, reason):
    with business_savepoint():
        member, _, now = _human(ctx, lab_id, membership_id=_id(membership_id))
        return _submit_locked(member, now, start_at=start_at, end_at=end_at, reason=reason, auto=False)


def _approve_locked(op):
    row = op.row
    _pending(row, op.now)
    if row.effective_end_at != row.end_at:
        raise StateConflict()
    require_cross_approval(
        lab_id=op.member.lab_id, reviewer_user_id=op.actor.user_id, action=ReviewAction.LEAVE,
        beneficiary_membership_id=op.member.pk,
    )
    _interval(op.member, row.start_at, row.end_at, op.now, approving=True, exclude=row.pk)
    return _transition(row, Status.APPROVED, reviewed_by_id=op.actor.user_id, reviewed_at=op.now)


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
        return _reject_leave_locked(row, now, ctx.actor_id, review_reason)


def _reject_leave_locked(row, now, actor_id, review_reason):
    _pending(row, now)
    return _transition(
        row, Status.REJECTED, reviewed_by_id=actor_id, reviewed_at=now,
        review_reason=_text("review_reason", review_reason),
    )


def withdraw_leave(*, ctx: RequestContext, lab_id, leave_id):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id))
        return _withdraw_leave_locked(row, now)


def _withdraw_leave_locked(row, now):
    _pending(row, now)
    return _transition(row, Status.WITHDRAWN)


def end_leave_early(*, ctx: RequestContext, lab_id, leave_id):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id))
        return _end_leave_early_locked(row, now)


def _end_leave_early_locked(row, now):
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
