"""Restricted local-leader qualification revocation inside the caller's transaction."""
from dataclasses import dataclass
from datetime import datetime

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.permissions import require_lab_leader

from .models import Qualification

EXPIRED_REASON = "EXPIRED"
REVOKED_REASON = "REVOKED"


@dataclass(frozen=True, slots=True)
class QualificationRevocationResult:
    """Actual outcome for one target; only ``changed`` may trigger audit/notification."""

    qualification_id: int
    status: str
    invalidated_at: datetime | None
    invalidated_reason: str
    changed: bool


def _result(row: Qualification, *, changed: bool) -> QualificationRevocationResult:
    return QualificationRevocationResult(
        qualification_id=row.pk,
        status=row.status,
        invalidated_at=row.invalidated_at,
        invalidated_reason=row.invalidated_reason,
        changed=changed,
    )


def revoke_qualification(*, ctx: OperationContext, qualification_id: int) -> QualificationRevocationResult:
    """Revoke an ACTIVE local qualification; due grants are materialized as EXPIRED instead.

    Caller owns the public business transaction, planned User/membership/category
    locks, Session revalidation and success audit/notification writes. This
    restricted entry never opens a business workflow or touches RES/USAGE.
    """
    if not isinstance(ctx, OperationContext) or type(qualification_id) is not int or not 0 < qualification_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
            raise AccessDenied()
        require_lab_leader(ctx.actor_id, ctx.lab_id)
        row = (
            Qualification.objects.select_for_update()
            .select_related("membership", "category")
            .filter(pk=qualification_id)
            .first()
        )
        if row is None or row.membership.lab_id != ctx.lab_id:
            raise ResourceNotFound()
        if row.category.lab_id != ctx.lab_id:
            raise StateConflict("资格类别与成员关系不属于同一实验室。")
        if row.status == Qualification.Status.REVOKED:
            # A repeated call is an idempotent no-op and keeps the first fact.
            return _result(row, changed=False)
        if row.status != Qualification.Status.ACTIVE:
            raise StateConflict("仅有效资格可以主动撤销。")
        if row.expires_at is not None and row.expires_at <= ctx.now:
            # Natural expiry wins and must never be reported as a leader revocation.
            row.status = Qualification.Status.EXPIRED
            row.active_marker = None
            row.invalidated_at = row.expires_at
            row.invalidated_reason = EXPIRED_REASON
            row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
            return _result(row, changed=True)
        if row.valid_from > ctx.now:
            raise StateConflict("资格尚未生效。")
        row.status = Qualification.Status.REVOKED
        row.active_marker = None
        row.invalidated_at = ctx.now
        row.invalidated_reason = REVOKED_REASON
        row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
        return _result(row, changed=True)