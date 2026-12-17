"""Transactional coordination for laboratory governance."""
from contextlib import suppress
from dataclasses import replace

from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput, PostCommitError,
    ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import TransactionOutcome, business_savepoint, business_transaction
from org import governance as service
from org.services import _validate_id

from . import governance_events as events
from .governance_lifecycle import Lifecycle, dissolution_users


_ROLES = {
    Action.LAB_LEADER_APPOINTED: ActorRole.PLATFORM_ADMIN,
    Action.LAB_LEADER_REMOVED: ActorRole.PLATFORM_ADMIN,
    Action.LAB_MEMBER_LEFT: ActorRole.MEMBER,
    Action.LAB_MEMBER_REMOVED: ActorRole.LEADER,
    Action.LAB_DISSOLVED: ActorRole.PLATFORM_ADMIN,
}
_ROLE_CHANGES = (Action.LAB_LEADER_APPOINTED, Action.LAB_LEADER_REMOVED)


def _authorize(scope, request, action, membership_id, now, verified=None):
    scope.authorize(request, now, admin=_ROLES[action] == ActorRole.PLATFORM_ADMIN,
                    removal=action == Action.LAB_MEMBER_REMOVED, verified=verified)
    if action == Action.LAB_DISSOLVED:
        return None
    target = scope.target(membership_id, allow_disabled=action in (
        Action.LAB_LEADER_REMOVED, Action.LAB_MEMBER_REMOVED,
    ))
    if action == Action.LAB_MEMBER_LEFT and target.user_id != request.actor_id:
        raise ResourceNotFound()
    if action not in _ROLE_CHANGES and target.role != service.Role.MEMBER:
        raise StateConflict()
    return target


def _decide(scope, ctx, action, target):
    if action == Action.LAB_DISSOLVED:
        return service._archive_locked(scope, ctx.now)
    if action == Action.LAB_LEADER_APPOINTED:
        return service._change_locked(target, service.Role.MEMBER, service.Role.LEADER)
    if action == Action.LAB_LEADER_REMOVED:
        return service._change_locked(target, service.Role.LEADER, service.Role.MEMBER)
    return service._end_locked(target, ctx.actor_id, ctx.now, voluntary=action == Action.LAB_MEMBER_LEFT)


def _complete(scope, ctx, action, row, before, related):
    if action in _ROLE_CHANGES:
        events.role_events(ctx, action, row, before)
    elif action == Action.LAB_DISSOLVED:
        related.revoke(ctx, "LAB_DISSOLVED", scope.users)
        events.success(ctx, action, "LAB", row.pk, {"status": "ACTIVE"}, {"status": row.status})
        recipients = {m.user_id for m in scope.members.values()}
        if recipients:
            events.deliver(ctx, action.value, "LAB", row.pk, recipients, "1:dissolved")
    else:
        removed = action == Action.LAB_MEMBER_REMOVED
        related.revoke(ctx, "MEMBER_REMOVED" if removed else "MEMBER_EXIT", scope.users)
        events.success(ctx, action, "LAB_MEMBERSHIP", row.pk, {"status": "ACTIVE"},
                       {"status": row.status, "end_reason": row.end_reason})
        if removed:
            events.deliver(ctx, "MEMBER_REMOVED", "LAB_MEMBERSHIP", row.pk,
                           {row.user_id}, "1:member_removed")


def _unsuccessful(request, identity, action, target, error, required):
    with suppress(Exception):
        if identity is None or isinstance(error, AuthRequired):
            target = None
            identity = DeniedAuditContext(None, ActorRole.ANONYMOUS, Scope.PLATFORM, None,
                                          timezone.now(), request.request_id, request.source_ip)
        denied = isinstance(error, ExpectedBusinessError) and not required
        failure = ("TRANSACTION_MANAGEMENT_ERROR" if isinstance(error, TransactionManagementError)
                   else "SERVICE_UNAVAILABLE")
        audit.record_denial(
            ctx=identity, action=action, result=Result.DENIED if denied else Result.FAILED,
            reason_code=error.code if denied else failure,
            target_type=("LAB" if action == Action.LAB_DISSOLVED else "LAB_MEMBERSHIP") if target else None,
            target_id=target,
        )


