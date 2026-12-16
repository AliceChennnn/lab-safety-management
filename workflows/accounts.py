"""Platform account disable/restore workflow.

Cross-module side effects are limited to public lifecycle services whose contracts
are present on the current main branch. Account NOTICE, leave cancellation/expiry
and pending equipment-request invalidation are integrated. Reservation batch
cancellation and usage anomaly/occupation orchestration gaps are not faked here.
"""
from __future__ import annotations

import logging
from dataclasses import replace

from django.db import Error
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied,
    AuthRequired,
    CommitOutcomeUnknown,
    ExpectedBusinessError,
    InvalidInput,
    PostCommitError,
    ResourceNotFound,
    ServiceUnavailable,
    StateConflict,
)
from common.transactions import TransactionOutcome, business_transaction, lock_users
from equipment.models import EquipmentPolicyRequest
from equipment.services import invalidate_disabled_user_creation_requests
from leave.lifecycle import cancel_disabled_user_pending
from leave.models import LeaveRequest
from notice import services as notice

from .leave_events import leave_event

logger = logging.getLogger(__name__)


def _valid_target_id(value) -> bool:
    return type(value) is int and not isinstance(value, bool) and 0 < value < 2**63


def _denial_identity(request_ctx, verified, now):
    if verified is None:
        return DeniedAuditContext(
            actor_id=None,
            actor_role=ActorRole.ANONYMOUS,
            scope=Scope.PLATFORM,
            lab_id=None,
            now=now,
            request_id=request_ctx.request_id,
            source_ip=request_ctx.source_ip,
        )
    role = ActorRole.PLATFORM_ADMIN if verified.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
    return DeniedAuditContext(
        actor_id=verified.pk,
        actor_role=role,
        scope=Scope.PLATFORM,
        lab_id=None,
        now=now,
        request_id=request_ctx.request_id,
        source_ip=request_ctx.source_ip,
    )


def _record_denial(request_ctx, action, verified, target_id, error, receipt):
    if receipt is not None and receipt.outcome is not TransactionOutcome.ROLLED_BACK:
        return
    if isinstance(error, (CommitOutcomeUnknown, PostCommitError)):
        return

    now = timezone.now()
    ctx = _denial_identity(request_ctx, verified, now)
    if isinstance(error, ExpectedBusinessError):
        result = Result.DENIED
        reason = error.code
    elif isinstance(error, TransactionManagementError):
        result = Result.FAILED
        reason = "TRANSACTION_MANAGEMENT_ERROR"
    else:
        result = Result.FAILED
        reason = "SERVICE_UNAVAILABLE"

    try:
        audit.record_denial(
            ctx=ctx,
            action=action,
            result=result,
            reason_code=reason,
            target_type="USER" if target_id is not None else None,
            target_id=target_id,
        )
    except (ValueError, Error):
        # The independent denial trail must not replace the original refusal.
        logger.error("ACCOUNT_DENIAL_AUDIT_FAILED action=%s reason=%s", action, reason)


def _account_notice(*, ctx, target, audit_log, active: bool):
    purpose = "disabled" if active is False else "restored"
    event_type = "ACCOUNT_DISABLED" if active is False else "ACCOUNT_RESTORED"
    key = f"user:{target.pk}:{audit_log.pk}:{purpose}"
    notification = notice.create_notification(
        ctx=replace(ctx, event_key=key),
        recipient_id=target.pk,
        event_type=event_type,
        event_key=key,
        data={},
        target_type="USER",
        target_id=target.pk,
    )
    if notification is None or notification.recipient_id != target.pk:
        raise ServiceUnavailable()


def _leave_changes(*, platform_ctx, target, changes):
    due_ids = set(changes.due_ids)
    disabled_ids = set(changes.changed_ids)
    if not due_ids and not disabled_ids:
        return

    rows = LeaveRequest.objects.filter(
        pk__in=due_ids | disabled_ids,
        membership__user_id=target.pk,
    ).select_related("membership")

    for row in rows.order_by("pk"):
        lab_id = row.membership.lab_id
        if row.pk in disabled_ids:
            ctx = replace(
                platform_ctx,
                scope=Scope.LAB,
                lab_id=lab_id,
                event_key=f"leave_request:{row.pk}:1:account_disabled_cancelled",
            )
            leave_event(ctx, Action.LEAVE_CANCELLED, row, "PENDING")
            key = f"leave_request:{row.pk}:1:leave_cancelled_by_disable"
            notifications = notice.create_notifications(
                ctx=replace(ctx, event_key=key),
                event_type="LEAVE_CANCELLED_BY_DISABLE",
                event_key=key,
                data={},
                target_type="LEAVE_REQUEST",
                target_id=row.pk,
                recipient_ids=[target.pk],
            )
            if len(notifications) != 1 or notifications[0].recipient_id != target.pk:
                raise ServiceUnavailable()
            continue

        old_status = "PENDING" if row.status == LeaveRequest.Status.EXPIRED else "APPROVED"
        action = Action.LEAVE_EXPIRED if old_status == "PENDING" else Action.LEAVE_COMPLETED
        ctx = replace(
            platform_ctx,
            actor_id=None,
            actor_role=ActorRole.SYSTEM,
            scope=Scope.LAB,
            lab_id=lab_id,
            request_id=platform_ctx.request_id,
            event_key=f"leave_request:{row.pk}:1:account_disable_due",
            source_ip=None,
        )
        leave_event(ctx, action, row, old_status)


