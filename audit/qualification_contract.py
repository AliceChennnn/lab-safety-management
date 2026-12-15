"""B04/P04 first-qualification audit contract.

Only the four M2.B11 actions are accepted. A verified LAB operation writes one
success record inside the caller's savepoint; refusals and confirmed failures use
the platform-scoped denial path. Snapshots carry status only, never trainer,
training date, training evidence, rejection text, expiry or other user data.
Real object binding stays in the workflow that holds the locks.
"""
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

from .models import Result

_SUBMITTED = "QUALIFICATION_SUBMITTED"
_APPROVED = "QUALIFICATION_APPROVED"
_REJECTED = "QUALIFICATION_REJECTED"
_GRANTED = "QUALIFICATION_GRANTED"

QUAL_ACTIONS = frozenset({_SUBMITTED, _APPROVED, _REJECTED, _GRANTED})
_TARGETS = {
    _SUBMITTED: "QUALIFICATION_REQUEST",
    _APPROVED: "QUALIFICATION_REQUEST",
    _REJECTED: "QUALIFICATION_REQUEST",
    _GRANTED: "QUALIFICATION",
}
# Self-service submission also accepts an effective plain member.
_SUCCESS_ROLES = {
    _SUBMITTED: (ActorRole.MEMBER, ActorRole.LEADER),
    _APPROVED: (ActorRole.LEADER,),
    _REJECTED: (ActorRole.LEADER,),
    _GRANTED: (ActorRole.LEADER,),
}
_DENIED_REASONS = frozenset({
    "AUTH_REQUIRED", "PERMISSION_DENIED", "RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT",
})
_FAILED_REASONS = frozenset({"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"})


def target_for(action):
    try:
        return _TARGETS[action]
    except KeyError:
        raise ValueError("Unsupported qualification audit action.") from None


def validate_fields(ctx, action, result, reason_code, target_id):
    allowed_roles = _SUCCESS_ROLES.get(action)
    if allowed_roles is None:
        raise ValueError("Unsupported qualification audit action.")
    if result == Result.SUCCESS:
        if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
                or ctx.actor_role not in allowed_roles or reason_code not in (None, "")):
            raise ValueError("Invalid verified qualification operation.")
        return
    if (not isinstance(ctx, DeniedAuditContext) or ctx.scope is not Scope.PLATFORM
            or target_id is not None
            or reason_code not in (_DENIED_REASONS if result == Result.DENIED else _FAILED_REASONS)):
        raise ValueError("Invalid qualification denial metadata.")


def validate_payload(action, before, after):
    if (before is not None and type(before) is not dict) or type(after) is not dict:
        raise ValueError("Invalid qualification audit snapshot.")
    if action == _SUBMITTED:
        valid = before is None and after == {"status": "PENDING"}
    elif action == _APPROVED:
        grant_id = after.get("qualification_id")
        valid = (before == {"status": "PENDING"} and after.keys() == {"status", "qualification_id"}
                 and after.get("status") == "APPROVED"
                 and type(grant_id) is int and 0 < grant_id < 2**63)
    elif action == _REJECTED:
        valid = before == {"status": "PENDING"} and after == {"status": "REJECTED"}
    elif action == _GRANTED:
        valid = before is None and after == {"status": "ACTIVE"}
    else:
        raise ValueError("Unsupported qualification audit action.")
    if not valid:
        raise ValueError("Invalid qualification transition or field.")