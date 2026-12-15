"""C09 usage audit contract.

Covers normal start, owner finish, leader-delegated finish and the SYSTEM
overdue anomaly. Free-text stop reasons, remarks and fault descriptions are
never part of the audit snapshot; the triggering workflow owns binding the
real usage record, delegation and anomaly creation/dedup.
"""

from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from .models import Result

USAGE_ACTIONS = frozenset({
    "USAGE_STARTED",
    "USAGE_ENDED",
    "USAGE_ENDED_BY_LEADER",
    "USAGE_OVERDUE",
})

# Overdue is a SYSTEM-created anomaly; it has no user refusal path.
_DENIABLE_ACTIONS = USAGE_ACTIONS - {"USAGE_OVERDUE"}
_DENIED_REASONS = frozenset({
    "AUTH_REQUIRED", "PERMISSION_DENIED", "RESOURCE_NOT_FOUND", "INVALID_INPUT",
    "STATE_CONFLICT", "RESERVATION_CONFLICT",
})
_FAILED_REASONS = frozenset({"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"})

_OWNER_USAGE_ACTIONS = frozenset({"USAGE_STARTED", "USAGE_ENDED"})
_END_CONDITIONS = frozenset({"NORMAL", "FAULT"})


def validate_usage_fields(ctx, action, result, reason_code):
    if result != Result.SUCCESS:
        if action not in _DENIABLE_ACTIONS:
            raise ValueError("Usage overdue does not accept a denial or failure record.")
        allowed = _DENIED_REASONS if result == Result.DENIED else _FAILED_REASONS
        if (not isinstance(ctx, DeniedAuditContext) or ctx.scope is not Scope.PLATFORM
                or ctx.lab_id is not None or ctx.actor_id is None
                or ctx.actor_role not in (ActorRole.BUSINESS_USER, ActorRole.MEMBER, ActorRole.LEADER)
                or reason_code not in allowed):
            raise ValueError("Invalid independent usage denial metadata.")
        return

    if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
            or result != Result.SUCCESS):
        raise ValueError("Usage events require a verified LAB success context.")
    if reason_code not in (None, ""):
        raise ValueError("Usage snapshots do not carry audit reason codes.")

    if action == "USAGE_OVERDUE":
        if ctx.actor_role is not ActorRole.SYSTEM or ctx.actor_id is not None:
            raise ValueError("Overdue audit requires the unattributed SYSTEM identity.")
        return

    if action == "USAGE_ENDED_BY_LEADER":
        if ctx.actor_role is not ActorRole.LEADER:
            raise ValueError("Delegated finish requires the local LEADER role.")
        return

    if action in _OWNER_USAGE_ACTIONS:
        if ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
            raise ValueError("Owner usage action requires MEMBER or LEADER role.")
        return

    raise ValueError("Unsupported usage action.")


def validate_usage_payload(action, before, after):
    if before is not None or type(after) is not dict:
        raise ValueError("Usage events have no before snapshot and a structured after snapshot.")

    if action == "USAGE_STARTED":
        if after != {"start_condition": "NORMAL"}:
            raise ValueError("Start snapshot only allows start_condition=NORMAL.")
        return

    if action in ("USAGE_ENDED", "USAGE_ENDED_BY_LEADER"):
        if set(after) != {"end_condition", "end_method"}:
            raise ValueError("End snapshot is restricted to end_condition and end_method.")
        if after["end_condition"] not in _END_CONDITIONS:
            raise ValueError("Invalid end_condition.")
        expected_method = "LEADER" if action == "USAGE_ENDED_BY_LEADER" else "OWNER"
        if after["end_method"] != expected_method:
            raise ValueError("end_method does not match the recorded usage action.")
        return

    if action == "USAGE_OVERDUE":
        if after != {"anomaly_type": "OVERDUE"}:
            raise ValueError("Overdue snapshot only allows anomaly_type=OVERDUE.")
        return

    raise ValueError("Unsupported usage action.")