def _run(request, lab_id, action, membership_id=None):
    if not isinstance(request, RequestContext):
        raise InvalidInput()
    _validate_id(lab_id)
    dissolve = action == Action.LAB_DISSOLVED
    receipt = identity = target_id = refusal = None
    required = False

    def verified(actor, now):
        nonlocal identity
        role = ActorRole.PLATFORM_ADMIN if actor.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
        identity = DeniedAuditContext(actor.pk, role, Scope.PLATFORM, None, now,
                                      request.request_id, request.source_ip)

    try:
        with business_transaction(lab_ids=[lab_id], request_id=request.request_id) as receipt:
            scope = service._lock_scope(
                request, lab_id, membership_id, role_change=action in _ROLE_CHANGES, dissolve=dissolve,
                extra_users=dissolution_users(lab_id) if dissolve else (),
            )
            authorized_at = timezone.now()
            target = _authorize(scope, request, action, membership_id, authorized_at, verified)
            target_id = lab_id if dissolve else membership_id
            identity = replace(identity, actor_role=_ROLES[action], scope=Scope.LAB, lab_id=lab_id)
            related = Lifecycle(scope, target, action)
            now = timezone.now()
            if now < authorized_at:
                raise ServiceUnavailable()
            if action not in _ROLE_CHANGES:
                _authorize(scope, request, action, membership_id, now)
                required = True
                now = related.decision_time(now)
            identity = replace(identity, now=now)
            ctx = OperationContext(request.actor_id, _ROLES[action], Scope.LAB, lab_id, now,
                                   request.request_id, action.value.lower(), request.source_ip)
            required = False
            try:
                with business_savepoint():
                    target = _authorize(scope, request, action, membership_id, now)
                    before = target.role if target else None
                    row = _decide(scope, ctx, action, target)
                    required = True
                    _complete(scope, ctx, action, row, before, related)
                    refresh_locked_session(request, now=now)
            except ExpectedBusinessError as error:
                if required:
                    raise
                refusal = error
    except CommitOutcomeUnknown:
        raise
    except PostCommitError as error:
        if refusal is not None:
            error.safe_message = "治理操作已被拒绝，事务提交后的处理失败。请查询当前状态。"
            error.args = (error.safe_message,)
        raise
    except Exception as error:
        if ((receipt is None and not isinstance(error, TransactionManagementError))
                or (receipt and receipt.outcome is TransactionOutcome.ROLLED_BACK)):
            _unsuccessful(request, identity, action, target_id, error, required)
        raise
    if refusal is not None:
        _unsuccessful(request, identity, action, target_id, refusal, False)
        raise refusal
    return row


def appoint_lab_leader(*, request_ctx, lab_id, membership_id):
    return _run(request_ctx, lab_id, Action.LAB_LEADER_APPOINTED, membership_id)


def dismiss_lab_leader(*, request_ctx, lab_id, membership_id):
    return _run(request_ctx, lab_id, Action.LAB_LEADER_REMOVED, membership_id)


def exit_lab(*, request_ctx, lab_id, membership_id):
    return _run(request_ctx, lab_id, Action.LAB_MEMBER_LEFT, membership_id)


def remove_lab_member(*, request_ctx, lab_id, membership_id):
    return _run(request_ctx, lab_id, Action.LAB_MEMBER_REMOVED, membership_id)


def dissolve_lab(*, request_ctx, lab_id, confirmed=False):
    if confirmed is not True:
        raise InvalidInput("请明确确认解散实验室。")
    return _run(request_ctx, lab_id, Action.LAB_DISSOLVED)
