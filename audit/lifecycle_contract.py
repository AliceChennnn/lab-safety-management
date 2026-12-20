"""Strict audit contracts for ORG and LEAVE lifecycle events.

Authorization and binding to the changed database row belong to the workflow.
"""
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from .models import Result

_ORG = {
    "LAB_LEADER_APPOINTED": ("LAB_MEMBERSHIP", ActorRole.PLATFORM_ADMIN, {"role": "MEMBER"}, {"role": "LEADER"}),
    "LAB_LEADER_REMOVED": ("LAB_MEMBERSHIP", ActorRole.PLATFORM_ADMIN, {"role": "LEADER"}, {"role": "MEMBER"}),
    "LAB_MEMBER_LEFT": ("LAB_MEMBERSHIP", ActorRole.MEMBER, {"status": "ACTIVE"}, {"status": "ENDED", "end_reason": "LEFT"}),
    "LAB_MEMBER_REMOVED": ("LAB_MEMBERSHIP", ActorRole.LEADER, {"status": "ACTIVE"}, {"status": "ENDED", "end_reason": "REMOVED"}),
    "LAB_DISSOLVED": ("LAB", ActorRole.PLATFORM_ADMIN, {"status": "ACTIVE"}, {"status": "ARCHIVED"}),
    "LAB_DESCRIPTION_EDITED": ("LAB", ActorRole.LEADER, None, None),
}

# Rows with several allowed roles represent the same operation by an owner whose
# actual role may be MEMBER or LEADER. Platform admins never approve leave.
_OWNER = (ActorRole.MEMBER, ActorRole.LEADER)
_LEAVE = {
    "LEAVE_SUBMITTED": (_OWNER, None, {"status": "PENDING", "approval_method": "MANUAL"}),
    "LEAVE_APPROVED": ((ActorRole.LEADER,), {"status": "PENDING"}, {"status": "APPROVED", "approval_method": "MANUAL"}),
    "LEAVE_AUTO_APPROVED": ((ActorRole.LEADER,), None, {"status": "APPROVED", "approval_method": "SOLE_LEADER"}),
    "LEAVE_REJECTED": ((ActorRole.LEADER,), {"status": "PENDING"}, {"status": "REJECTED"}),
    "LEAVE_WITHDRAWN": (_OWNER, {"status": "PENDING"}, {"status": "WITHDRAWN"}),
    "LEAVE_EARLY_ENDED": (_OWNER, {"status": "APPROVED"}, {"status": "COMPLETED", "termination_reason": "EARLY_END"}),
    "LEAVE_EXPIRED": ((ActorRole.SYSTEM,), {"status": "PENDING"}, {"status": "EXPIRED"}),
    "LEAVE_COMPLETED": ((ActorRole.SYSTEM,), {"status": "APPROVED"}, {"status": "COMPLETED"}),
}
_DENIED = frozenset({"AUTH_REQUIRED", "PERMISSION_DENIED", "RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT"})
_FAILED = frozenset({"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"})
LIFECYCLE_ACTIONS = frozenset(_ORG) | frozenset(_LEAVE) | {"LEAVE_CANCELLED", "LEAVE_TERMINATED"}


def target_for(action):
    return _ORG[action][0] if action in _ORG else "LEAVE_REQUEST"


def validate_fields(ctx, action, result, reason_code, target_id):
    if result == Result.SUCCESS:
        if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
                or reason_code not in (None, "")):
            raise ValueError("A verified lab operation is required.")
        if action == "LAB_DESCRIPTION_EDITED" and target_id != ctx.lab_id:
            raise ValueError("Description edit must identify its authorized lab.")
        return
    if not isinstance(ctx, DeniedAuditContext):
        raise ValueError("A verified denial context is required.")
    if reason_code not in (_DENIED if result == Result.DENIED else _FAILED):
        raise ValueError("Invalid denial or failure reason.")
    if ctx.actor_role is ActorRole.ANONYMOUS and (ctx.scope is not Scope.PLATFORM or target_id is not None):
        raise ValueError("Anonymous events cannot identify a target or lab.")
    if ctx.scope is Scope.PLATFORM and target_id is not None:
        raise ValueError("Platform failures cannot claim a lab target.")


def validate_payload(ctx, action, before, after):
    if (before is not None and type(before) is not dict) or type(after) is not dict:
        raise ValueError("Invalid lifecycle snapshot.")
    if action in _ORG:
        _, role, old, new = _ORG[action]
        if action == "LAB_DESCRIPTION_EDITED":
            if (ctx.actor_role is not role or before is not None
                    or after not in ({"changed_fields": []}, {"changed_fields": ["description"]})):
                raise ValueError("Only the description field name is allowed.")
            return
        if ctx.actor_role is not role or before != old or after != new:
            raise ValueError("Invalid organization transition.")
        return
    if action in _LEAVE:
        roles, old, new = _LEAVE[action]
        if ctx.actor_role not in roles or before != old or after != new:
            raise ValueError("Invalid leave transition.")
        return
    reason = after.get("termination_reason")
    if action == "LEAVE_CANCELLED":
        rules = {
            "OWNER_CANCELLED": (_OWNER, "APPROVED", "CANCELLED"),
            "ACCOUNT_DISABLED": ((ActorRole.PLATFORM_ADMIN,), "PENDING", "CANCELLED"),
        }
    else:
        rules = {
            "MEMBER_EXIT": ((ActorRole.MEMBER,), None, "TERMINATED"),
            "MEMBER_REMOVED": ((ActorRole.LEADER,), None, "TERMINATED"),
            "LAB_DISSOLVED": ((ActorRole.PLATFORM_ADMIN,), None, "TERMINATED"),
        }
    rule = rules.get(reason) if isinstance(reason, str) else None
    if rule is None:
        raise ValueError("Invalid termination reason.")
    roles, old_status, new_status = rule
    allowed_old = (old_status,) if old_status else ("PENDING", "APPROVED")
    if (ctx.actor_role not in roles or before not in ({"status": value} for value in allowed_old)
            or after != {"status": new_status, "termination_reason": reason}):
        raise ValueError("Invalid lifecycle termination.")
