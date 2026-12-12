import logging
from enum import StrEnum
from ipaddress import ip_address

from django.db import Error, connection

from common.context import AnonymousAuditContext, DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

from .models import AuditLog, Result

logger = logging.getLogger(__name__)


class Action(StrEnum):
    REGISTER = "AUTH_REGISTER"
    CREATE_ADMIN = "AUTH_CREATE_ADMIN"
    LOGIN = "AUTH_LOGIN"
    LOGOUT = "AUTH_LOGOUT"
    CHANGE_PASSWORD = "AUTH_CHANGE_PASSWORD"
    PROTECTED_ACCESS = "AUTH_PROTECTED_ACCESS"


_REASONS = {
    (Action.REGISTER, Result.DENIED): {"STATE_CONFLICT", "INVALID_INPUT"},
    (Action.LOGIN, Result.DENIED): {"LOGIN_REJECTED", "LOGIN_LOCKED", "ACCOUNT_DISABLED", "WRONG_ENTRY"},
    (Action.CHANGE_PASSWORD, Result.DENIED): {"INVALID_INPUT"},
    (Action.PROTECTED_ACCESS, Result.DENIED): {"AUTH_REQUIRED", "PERMISSION_DENIED"},
}


def _fields(ctx, action, result, reason_code, target_type, target_id):
    action, result = Action(action), Result(result)
    if ctx.scope is not Scope.PLATFORM:
        raise ValueError("This action requires platform scope.")
    if result == Result.SUCCESS:
        if not isinstance(ctx, OperationContext) or reason_code or action is Action.PROTECTED_ACCESS:
            raise ValueError("Invalid context or reason for successful audit event.")
        roles = (ActorRole.BUSINESS_USER, ActorRole.PLATFORM_ADMIN)
        if action is Action.REGISTER:
            roles = (ActorRole.BUSINESS_USER,)
        elif action is Action.CREATE_ADMIN:
            roles = (ActorRole.SYSTEM,)
        if ctx.actor_role not in roles:
            raise ValueError("Invalid actor role for successful audit event.")
        if action is not Action.CREATE_ADMIN and target_id != ctx.actor_id:
            raise ValueError("Target must be the authenticated account.")
    else:
        if reason_code not in _REASONS.get((action, result), ()) and not (
            result == Result.FAILED and reason_code == "SERVICE_UNAVAILABLE"
        ):
            raise ValueError("Reason is not allowed for this audit action and result.")
    target_type = target_type or ""
    if target_type or target_id is not None:
        if (action is Action.PROTECTED_ACCESS or target_type != "USER"
                or type(target_id) is not int or not 0 < target_id < 2**63):
            raise ValueError("Target is not allowed for this audit action.")
    elif result == Result.SUCCESS:
        raise ValueError("Success requires a target.")

    return dict(
        actor_id=ctx.actor_id, actor_role=ctx.actor_role, scope=ctx.scope, lab_id=ctx.lab_id,
        occurred_at=ctx.now, request_id=ctx.request_id, action=action, result=result,
        reason_code=reason_code or "", target_type=target_type, target_id=target_id,
        source_ip=str(ip_address(ip_address(ctx.source_ip).packed)) if ctx.source_ip is not None else None,
    )


def _write_independent(fields):
    if connection.in_atomic_block:
        raise ValueError("Failure audit requires an independent write after the business transaction.")
    try:
        if not connection.get_autocommit():
            raise ValueError("Failure audit requires autocommit.")
        return AuditLog.objects.create(**fields)
    except Error:
        logger.error("AUDIT_STORAGE_FAILED action=%s", fields["action"])
        return None


def record_event(*, ctx, action, target_type, target_id, result, reason_code=None,
                 before_data=None, after_data=None):
    """Write a success within its caller's transaction or an independently confirmed failure."""
    if not isinstance(ctx, (OperationContext, AnonymousAuditContext)):
        raise ValueError("A verified operation or anonymous login context is required.")
    action, result = Action(action), Result(result)
    anonymous_login = action is Action.LOGIN and result != Result.SUCCESS
    if isinstance(ctx, AnonymousAuditContext) != anonymous_login:
        raise ValueError("Anonymous audit context is required only for unsuccessful login attempts.")
    # Current AUTH actions have an empty payload allowlist.
    if any(value is not None and (type(value) is not dict or value)
           for value in (before_data, after_data)):
        raise ValueError("This audit action does not accept payload fields.")
    fields = _fields(ctx, action, result, reason_code, target_type, target_id)
    if fields["result"] == Result.SUCCESS:
        if not connection.in_atomic_block:
            raise ValueError("Success audit requires the caller's transaction.")
        return AuditLog.objects.create(**fields)
    return _write_independent(fields)


def record_denial(*, ctx, action, result, reason_code, target_type=None, target_id=None):
    """Persist verified refusal facts without using them as business authorization."""
    if not isinstance(ctx, DeniedAuditContext) or Result(result) == Result.SUCCESS:
        raise ValueError("An independently verified denial or failure is required.")
    if Action(action) is Action.LOGIN:
        raise ValueError("Login failures must use record_event with AnonymousAuditContext.")
    fields = _fields(ctx, action, result, reason_code, target_type, target_id)
    return _write_independent(fields)
