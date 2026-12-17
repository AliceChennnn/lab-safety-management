"""Narrow audit contract for membership-triggered qualification changes."""
from common.context import OperationContext
from common.enums import ActorRole, Scope
from .models import Result

QUAL_LIFECYCLE_ACTIONS = frozenset({
    "QUALIFICATION_EXPIRED", "QUALIFICATION_INVALIDATED", "QUALIFICATION_REVOKED",
    "QUALIFICATION_REQUEST_INVALIDATED",
})


def validate(ctx, action, result, reason_code, before, after):
    if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
            or result != Result.SUCCESS or reason_code not in (None, "") or type(after) is not dict):
        raise ValueError("Invalid qualification lifecycle metadata.")
    if action == "QUALIFICATION_EXPIRED":
        valid = (ctx.actor_role is ActorRole.SYSTEM and before == {"status": "ACTIVE"}
                 and after == {"status": "EXPIRED"})
    elif action == "QUALIFICATION_REVOKED":
        valid = (ctx.actor_role is ActorRole.LEADER and type(ctx.actor_id) is int
                 and 0 < ctx.actor_id < 2**63 and before == {"status": "ACTIVE"}
                 and after == {"status": "REVOKED", "invalidated_reason": "REVOKED"})
    else:
        reason = after.get("invalidated_reason")
        role = {"MEMBER_EXIT": ActorRole.MEMBER, "MEMBER_REMOVED": ActorRole.LEADER,
                "LAB_DISSOLVED": ActorRole.PLATFORM_ADMIN, "POLICY_CHANGED": ActorRole.LEADER}.get(reason)
        old = "ACTIVE" if action == "QUALIFICATION_INVALIDATED" else "PENDING"
        valid = (role is not None and ctx.actor_role is role and before == {"status": old}
                 and after == {"status": "INVALIDATED", "invalidated_reason": reason})
        if valid and reason == "POLICY_CHANGED":
            valid = (type(ctx.actor_id) is int and 0 < ctx.actor_id < 2**63
                     and type(ctx.lab_id) is int and 0 < ctx.lab_id < 2**63)
    if not valid:
        raise ValueError("Invalid qualification lifecycle transition.")
