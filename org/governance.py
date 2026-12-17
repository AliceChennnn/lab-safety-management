"""ORG-only transitions for a caller-owned business_transaction.

Not HTTP actions. The coordinating workflow must prelock the union of affected
users for multi-step operations, and include revocation, audit and notifications
before commit. Never treat an ORG transition alone as a completed workflow.
"""
from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from common.context import RequestContext
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint, lock_users
from usage.selectors import has_active_usage_for_member, has_active_usage_in_lab

from .models import Lab, LabJoinRequest, LabMembership
from .permissions import require_lab_leader, require_lab_member
from .selectors import _active_lab_memberships, get_effective_leader_count, get_formal_leader_count
from .services import _validate_id

Role = LabMembership.Role


@dataclass
class _LockedScope:
    lab: Lab | None
    members: dict[int, LabMembership]
    users: dict[int, User]

    def authorize(self, ctx, now, *, admin, removal=False, verified=None):
        actor = revalidate_session(ctx, now=now)
        if verified is not None:
            verified(actor, now)
        if actor.account_type != (User.AccountType.ADMIN if admin else User.AccountType.BUSINESS):
            raise AccessDenied()
        if self.lab is None or self.lab.status != Lab.Status.ACTIVE:
            raise ResourceNotFound()
        if removal:
            require_lab_leader(actor.pk, self.lab.pk)
        if any(m.user_id not in self.users or m.active_marker != 1 for m in self.members.values()):
            raise StateConflict()

    def target(self, membership_id, *, allow_disabled):
        target = self.members.get(membership_id)
        if target is None or self.users[target.user_id].account_type != User.AccountType.BUSINESS:
            raise ResourceNotFound()
        if not allow_disabled and require_lab_member(target.user_id, self.lab.pk).pk != target.pk:
            raise ResourceNotFound()
        return target


def _lock_scope(ctx, lab_id, membership_id, *, role_change=False, dissolve=False, extra_users=()):
    """The pre-read plans User locks only. No authority is inferred from it."""
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    _validate_id(ctx.actor_id)
    _validate_id(lab_id)
    rows = _active_lab_memberships(lab_id)
    if not dissolve:
        _validate_id(membership_id)
        candidates = Q(pk=membership_id) | Q(user_id=ctx.actor_id)
        if role_change:
            candidates |= Q(role=Role.LEADER)
        rows = rows.filter(candidates)
    users = lock_users(user_ids={ctx.actor_id, *extra_users, *rows.values_list("user_id", flat=True)})
    lock_session(ctx)
    lab = Lab.objects.select_for_update().filter(pk=lab_id).first()
    members = {row.pk: row for row in rows.select_for_update().order_by("pk")}
    return _LockedScope(lab, members, users)


def _locked_target(ctx, lab_id, membership_id, *, role_change=False, removal=False, dismissal=False):
    scope = _lock_scope(ctx, lab_id, membership_id, role_change=role_change)
    now = timezone.now()
    scope.authorize(ctx, now, admin=role_change, removal=removal)
    return scope.target(membership_id, allow_disabled=removal or dismissal), now


def _change_role(ctx, lab_id, membership_id, *, expected, new_role):
    with business_savepoint():
        target, _ = _locked_target(
            ctx, lab_id, membership_id, role_change=True, dismissal=new_role == Role.MEMBER,
        )
        return _change_locked(target, expected, new_role)


def _change_locked(target, expected, new_role):
    if target.role != expected:
        raise StateConflict()
    target.role = new_role
    target.save(update_fields=["role"])
    formal = get_formal_leader_count(target.lab_id)
    effective = get_effective_leader_count(target.lab_id)
    if formal < 1 or effective < 1:
        raise StateConflict()
    return target


def appoint_lab_leader(*, ctx: RequestContext, lab_id: int, membership_id: int) -> LabMembership:
    return _change_role(ctx, lab_id, membership_id, expected=Role.MEMBER, new_role=Role.LEADER)


def dismiss_lab_leader(*, ctx: RequestContext, lab_id: int, membership_id: int) -> LabMembership:
    return _change_role(ctx, lab_id, membership_id, expected=Role.LEADER, new_role=Role.MEMBER)


def _end_member(ctx, lab_id, membership_id, *, voluntary):
    with business_savepoint():
        target, now = _locked_target(ctx, lab_id, membership_id, removal=not voluntary)
        return _end_locked(target, ctx.actor_id, now, voluntary=voluntary)


def _end_locked(target, actor_id, now, *, voluntary):
    if voluntary and target.user_id != actor_id:
        raise ResourceNotFound()
    if target.role != Role.MEMBER or has_active_usage_for_member(target.pk):
        raise StateConflict()
    return _finish(target, now, "LEFT" if voluntary else "REMOVED")


def _finish(target, now, reason):
    target.status = LabMembership.Status.ENDED
    target.active_marker = None
    target.ended_at = now
    target.end_reason = reason
    target.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])
    return target


def _archive_locked(scope, now):
    lab = scope.lab
    if has_active_usage_in_lab(lab.pk):
        raise StateConflict()
    if any(m.role not in Role.values or scope.users[m.user_id].account_type != User.AccountType.BUSINESS
           for m in scope.members.values()):
        raise StateConflict()
    lab.status = Lab.Status.ARCHIVED
    lab.archived_at = now
    lab.save(update_fields=["status", "archived_at"])
    for member in scope.members.values():
        _finish(member, now, "LAB_DISSOLVED")
    return lab


def _invalidate_joins(ctx, pending, locked_users):
    """Only the locked pending requests of this just-archived lab."""
    if not Lab.objects.filter(pk=ctx.lab_id, status="ARCHIVED", archived_at=ctx.now).exists():
        raise StateConflict()
    for row in pending:
        if (row.lab_id != ctx.lab_id or row.applicant_id not in locked_users
                or row.status != LabJoinRequest.Status.PENDING):
            raise StateConflict()
        row.status = LabJoinRequest.Status.INVALIDATED
        row.save(update_fields=["status"])


def archive_lab_memberships(*, ctx: RequestContext, lab_id: int):
    """ORG portion only. Caller must complete all revocations before committing."""
    with business_savepoint():
        scope = _lock_scope(ctx, lab_id, None, dissolve=True)
        now = timezone.now()
        scope.authorize(ctx, now, admin=True)
        lab = _archive_locked(scope, now)
        return lab, tuple(scope.members.values())


def exit_lab(*, ctx: RequestContext, lab_id: int, membership_id: int) -> LabMembership:
    return _end_member(ctx, lab_id, membership_id, voluntary=True)


def remove_lab_member(*, ctx: RequestContext, lab_id: int, membership_id: int) -> LabMembership:
    return _end_member(ctx, lab_id, membership_id, voluntary=False)
