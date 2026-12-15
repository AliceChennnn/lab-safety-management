"""Audit contract for leave-driven cancellation and independent expiry."""

from common.context import OperationContext
from common.enums import ActorRole, Scope
from .models import Result

RESERVATION_ACTIONS = frozenset({"RESERVATION_CANCELLED", "RESERVATION_EXPIRED"})


def validate_reservation_fields(ctx, action, result, reason_code):
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB or result != Result.SUCCESS:
        raise ValueError("Reservation events require a verified LAB success context.")
    if action == "RESERVATION_CANCELLED":
        if ctx.actor_role is not ActorRole.LEADER or reason_code != "LEAVE_APPROVED":
            raise ValueError("Only leave-driven cancellation by the actual leader is supported.")
    elif ctx.actor_role is not ActorRole.SYSTEM or reason_code not in (None, ""):
        raise ValueError("Reservation expiry requires a system identity and no reason code.")


def validate_reservation_payload(action, before, after):
    expected = "CANCELLED" if action == "RESERVATION_CANCELLED" else "EXPIRED"
    if (type(before) is not dict or before not in ({"status": "PENDING"}, {"status": "APPROVED"})
            or type(after) is not dict or after != {"status": expected}):
        raise ValueError("Invalid reservation state transition.")
