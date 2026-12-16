"""Restricted local-leader qualification revocation inside the caller's transaction."""
from dataclasses import dataclass
from datetime import datetime

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.models import LabMembership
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
    """Revoke an ACTIVE qualification bound to an ACTIVE membership.

    The future active-revocation workflow owns this SDD §4.2 transaction order:
      1. Open the public transaction and acquire planned locks.
      2. Revalidate Session, actual local-leader authority and target binding.
      3. Before any rejectable user business savepoint, independently call
         ``qualification.lifecycle.expire_membership_qualifications`` for the
         target membership, then write SYSTEM/LAB ``QUALIFICATION_EXPIRED``
         success audits and required notifications for returned actual IDs.
      4. Enter the user business savepoint and call this restricted function
         plus related revocation links.
      5. A rejected user operation rolls back only that savepoint; independent
         expiry facts follow the outer transaction's actual commit outcome.

    The due-ACTIVE branch here is a defensive fallback only. It must not replace
    step 3, and its EXPIRED outcome must never be recorded as
    ``QUALIFICATION_REVOKED``. Callers write ``QUALIFICATION_REVOKED`` only when
    ``changed`` is true and the returned status is REVOKED.

    A legacy ACTIVE row whose original membership already ended is rejected;
    a later membership created by rejoining never substitutes for that original
    membership. Disabling the target account does not end its membership, and a
    current local leader may revoke their own qualification without cross-approval.
    """
    if not isinstance(ctx, OperationContext) or type(qualification_id) is not int or not 0 < qualification_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
            raise AccessDenied()
        require_lab_leader(ctx.actor_id, ctx.lab_id)
        # A locking join can inspect the primary-key row before applying its
        # membership predicate. Reject foreign targets using a nonlocking read;
        # repeat the scope predicate in the actual locking query below.
        if not Qualification.objects.filter(pk=qualification_id, membership__lab_id=ctx.lab_id).exists():
            raise ResourceNotFound()
        row = (
            Qualification.objects.filter(pk=qualification_id, membership__lab_id=ctx.lab_id)
            .select_for_update(of=("self",))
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
        if (row.membership.status != LabMembership.Status.ACTIVE
                or row.membership.active_marker != 1):
            raise StateConflict("原成员关系已结束，不能主动撤销其遗留资格。")
        if row.expires_at is not None and row.expires_at <= ctx.now:
            # Defensive fallback only; normal workflow expires before the user savepoint.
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
