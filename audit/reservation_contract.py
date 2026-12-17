"""Audit contracts for reservation writes, leave cancellation and expiry.

C07 manual submission/review/cancellation snapshots are added on top of the
M3 leave-driven cancellation and system expiry contract. The audit layer only
validates verified context and fixed snapshots; ownership, delegation and
real state transitions are bound by the triggering workflow under its locks.
"""

from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from .models import Result

RESERVATION_ACTIONS = frozenset({
    "RESERVATION_SUBMITTED",
    "RESERVATION_APPROVED",
    "RESERVATION_REJECTED",
    "RESERVATION_CANCELLED",
    "RESERVATION_EXPIRED",
})

# User-triggered actions may have an independently persisted refusal after the
# business savepoint rolls back. Expiry is a SYSTEM fact/pre-pass, not a user
# denial action; unknown commit outcomes must not synthesize a failure row.
_DENIABLE_ACTIONS = RESERVATION_ACTIONS - {"RESERVATION_EXPIRED"}
_DENIED_REASONS = frozenset({
    "RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT", "RESERVATION_CONFLICT",
})
_FAILED_REASONS = frozenset({"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"})

_HUMAN_ROLES = frozenset({ActorRole.MEMBER, ActorRole.LEADER})

# Cancellation reason codes and the roles allowed to attribute them.
# LEAVE_APPROVED keeps the stricter M3 boundary: the actual local leader
# recording the leave-approval-driven cancellation.
_CANCEL_REASON_ROLES = {
    "LEAVE_APPROVED": frozenset({ActorRole.LEADER}),
    "MEMBER_EXIT": frozenset({ActorRole.MEMBER}),
    "MEMBER_REMOVED": frozenset({ActorRole.LEADER}),
    "LAB_DISSOLVED": frozenset({ActorRole.PLATFORM_ADMIN}),
    "FAULT_CONFIRMED": frozenset({ActorRole.LEADER}),
    "ACCOUNT_DISABLED": frozenset({ActorRole.PLATFORM_ADMIN}),
    "QUALIFICATION_REVOKED": frozenset({ActorRole.LEADER}),
    "QUALIFICATION_EXPIRED": frozenset({ActorRole.SYSTEM}),
    "QUALIFICATION_LOST": frozenset({ActorRole.LEADER}),
    "POLICY_CHANGED": frozenset({ActorRole.LEADER}),
    "EQUIPMENT_ARCHIVED": frozenset({ActorRole.LEADER}),
    "OWNER_CANCELLED": frozenset({ActorRole.MEMBER, ActorRole.LEADER}),
    "LEADER_CANCELLED": frozenset({ActorRole.LEADER}),
}

_REVIEW_TRANSITIONS = {
    "RESERVATION_APPROVED": "APPROVED",
    "RESERVATION_REJECTED": "REJECTED",
}


def validate_reservation_fields(ctx, action, result, reason_code):
    if result != Result.SUCCESS:
        if action not in _DENIABLE_ACTIONS:
            raise ValueError("Reservation expiry does not accept a denial or failure record.")
        allowed = _DENIED_REASONS if result == Result.DENIED else _FAILED_REASONS
        if (not isinstance(ctx, DeniedAuditContext) or ctx.scope is not Scope.PLATFORM
                or ctx.lab_id is not None or ctx.actor_id is None
                or ctx.actor_role not in (ActorRole.BUSINESS_USER, ActorRole.MEMBER, ActorRole.LEADER)
                or reason_code not in allowed):
            raise ValueError("Invalid independent reservation denial metadata.")
        return

    if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
            or result != Result.SUCCESS):
        raise ValueError("Reservation events require a verified LAB success context.")

    if action == "RESERVATION_EXPIRED":
        if ctx.actor_role is not ActorRole.SYSTEM or reason_code not in (None, ""):
            raise ValueError("Reservation expiry requires a system identity and no reason code.")
        return

    if action == "RESERVATION_SUBMITTED":
        if ctx.actor_role not in _HUMAN_ROLES or reason_code not in (None, ""):
            raise ValueError("Reservation submission requires the acting member and no reason code.")
        return

    if action in _REVIEW_TRANSITIONS:
        if ctx.actor_role is not ActorRole.LEADER or reason_code not in (None, ""):
            raise ValueError("Reservation review requires the local leader and no reason code.")
        return

    if action == "RESERVATION_CANCELLED":
        allowed_roles = _CANCEL_REASON_ROLES.get(reason_code)
        if allowed_roles is None or ctx.actor_role not in allowed_roles:
            raise ValueError("Cancellation reason code and actor role do not match the contract.")
        return

    raise ValueError("Unsupported reservation action.")


def validate_reservation_payload(action, before, after):
    if action == "RESERVATION_SUBMITTED":
        if before is not None or type(after) is not dict:
            raise ValueError("Submission has no before snapshot and a structured after snapshot.")
        if set(after) != {"status", "approval_method"}:
            raise ValueError("Submission snapshot is restricted to status and approval_method.")
        status = after["status"]
        method = after["approval_method"]
        if status == "PENDING":
            if method != "MANUAL":
                raise ValueError("A pending reservation must use MANUAL approval.")
        elif status == "APPROVED":
            if method not in ("AUTO", "SOLE_LEADER"):
                raise ValueError("An approved reservation requires AUTO or SOLE_LEADER approval.")
        else:
            raise ValueError("Invalid submitted reservation status.")
        return

    if action in _REVIEW_TRANSITIONS:
        expected_after = _REVIEW_TRANSITIONS[action]
        if before != {"status": "PENDING"} or after != {"status": expected_after}:
            raise ValueError("Invalid reservation review transition.")
        return

    expected = "CANCELLED" if action == "RESERVATION_CANCELLED" else "EXPIRED"
    if (type(before) is not dict
            or before not in ({"status": "PENDING"}, {"status": "APPROVED"})
            or type(after) is not dict or after != {"status": expected}):
        raise ValueError("Invalid reservation state transition.")
