"""Audit contract for fault lifecycle actions owned by C's fault workflows."""
from common.context import OperationContext
from common.enums import ActorRole, Scope
from .models import Result

FAULT_ACTIONS = frozenset({
    "FAULT_CLOSED",
})


def target_for(action: str) -> str:
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    return "FAULT_REPORT"


def _valid_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def validate_fault_fields(ctx, action, result, reason_code, target_id):
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    if (not isinstance(ctx, OperationContext)
            or ctx.scope is not Scope.LAB
            or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
            or not _valid_id(ctx.actor_id)
            or not _valid_id(ctx.lab_id)
            or result != Result.SUCCESS
            or reason_code != "LAB_DISSOLVED"
            or not _valid_id(target_id)):
        raise ValueError(
            "FAULT_CLOSED requires a platform admin in LAB scope, LAB_DISSOLVED and a real fault target."
        )


def validate_fault_payload(action, before, after):
    if action not in FAULT_ACTIONS:
        raise ValueError("Unsupported fault audit action.")
    if (type(before) is not dict
            or before not in ({"status": "REPORTED"}, {"status": "CONFIRMED"})
            or type(after) is not dict
            or after != {"status": "LAB_CLOSED"}):
        raise ValueError("FAULT_CLOSED only allows strict REPORTED/CONFIRMED to LAB_CLOSED status snapshots.")