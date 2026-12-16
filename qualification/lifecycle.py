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
        if any(row.category.lab_id != ctx.lab_id for row in rows):
            raise StateConflict("资格类别与成员关系不属于同一实验室。")
        for row in rows:
            row.status = Qualification.Status.EXPIRED
            row.active_marker = None
            row.invalidated_at = row.expires_at
            row.invalidated_reason = "EXPIRED"
            row.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
        return frozenset(row.pk for row in rows)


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
            row.save(update_fields=("status",))
        return MembershipQualificationChanges(frozenset(expired), frozenset(invalidated),
                                              frozenset(row.pk for row in requests))
