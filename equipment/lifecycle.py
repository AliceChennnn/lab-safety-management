"""Restricted equipment request invalidation for ORG authority changes."""
from accounts.models import User
from audit.models import AuditLog, Result
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput
from common.transactions import business_savepoint
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader

from .models import EquipmentPolicyRequest


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


_CREATION_KINDS = (
    EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
    EquipmentPolicyRequest.Kind.ADD_EQUIPMENT,
)


def _invalidate_rows(rows) -> list[int]:
    ids = [row.pk for row in rows]
    if ids:
        EquipmentPolicyRequest.objects.filter(pk__in=ids).update(
            status=EquipmentPolicyRequest.Status.INVALIDATED,
        )
    return ids


def _member_creation_requests(member, now):
    # Creation requests are not linked to membership, so limit the candidates to
    # the actual membership interval. The caller holds the subject's User lock.
    return list(EquipmentPolicyRequest.objects.select_for_update().filter(
        lab_id=member.lab_id, requested_by_id=member.user_id,
        status=EquipmentPolicyRequest.Status.PENDING, request_type__in=_CREATION_KINDS,
        created_at__gte=member.joined_at, created_at__lte=now,
    ).order_by("pk"))


def _invalidate_member_requests(member, now):
    return _invalidate_rows(_member_creation_requests(member, now))


def invalidate_ended_membership_requests(*, ctx: OperationContext, membership_id: int) -> list[int]:
    """After the exact member is ended within the caller's authorized transaction."""
    if not isinstance(ctx, OperationContext) or not _valid_id(membership_id):
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
            raise AccessDenied()
        member = LabMembership.objects.filter(
            pk=membership_id, lab_id=ctx.lab_id, status=LabMembership.Status.ENDED,
            active_marker__isnull=True, role=LabMembership.Role.MEMBER, ended_at=ctx.now,
            lab__status="ACTIVE",
        ).first()
        if member is None:
            raise AccessDenied()
        if member.user_id == ctx.actor_id:
            if (ctx.actor_role is not ActorRole.MEMBER or member.end_reason != "LEFT"
                    or not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.BUSINESS,
                                               is_active=True).exists()):
                raise AccessDenied()
        else:
            if ctx.actor_role is not ActorRole.LEADER or member.end_reason != "REMOVED":
                raise AccessDenied()
            require_lab_leader(ctx.actor_id, ctx.lab_id)
        return _invalidate_member_requests(member, ctx.now)


def invalidate_demoted_leader_requests(*, ctx: OperationContext, membership_id: int) -> list[int]:
    """After a platform admin's same-transaction, audited leader removal."""
    if not isinstance(ctx, OperationContext) or not _valid_id(membership_id):
        raise InvalidInput()
    with business_savepoint():
        if (ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
                or not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.ADMIN,
                                           is_active=True).exists()):
            raise AccessDenied()
        member = LabMembership.objects.filter(
            pk=membership_id, lab_id=ctx.lab_id, status=LabMembership.Status.ACTIVE,
            active_marker=1, role=LabMembership.Role.MEMBER, lab__status="ACTIVE",
        ).first()
        if member is None or not AuditLog.objects.filter(
            actor_id=ctx.actor_id, actor_role=ActorRole.PLATFORM_ADMIN, scope=Scope.LAB, lab_id=ctx.lab_id,
            action="LAB_LEADER_REMOVED", target_type="LAB_MEMBERSHIP", target_id=membership_id,
            result=Result.SUCCESS, reason_code="", occurred_at=ctx.now, request_id=ctx.request_id,
            before_data={"role": "LEADER"}, after_data={"role": "MEMBER"},
        ).exists():
            raise AccessDenied()
        return _invalidate_member_requests(member, ctx.now)


def invalidate_dissolved_lab_requests(*, ctx: OperationContext, lab_id: int) -> list[int]:
    """Invalidate all pending creation requests after the lab is archived.

    The trusted ORG dissolution workflow owns occupancy, membership, reservation,
    leave, fault and equipment-open checks, and calls this service in its transaction.
    Archival at the lock-derived time is the same terminal fact used by LEAVE/QUAL;
    this module does not require a second LAB_DISSOLVED audit row before the write.
    """
    if not isinstance(ctx, OperationContext) or not _valid_id(lab_id):
        raise InvalidInput()
    with business_savepoint():
        if (ctx.scope is not Scope.LAB or ctx.lab_id != lab_id
                or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
                or not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.ADMIN,
                                           is_active=True).exists()):
            raise AccessDenied()
        lab = Lab.objects.select_for_update().filter(
            pk=lab_id, status=Lab.Status.ARCHIVED, archived_at=ctx.now,
        ).first()
        if lab is None:
            raise AccessDenied()
        rows = list(EquipmentPolicyRequest.objects.select_for_update().filter(
            lab_id=lab_id, status=EquipmentPolicyRequest.Status.PENDING,
            request_type__in=_CREATION_KINDS,
        ).order_by("pk"))
        return _invalidate_rows(rows)
