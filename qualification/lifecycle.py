"""Restricted membership lifecycle writes inside the triggering business transaction."""
from dataclasses import dataclass

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, StateConflict
from common.transactions import business_savepoint
from org.models import LabMembership
from org.permissions import require_lab_leader

from .models import Qualification, QualificationRequest


@dataclass(frozen=True, slots=True)
class MembershipQualificationChanges:
    expired_ids: frozenset[int]
    invalidated_ids: frozenset[int]
    request_ids: frozenset[int]


@dataclass(frozen=True, slots=True)
class CategoryQualificationChanges:
    invalidated_ids: frozenset[int]
    request_ids: frozenset[int]


def _materialize_expired_rows(rows: list[Qualification], *, lab_id: int) -> list[int]:
    if any(row.category.lab_id != lab_id for row in rows):
        raise StateConflict("资格类别与成员关系不属于同一实验室。")
    changed = []
    for row in rows:
        row.status = Qualification.Status.EXPIRED
        row.active_marker = None
        row.invalidated_at = row.expires_at
        row.invalidated_reason = "EXPIRED"
        row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
        changed.append(row.pk)
    return changed


def expire_membership_qualifications(*, ctx: OperationContext, membership_id: int) -> frozenset[int]:
    """Materialize due facts before the caller's rejectable membership operation."""
    if not isinstance(ctx, OperationContext) or type(membership_id) is not int or not 0 < membership_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if (ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM
                or not LabMembership.objects.filter(pk=membership_id, lab_id=ctx.lab_id).exists()):
            raise AccessDenied()
        rows = list(Qualification.objects.select_for_update().filter(
            membership_id=membership_id, status=Qualification.Status.ACTIVE, expires_at__lte=ctx.now,
        ).select_related("category").order_by("pk"))
        return frozenset(_materialize_expired_rows(rows, lab_id=ctx.lab_id))


def _qualification_id_set(value) -> set[int]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise InvalidInput()
    ids = set()
    for pk in value:
        if type(pk) is not int or not 0 < pk < 2**63:
            raise InvalidInput()
        ids.add(pk)
    return ids


def expire_qualifications(
    *, ctx: OperationContext, qualification_ids: list[int] | tuple[int, ...] | set[int] | frozenset[int],
) -> list[int]:
    """Materialize explicit due temporary ACTIVE grants in one SYSTEM/LAB scope.

    C03 or another authorized coordinator holds the public transaction, planned
    User locks and revalidated scope, then passes only real candidate IDs for
    ``ctx.lab_id``. Missing, cross-lab, future, permanent, already-terminal and
    non-due IDs are skipped. Changed IDs are returned in ascending primary-key
    order; callers write SYSTEM/LAB QUALIFICATION_EXPIRED audits and required
    notifications from those actual IDs. This service never releases
    ActiveUsage, revives reservations or touches terminated authorizations.
    """
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    ids = _qualification_id_set(qualification_ids)
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM:
            raise AccessDenied()
        if not ids:
            return []
        rows = list(Qualification.objects.select_for_update().filter(
            pk__in=ids,
            membership__lab_id=ctx.lab_id,
            status=Qualification.Status.ACTIVE,
            expires_at__isnull=False,
            expires_at__lte=ctx.now,
        ).select_related("category").order_by("pk"))
        return _materialize_expired_rows(rows, lab_id=ctx.lab_id)


