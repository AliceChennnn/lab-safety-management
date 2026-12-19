"""Audit contract for fault lifecycle actions owned by C's fault workflows."""
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from .models import Result

FAULT_ACTION_TRANSITIONS = {
    "FAULT_CONFIRMED": ("REPORTED", "CONFIRMED"),
    "FAULT_DISMISSED": ("REPORTED", "DISMISSED"),
    "FAULT_RESOLVED": ("CONFIRMED", "RESOLVED"),
    "FAULT_SCRAPPED": ("CONFIRMED", "SCRAPPED"),
}
FAULT_ACTIONS = frozenset({
    "FAULT_CLOSED",
    "EQUIPMENT_BOOKING_REOPENED",
    *FAULT_ACTION_TRANSITIONS,
})


def target_for(action: str) -> str:
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    return "EQUIPMENT" if action == "EQUIPMENT_BOOKING_REOPENED" else "FAULT_REPORT"


def _valid_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def validate_fault_fields(ctx, action, result, reason_code, target_id):
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    if result != Result.SUCCESS:
        reasons = ({"RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT"} if result == Result.DENIED
                   else {"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"})
        if (action == "FAULT_CLOSED" or result not in (Result.DENIED, Result.FAILED)
                or not isinstance(ctx, DeniedAuditContext) or ctx.scope is not Scope.PLATFORM
                or ctx.lab_id is not None or not _valid_id(ctx.actor_id)
                or ctx.actor_role is not ActorRole.BUSINESS_USER or target_id is not None
                or reason_code not in reasons):
            raise ValueError("Invalid independent fault refusal metadata.")
        return
    if (not isinstance(ctx, OperationContext)
            or ctx.scope is not Scope.LAB
            or not _valid_id(ctx.actor_id)
            or not _valid_id(ctx.lab_id)
            or result != Result.SUCCESS
            or not _valid_id(target_id)):
        raise ValueError("Fault audit actions require a LAB SUCCESS context and a real target.")
    if action == "FAULT_CLOSED":
        if ctx.actor_role is not ActorRole.PLATFORM_ADMIN or reason_code != "LAB_DISSOLVED":
            raise ValueError(
                "FAULT_CLOSED requires a platform admin in LAB scope and LAB_DISSOLVED."
            )
    elif ctx.actor_role is not ActorRole.LEADER or reason_code not in (None, ""):
        raise ValueError("Fault lifecycle actions require the local leader and no reason code.")


def _booking_snapshot(value, expected: bool) -> bool:
    return (
        type(value) is dict
        and set(value) == {"booking_open"}
        and type(value["booking_open"]) is bool
        and value["booking_open"] is expected
    )


def validate_fault_payload(action, before, after):
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    if action == "FAULT_CLOSED":
        if (type(before) is not dict
                or before not in ({"status": "REPORTED"}, {"status": "CONFIRMED"})
                or type(after) is not dict
                or after != {"status": "LAB_CLOSED"}):
            raise ValueError("FAULT_CLOSED only allows strict REPORTED/CONFIRMED to LAB_CLOSED status snapshots.")
        return
    if action == "EQUIPMENT_BOOKING_REOPENED":
        if not (_booking_snapshot(before, False) and _booking_snapshot(after, True)):
            raise ValueError("EQUIPMENT_BOOKING_REOPENED only allows booking_open false to true.")
        return
    old_status, new_status = FAULT_ACTION_TRANSITIONS[action]
    if (type(before) is not dict or before != {"status": old_status}
            or type(after) is not dict or after != {"status": new_status}):
        raise ValueError("Invalid fault status transition snapshot.")
