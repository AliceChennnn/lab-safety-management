"""LEAVE lifecycle writes under the triggering workflow's locks and transaction."""
from dataclasses import dataclass

from accounts.models import User
from common.context import OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, StateConflict
from common.transactions import business_savepoint
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader

from .models import LeaveRequest
from .services import Status, _context, _human, _id, _transition, synchronize_due_leaves


def _stop_fields(row, now, code):
    return dict(
        effective_end_at=max(row.start_at, now),
        terminated_at=now, termination_reason=code,
    )


def _stop(row, status, now, code):
    return _transition(row, status, **_stop_fields(row, now, code))


def cancel_future_leave(*, ctx: RequestContext, lab_id, leave_id):
    with business_savepoint():
        _, row, now = _human(ctx, lab_id, leave_id=_id(leave_id))
        return _cancel_future_leave_locked(row, now)


def _cancel_future_leave_locked(row, now):
    if row.status != Status.APPROVED or now >= row.start_at:
        raise StateConflict()
    return _stop(row, Status.CANCELLED, now, "OWNER_CANCELLED")


def _admin(ctx, scope):
    _context(ctx)
    if (ctx.scope is not scope or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
            or not User.objects.filter(
                pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True,
            ).exists()):
        raise AccessDenied()


@dataclass(frozen=True, slots=True)
class LeaveChanges:
    """Distinct sets for SYSTEM expiry/completion and the triggering action."""
    due_ids: frozenset[int]
    changed_ids: frozenset[int]


def _stop_open(rows, ctx, code):
    # Defensive second pass for still-unprocessed due facts. Workflows with
    # rejectable actions must also run SYSTEM before their action savepoint.
    rows = rows.filter(status__in=(Status.PENDING, Status.APPROVED))
    ids = list(rows.select_for_update().order_by("pk").values_list("pk", flat=True))
    system = system_context(
        now=ctx.now, scope=ctx.scope, lab_id=ctx.lab_id, event_key=ctx.event_key,
    )
    due = synchronize_due_leaves(ctx=system, leave_ids=ids)
    remaining = rows.filter(pk__in=ids)
    disable = code == "ACCOUNT_DISABLED"
    if disable:
        remaining = remaining.filter(status=Status.PENDING)
    changed = set()
    for row in remaining.order_by("pk"):
        _stop(row, Status.CANCELLED if disable else Status.TERMINATED, ctx.now, code)
        changed.add(row.pk)
    return LeaveChanges(frozenset(due), frozenset(changed))


def cancel_disabled_user_pending(*, ctx: OperationContext, user_id) -> LeaveChanges:
    """After AUTH disables this account in the same locked transaction."""
    with business_savepoint():
        _admin(ctx, Scope.PLATFORM)
        if not User.objects.filter(
            pk=_id(user_id), is_active=False, account_type=User.AccountType.BUSINESS,
        ).exists():
            raise AccessDenied()
        rows = LeaveRequest.objects.filter(membership__user_id=user_id)
        return _stop_open(rows, ctx, "ACCOUNT_DISABLED")


def terminate_membership_leaves(*, ctx: OperationContext, membership_id) -> LeaveChanges:
    """After ORG ends the exact membership. ORG owns exit/removal authorization."""
    with business_savepoint():
        _context(ctx)
        if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
            raise AccessDenied()
        member = LabMembership.objects.filter(
            pk=_id(membership_id), lab_id=ctx.lab_id, status=LabMembership.Status.ENDED,
            ended_at=ctx.now, role=LabMembership.Role.MEMBER,
        ).first()
        if member is None:
            raise AccessDenied()
        if member.user_id == ctx.actor_id:
            if ctx.actor_role is not ActorRole.MEMBER or member.end_reason != "LEFT":
                raise AccessDenied()
            if not User.objects.filter(
                pk=ctx.actor_id, is_active=True, account_type=User.AccountType.BUSINESS,
            ).exists():
                raise AccessDenied()
            code = "MEMBER_EXIT"
        else:
            if ctx.actor_role is not ActorRole.LEADER or member.end_reason != "REMOVED":
                raise AccessDenied()
            require_lab_leader(ctx.actor_id, ctx.lab_id)
            code = "MEMBER_REMOVED"
        return _stop_open(LeaveRequest.objects.filter(membership=member), ctx, code)


def terminate_lab_leaves(*, ctx: OperationContext, lab_id) -> LeaveChanges:
    """After ORG archives the authorized lab within the caller's transaction."""
    with business_savepoint():
        _admin(ctx, Scope.LAB)
        if _id(lab_id) != ctx.lab_id or not Lab.objects.filter(
            pk=lab_id, status=Lab.Status.ARCHIVED, archived_at=ctx.now,
        ).exists():
            raise AccessDenied()
        rows = LeaveRequest.objects.filter(membership__lab_id=lab_id)
        return _stop_open(rows, ctx, "LAB_DISSOLVED")