def invalidate_ended_membership_qualifications(*, ctx: OperationContext, membership_id: int) -> MembershipQualificationChanges:
    """After ORG ends this exact membership; caller owns locks, Session and event writes."""
    if not isinstance(ctx, OperationContext) or type(membership_id) is not int or not 0 < membership_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER, ActorRole.PLATFORM_ADMIN):
            raise AccessDenied()
        member = LabMembership.objects.filter(
            pk=membership_id, lab_id=ctx.lab_id, status=LabMembership.Status.ENDED,
            active_marker__isnull=True, ended_at=ctx.now,
        ).first()
        if member is None:
            raise AccessDenied()
        if ctx.actor_role is ActorRole.PLATFORM_ADMIN:
            if (member.end_reason != "LAB_DISSOLVED"
                    or member.role not in (LabMembership.Role.MEMBER, LabMembership.Role.LEADER)
                    or member.lab.status != "ARCHIVED" or member.lab.archived_at != ctx.now
                    or not User.objects.filter(pk=ctx.actor_id, is_active=True,
                                               account_type=User.AccountType.ADMIN).exists()):
                raise AccessDenied()
            reason = "LAB_DISSOLVED"
        elif member.role != LabMembership.Role.MEMBER or member.lab.status != "ACTIVE":
            raise AccessDenied()
        elif member.user_id == ctx.actor_id:
            if (ctx.actor_role is not ActorRole.MEMBER or member.end_reason != "LEFT"
                    or not User.objects.filter(pk=ctx.actor_id, is_active=True,
                                               account_type=User.AccountType.BUSINESS).exists()):
                raise AccessDenied()
            reason = "MEMBER_EXIT"
        else:
            if ctx.actor_role is not ActorRole.LEADER or member.end_reason != "REMOVED":
                raise AccessDenied()
            require_lab_leader(ctx.actor_id, ctx.lab_id)
            reason = "MEMBER_REMOVED"

        grants = list(Qualification.objects.select_for_update().filter(
            membership_id=member.pk, status=Qualification.Status.ACTIVE,
        ).select_related("category").order_by("pk"))
        requests = list(QualificationRequest.objects.select_for_update().filter(
            beneficiary_membership_id=member.pk, status=QualificationRequest.Status.PENDING,
        ).select_related("category").order_by("pk"))
        if (any(row.category.lab_id != ctx.lab_id for row in (*grants, *requests))
                or any(row.requested_by_id != member.user_id for row in requests)):
            raise StateConflict("资格或申请与成员关系不匹配。")
        expired, invalidated = set(), set()
        for row in grants:
            due = row.expires_at is not None and row.expires_at <= ctx.now
            row.status = Qualification.Status.EXPIRED if due else Qualification.Status.INVALIDATED
            row.active_marker = None
            row.invalidated_at = row.expires_at if due else ctx.now
            row.invalidated_reason = "EXPIRED" if due else reason
            row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
            (expired if due else invalidated).add(row.pk)
        for row in requests:
            row.status = QualificationRequest.Status.INVALIDATED
            row.invalidated_reason = reason
            row.save(update_fields=("status", "invalidated_reason"))
        return MembershipQualificationChanges(frozenset(expired), frozenset(invalidated),
                                              frozenset(row.pk for row in requests))


def invalidate_category_qualifications(*, ctx: OperationContext, category_id: int) -> CategoryQualificationChanges:
    """Invalidate current grants and pending applications after a category policy change.

    Caller holds the public business transaction, the category lock, Session and
    target account locks, and has materialized due grants before the user savepoint.
    Terminal history is never revived or overwritten.
    """
    if not isinstance(ctx, OperationContext) or type(category_id) is not int or not 0 < category_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
            raise AccessDenied()
        require_lab_leader(ctx.actor_id, ctx.lab_id)
        from equipment.models import EquipmentCategory
        category = EquipmentCategory.objects.select_for_update().filter(
            pk=category_id, lab_id=ctx.lab_id,
        ).first()
        if category is None:
            raise StateConflict("设备类别不属于当前实验室。")
        grants = list(Qualification.objects.select_for_update().filter(
            category_id=category_id, category__lab_id=ctx.lab_id,
            status=Qualification.Status.ACTIVE, active_marker=1,
        ).select_related("category").order_by("pk"))
        if any(row.expires_at is not None and row.expires_at <= ctx.now for row in grants):
            raise StateConflict("存在尚未物化的自然到期资格。")
        requests = list(QualificationRequest.objects.select_for_update().filter(
            category_id=category_id, category__lab_id=ctx.lab_id,
            status=QualificationRequest.Status.PENDING,
        ).order_by("pk"))
        invalidated = []
        for row in grants:
            row.status = Qualification.Status.INVALIDATED
            row.active_marker = None
            row.invalidated_at = ctx.now
            row.invalidated_reason = "POLICY_CHANGED"
            row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
            invalidated.append(row.pk)
        for row in requests:
            row.status = QualificationRequest.Status.INVALIDATED
            row.invalidated_reason = "POLICY_CHANGED"
            row.save(update_fields=("status", "invalidated_reason"))
        return CategoryQualificationChanges(frozenset(invalidated), frozenset(row.pk for row in requests))