def _invalidate_equipment_requests(*, platform_ctx, target):
    ids = invalidate_disabled_user_creation_requests(ctx=platform_ctx, user_id=target.pk)
    rows = EquipmentPolicyRequest.objects.filter(pk__in=ids, requested_by_id=target.pk).order_by("lab_id", "pk")
    for row in rows:
        if row.status != EquipmentPolicyRequest.Status.INVALIDATED:
            raise ServiceUnavailable()
        key = f"equipment_policy_request:{row.pk}:2:invalidated"
        ctx = replace(platform_ctx, scope=Scope.LAB, lab_id=row.lab_id, event_key=key)
        log = audit.record_event(
            ctx=ctx, action=Action.EQUIPMENT_POLICY_INVALIDATED,
            target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk, result=Result.SUCCESS,
            before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"},
        )
        if log is None or not log.pk:
            raise ServiceUnavailable()
        deliveries = notice.create_notifications(
            ctx=ctx, recipient_ids=[target.pk], event_type="EQUIPMENT_POLICY_INVALIDATED",
            event_key=key, data={}, target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk,
        )
        if len(deliveries) != 1 or deliveries[0].recipient_id != target.pk:
            raise ServiceUnavailable()


def _set_active(*, request_ctx: RequestContext, target_user_id: int, active: bool, action: Action):
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    if not _valid_target_id(target_user_id):
        raise InvalidInput()
    if type(active) is not bool:
        raise InvalidInput()

    receipt = None
    verified = None
    locked_target_id = None
    try:
        with business_transaction(request_id=request_ctx.request_id) as tx_receipt:
            receipt = tx_receipt
            users = lock_users(user_ids=[request_ctx.actor_id, target_user_id])
            locked_target_id = target_user_id if target_user_id in users else None
            lock_session(request_ctx)
            now = timezone.now()
            actor = revalidate_session(request_ctx, now=now)
            verified = actor

            if actor.account_type != User.AccountType.ADMIN:
                raise AccessDenied()

            target = users.get(target_user_id)
            if target is None:
                raise ResourceNotFound()

            if active is False:
                if target.pk == actor.pk:
                    raise StateConflict("不能禁用当前登录的管理员账号。")
                if not target.is_active:
                    raise StateConflict("该账号已经是禁用状态。")
                if target.account_type == User.AccountType.ADMIN:
                    active_admins = User.objects.filter(
                        account_type=User.AccountType.ADMIN, is_active=True,
                    ).count()
                    if active_admins <= 1:
                        raise StateConflict("至少保留一名启用的平台管理员。")

                before_status, after_status = "ACTIVE", "DISABLED"
                target.is_active = False
                target.session_version += 1
                target.save(update_fields=["is_active", "session_version"])
            else:
                if target.is_active:
                    raise StateConflict("该账号已经是启用状态。")
                before_status, after_status = "DISABLED", "ACTIVE"
                # Do not roll session_version back: pre-disable sessions stay revoked.
                target.is_active = True
                target.save(update_fields=["is_active"])

            event_key = (
                f"account:{target.pk}:{target.session_version}:"
                f"{'disabled' if active is False else 'restored'}"
            )
            operation_ctx = OperationContext(
                actor_id=actor.pk,
                actor_role=ActorRole.PLATFORM_ADMIN,
                scope=Scope.PLATFORM,
                lab_id=None,
                now=now,
                request_id=request_ctx.request_id,
                event_key=event_key,
                source_ip=request_ctx.source_ip,
            )
            account_audit = audit.record_event(
                ctx=operation_ctx,
                action=action,
                target_type="USER",
                target_id=target.pk,
                result=Result.SUCCESS,
                before_data={"status": before_status},
                after_data={"status": after_status},
            )
            if account_audit is None or not account_audit.pk:
                raise ServiceUnavailable()

            _account_notice(
                ctx=operation_ctx,
                target=target,
                audit_log=account_audit,
                active=active,
            )

            if active is False and target.account_type == User.AccountType.BUSINESS:
                _invalidate_equipment_requests(platform_ctx=operation_ctx, target=target)
                changes = cancel_disabled_user_pending(ctx=operation_ctx, user_id=target.pk)
                _leave_changes(
                    platform_ctx=operation_ctx,
                    target=target,
                    changes=changes,
                )

            refresh_locked_session(request_ctx, now=now)
            return target
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        _record_denial(request_ctx, action, verified, locked_target_id, error, receipt)
        raise


def disable_account(*, request_ctx: RequestContext, target_user_id: int) -> User:
    return _set_active(
        request_ctx=request_ctx,
        target_user_id=target_user_id,
        active=False,
        action=Action.ACCOUNT_DISABLED,
    )


def restore_account(*, request_ctx: RequestContext, target_user_id: int) -> User:
    return _set_active(
        request_ctx=request_ctx,
        target_user_id=target_user_id,
        active=True,
        action=Action.ACCOUNT_RESTORED,
    )
