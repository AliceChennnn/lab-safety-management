"""Narrow audit contract for membership-triggered qualification changes."""
from common.context import OperationContext
from common.enums import ActorRole, Scope
from .models import Result

QUAL_LIFECYCLE_ACTIONS = frozenset({
    "QUALIFICATION_EXPIRED", "QUALIFICATION_INVALIDATED", "QUALIFICATION_REQUEST_INVALIDATED",
})


def validate(ctx, action, result, reason_code, before, after):
    if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
            or result != Result.SUCCESS or reason_code not in (None, "") or type(after) is not dict):
        raise ValueError("Invalid qualification lifecycle metadata.")
    if action == "QUALIFICATION_EXPIRED":
        valid = (ctx.actor_role is ActorRole.SYSTEM and before == {"status": "ACTIVE"}
                 and after == {"status": "EXPIRED"})
    else:
        role = {"MEMBER_EXIT": ActorRole.MEMBER, "MEMBER_REMOVED": ActorRole.LEADER,
                "LAB_DISSOLVED": ActorRole.PLATFORM_ADMIN}.get(
            after.get("invalidated_reason")
        )
        old = "ACTIVE" if action == "QUALIFICATION_INVALIDATED" else "PENDING"
        valid = (role is not None and ctx.actor_role is role and before == {"status": old}
                 and after == {"status": "INVALIDATED", "invalidated_reason": after.get("invalidated_reason")})
    if not valid:
        raise ValueError("Invalid qualification lifecycle transition.")
