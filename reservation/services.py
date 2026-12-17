from datetime import UTC, datetime

from django.db import IntegrityError
from django.utils.timezone import is_aware

from accounts.models import User
from audit.models import AuditLog, Result
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import business_savepoint
from equipment.models import Equipment, EquipmentCategory
from equipment.selectors import get_equipment_in_lab, get_equipment_policy, require_booking_open
from fault.models import ActiveFault, FaultReport
from fault.selectors import get_open_fault
from leave.selectors import has_approved_leave_conflict
from org.models import Lab, LabMembership
from org.permissions import (
    ReviewAction, SoleLeaderAction, is_sole_leader_exception_applicable,
    require_cross_approval, require_lab_member,
)
from org.selectors import get_effective_leader_user_ids
from qualification.selectors import require_qualification_for_interval
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .selectors import _UNSTARTED_STATUSES, _reservations_in_lab, has_reservation_conflict
from .validation import (
    SLOT_DURATION, START_GRACE_PERIOD, _normalize_range, _normalize_time, _validate_id,
    validate_reservation_interval,
)


_CANCELLATION_ROLES = {
    "EQUIPMENT_ARCHIVED": (ActorRole.LEADER,),
    "QUALIFICATION_EXPIRED": (ActorRole.SYSTEM,),
    "QUALIFICATION_LOST": (ActorRole.LEADER,),
    "QUALIFICATION_REVOKED": (ActorRole.LEADER,),
    "POLICY_CHANGED": (ActorRole.LEADER,),
    "LEAVE_APPROVED": (ActorRole.LEADER,),
    "MEMBER_EXIT": (ActorRole.MEMBER,),
    "MEMBER_REMOVED": (ActorRole.LEADER,),
    "LAB_DISSOLVED": (ActorRole.PLATFORM_ADMIN,),
    "ACCOUNT_DISABLED": (ActorRole.PLATFORM_ADMIN,),
    "FAULT_CONFIRMED": (ActorRole.LEADER,),
    "OWNER_CANCELLED": (ActorRole.MEMBER, ActorRole.LEADER),
    "LEADER_CANCELLED": (ActorRole.LEADER,),
}


def _scoped_reservation(reservation_id: int, ctx: OperationContext) -> Reservation:
    _validate_id(reservation_id)
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB:
        raise InvalidInput()
    try:
        return _reservations_in_lab(ctx.lab_id).get(pk=reservation_id)
    except Reservation.DoesNotExist:
        raise ResourceNotFound() from None


def allocate_reservation_slots(reservation_id: int, *, ctx: OperationContext) -> list[ReservationSlot]:
    """Create all slots in the caller's authorized approval transaction.

    The caller owns authorization, current device and qualification checks,
    expiry processing, and the APPROVED transition.
    """
    try:
        with business_savepoint():
            reservation = _scoped_reservation(reservation_id, ctx)
            if reservation.status != Reservation.Status.APPROVED:
                raise StateConflict()
            if reservation.effective_end_at != reservation.end_at:
                raise ServiceUnavailable()
            validate_reservation_interval(
                start_at=reservation.start_at, end_at=reservation.end_at, now=ctx.now,
            )

            count = (reservation.end_at - reservation.start_at) // SLOT_DURATION
            starts = [reservation.start_at + offset * SLOT_DURATION for offset in range(count)]
            slots = reservation.slots.order_by("slot_start", "pk")
            existing = list(slots)
            if existing:
                expected = [(reservation.equipment_id, start) for start in starts]
                if [(slot.equipment_id, slot.slot_start) for slot in existing] != expected:
                    raise ServiceUnavailable()
                return existing

            ReservationSlot.objects.bulk_create([
                ReservationSlot(
                    reservation=reservation, equipment_id=reservation.equipment_id, slot_start=start,
                )
                for start in starts
            ])
            return list(slots.all())
    except IntegrityError as error:
        if error.args and error.args[0] == 1062:
            raise ResourceConflict() from None
        raise


def _completion_cutoff(reservation: Reservation, ended_at: datetime) -> datetime:
    if ended_at >= reservation.end_at:
        return reservation.end_at
    ended_at = ended_at.astimezone(UTC)
    boundary = ended_at.replace(minute=ended_at.minute // 30 * 30, second=0, microsecond=0)
    if ended_at == boundary:
        return boundary
    if reservation.end_at - boundary <= SLOT_DURATION:
        return reservation.end_at
    return boundary + SLOT_DURATION


def release_reservation_slots(
    reservation_id: int, *, from_at: datetime | None = None, ctx: OperationContext,
) -> int:
    """Release slots in the same transaction as the authorized state transition.

    Full release applies to an unused terminal reservation. Completion releases
    only whole remaining slots, starting at the persisted effective end.
    """
    with business_savepoint():
        reservation = _scoped_reservation(reservation_id, ctx)
        slots = reservation.slots.all()
        if from_at is None:
            if reservation.status not in (
                Reservation.Status.CANCELLED, Reservation.Status.EXPIRED, Reservation.Status.REJECTED,
            ):
                raise StateConflict()
            if hasattr(reservation, "usagerecord"):
                raise ServiceUnavailable()
        else:
            if reservation.status != Reservation.Status.COMPLETED:
                raise StateConflict()
            if not isinstance(from_at, datetime) or not is_aware(from_at):
                raise InvalidInput()
            ended_at = getattr(getattr(reservation, "usagerecord", None), "ended_at", None)
            if ended_at is None or ended_at < reservation.start_at:
                raise ServiceUnavailable()
            cutoff = _completion_cutoff(reservation, ended_at)
            if cutoff != reservation.effective_end_at:
                raise ServiceUnavailable()
            if from_at.astimezone(UTC) != cutoff.astimezone(UTC):
                raise InvalidInput()
            slots = slots.filter(slot_start__gte=cutoff, slot_start__lt=reservation.end_at)

        if slots.exclude(equipment_id=reservation.equipment_id).exists():
            raise ServiceUnavailable()
        deleted, _ = slots.delete()
        return deleted


def _require_lab_context(ctx: OperationContext) -> None:
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB:
        raise InvalidInput()
    _validate_id(ctx.lab_id)


def _reservation_id_set(reservation_ids) -> set[int]:
    if not isinstance(reservation_ids, (list, tuple, set, frozenset)):
        raise InvalidInput()
    return {_validate_id(reservation_id) for reservation_id in reservation_ids}


def _lock_reservations(lab_id: int, reservation_ids: set[int]) -> list[Reservation]:
    rows = _reservations_in_lab(lab_id).filter(pk__in=reservation_ids)
    return list(rows.select_for_update(of=("self",)).order_by("pk"))


def _is_due(reservation: Reservation, now: datetime) -> bool:
    if reservation.status == Reservation.Status.PENDING:
        return now >= reservation.start_at
    return reservation.status == Reservation.Status.APPROVED and now - reservation.start_at >= START_GRACE_PERIOD


def _store_unstarted_transition(reservation: Reservation, status, *, ctx: OperationContext, fields=()) -> None:
    reservation.status = status
    reservation.updated_at = ctx.now
    reservation.save(update_fields=("status", "updated_at", *fields))
    release_reservation_slots(reservation.pk, ctx=ctx)


def _disabled_owner_membership(ctx, user_id: int, ids: set[int]) -> int:
    user_id = _validate_id(user_id)
    if not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True).exists():
        raise AccessDenied()
    membership_id = LabMembership.objects.filter(
        lab_id=ctx.lab_id, lab__status=Lab.Status.ACTIVE, user_id=user_id,
        user__account_type=User.AccountType.BUSINESS, user__is_active=False,
        status=LabMembership.Status.ACTIVE, active_marker=1,
    ).values_list("pk", flat=True).first()
    if membership_id is None:
        raise ResourceNotFound()
    local_ids = _reservations_in_lab(ctx.lab_id).filter(
        pk__in=ids, membership_id=membership_id,
    ).values_list("pk", flat=True)
    if set(local_ids) != ids:
        raise ResourceNotFound()
    return membership_id


def _require_ordinary_archive(ctx: OperationContext, ids: set[int]) -> int:
    bindings = dict(_reservations_in_lab(ctx.lab_id).filter(pk__in=ids).values_list("pk", "equipment_id"))
    if set(bindings) != ids:
        raise ResourceNotFound()
    device_ids = set(bindings.values())
    if len(device_ids) != 1:
        raise StateConflict("归档取消只能处理同一台设备的预约。")
    equipment_id = device_ids.pop()
    equipment = Equipment.objects.select_for_update(of=("self",)).filter(
        pk=equipment_id, lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
    ).first()
    if equipment is None:
        raise ResourceNotFound()

    if (equipment.status != Equipment.Status.ARCHIVED or equipment.booking_open
            or not AuditLog.objects.filter(
                action="EQUIPMENT_ARCHIVED", result=Result.SUCCESS, target_type="EQUIPMENT", target_id=equipment_id,
                scope=Scope.LAB, lab_id=ctx.lab_id, actor_role=ActorRole.LEADER, actor_id=ctx.actor_id,
                request_id=ctx.request_id, occurred_at=ctx.now, reason_code="",
                before_data={"status": Equipment.Status.AVAILABLE},
                after_data={"status": Equipment.Status.ARCHIVED, "booking_open": False},
            ).exists()):
        raise StateConflict("缺少本次普通设备归档的成功记录。")
    if (ActiveUsage.objects.filter(equipment_id=equipment_id).exists()
            or UsageRecord.objects.filter(reservation__equipment_id=equipment_id, ended_at__isnull=True).exists()
            or Reservation.objects.filter(equipment_id=equipment_id, status=Reservation.Status.IN_USE).exists()):
        raise StateConflict("存在未结束实际使用。")
    if (ActiveFault.objects.filter(equipment_id=equipment_id).exists()
            or FaultReport.objects.filter(equipment_id=equipment_id, status__in=FaultReport.OPEN_STATUSES).exists()):
        raise StateConflict("存在未关闭故障。")
    return equipment_id


def cancel_unstarted_reservations(
    *, reservation_ids, reason_code: str, ctx: OperationContext, affected_user_id: int | None = None,
) -> list[int]:
    """Cancel authorized unstarted reservations after the caller synchronizes due facts."""
    with business_savepoint():
        _require_lab_context(ctx)
        if not isinstance(reason_code, str) or reason_code not in _CANCELLATION_ROLES:
            raise InvalidInput()
        if ctx.actor_role not in _CANCELLATION_ROLES[reason_code]:
            raise AccessDenied()
        ids = _reservation_id_set(reservation_ids)
        disabled_membership = None
        archived_equipment_id = None
        if reason_code == "ACCOUNT_DISABLED":
            disabled_membership = _disabled_owner_membership(ctx, affected_user_id, ids)
        elif affected_user_id is not None:
            raise InvalidInput()
        if reason_code == "QUALIFICATION_LOST":
            _require_current_actor(ctx)
            local_ids = _reservations_in_lab(ctx.lab_id).filter(pk__in=ids).values_list("pk", flat=True)
            if set(local_ids) != ids:
                raise ResourceNotFound()
        if reason_code == "EQUIPMENT_ARCHIVED":
            _require_current_actor(ctx)
            if not ids:
                return []
            archived_equipment_id = _require_ordinary_archive(ctx, ids)
        rows = _lock_reservations(ctx.lab_id, ids)
        if (len(rows) != len(ids)
                or (disabled_membership is not None and any(row.membership_id != disabled_membership for row in rows))
                or (archived_equipment_id is not None and any(row.equipment_id != archived_equipment_id for row in rows))):
            raise ResourceNotFound()
        if reason_code in ("OWNER_CANCELLED", "LEADER_CANCELLED"):
            actor = _require_current_actor(ctx)
            if reason_code == "OWNER_CANCELLED" and any(row.membership_id != actor.pk for row in rows):
                raise ResourceNotFound()
        if reason_code in ("QUALIFICATION_REVOKED", "POLICY_CHANGED"):
            _require_current_actor(ctx)

        now = _normalize_time(ctx.now)
        unstarted = [row for row in rows if row.status in _UNSTARTED_STATUSES]
        if any(_is_due(row, now) for row in unstarted):
            raise StateConflict("请先同步已到期的预约。")
        for row in unstarted:
            row.cancelled_by_id = ctx.actor_id
            row.cancelled_at = ctx.now
            row.cancel_reason = reason_code
            _store_unstarted_transition(
                row, Reservation.Status.CANCELLED, ctx=ctx,
                fields=("cancelled_by", "cancelled_at", "cancel_reason"),
            )
        return [row.pk for row in unstarted]


def expire_reservations(*, now: datetime, reservation_ids, ctx: OperationContext) -> list[int]:
    """Materialize due reservations from explicit IDs in one SYSTEM lab scope."""
    with business_savepoint():
        _require_lab_context(ctx)
        if ctx.actor_role is not ActorRole.SYSTEM:
            raise AccessDenied()
        now = _normalize_time(now)
        if now != _normalize_time(ctx.now):
            raise InvalidInput()
        ids = _reservation_id_set(reservation_ids)
        due = [row for row in _lock_reservations(ctx.lab_id, ids) if _is_due(row, now)]
        for row in due:
            _store_unstarted_transition(row, Reservation.Status.EXPIRED, ctx=ctx)
        return [row.pk for row in due]


def _require_current_actor(ctx: OperationContext) -> LabMembership:
    _require_lab_context(ctx)
    if ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
        raise AccessDenied()
    membership = require_lab_member(ctx.actor_id, ctx.lab_id)
    if membership.role != ctx.actor_role.value:
        raise AccessDenied()
    return membership


def require_reservation_access(
    reservation_id: int, *, ctx: OperationContext, review: bool = False,
) -> Reservation:
    """Bind the actual row before resolving effects such as independent expiry."""
    actor = _require_current_actor(ctx)
    reservation = _scoped_reservation(reservation_id, ctx)
    if reservation.membership_id != actor.pk and ctx.actor_role is not ActorRole.LEADER:
        raise ResourceNotFound()
    if review and (
        ctx.actor_role is not ActorRole.LEADER or reservation.membership.user_id == ctx.actor_id
    ):
        raise AccessDenied()
    return reservation


def _require_available_interval(*, equipment_id, membership_id, start_at, end_at, now):
    equipment = require_booking_open(equipment_id)
    if get_open_fault(equipment.pk) is not None:
        raise StateConflict("设备有尚未关闭的故障。")
    require_qualification_for_interval(
        membership_id=membership_id, equipment_id=equipment.pk, start_at=start_at, end_at=end_at, now=now,
    )
    if has_approved_leave_conflict(membership_id=membership_id, start_at=start_at, end_at=end_at, now=now):
        raise StateConflict("预约时段与已批准请假冲突。")
    if has_reservation_conflict(equipment_id=equipment.pk, start_at=start_at, end_at=end_at, now=now):
        raise ResourceConflict()


def submit_reservation(
    *, equipment_id: int, start_at: datetime, end_at: datetime, ctx: OperationContext,
) -> Reservation:
    """Write a validated submission inside the caller's authenticated transaction."""
    with business_savepoint():
        member = _require_current_actor(ctx)
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        start_at, end_at = _normalize_range(start_at, end_at)
        validate_reservation_interval(start_at=start_at, end_at=end_at, now=ctx.now)
        _require_available_interval(
            equipment_id=equipment.pk, membership_id=member.pk,
            start_at=start_at, end_at=end_at, now=ctx.now,
        )
        policy = get_equipment_policy(equipment.pk)
        picked_method = Reservation.ApprovalMethod.AUTO
        status = Reservation.Status.APPROVED
        if policy.approval_mode == EquipmentCategory.ApprovalMode.MANUAL:
            sole_leader = is_sole_leader_exception_applicable(
                lab_id=ctx.lab_id, actor_user_id=ctx.actor_id, beneficiary_membership_id=member.pk,
                action=SoleLeaderAction.SUBMIT_MANUAL_RESERVATION,
            )
            if sole_leader:
                picked_method = Reservation.ApprovalMethod.SOLE_LEADER
            else:
                if not any(user_id != ctx.actor_id for user_id in get_effective_leader_user_ids(ctx.lab_id)):
                    raise StateConflict("当前没有可审批此预约的其他有效负责人。")
                picked_method = Reservation.ApprovalMethod.MANUAL
                status = Reservation.Status.PENDING

        reservation = Reservation.objects.create(
            membership=member,
            equipment=equipment,
            start_at=start_at,
            end_at=end_at,
            effective_end_at=end_at,
            status=status,
            approval_method=picked_method,
            reviewed_by_id=ctx.actor_id if picked_method == Reservation.ApprovalMethod.SOLE_LEADER else None,
            reviewed_at=ctx.now if status == Reservation.Status.APPROVED else None,
            created_at=ctx.now,
            updated_at=ctx.now,
            lab_name_snapshot=equipment.lab.name,
            equipment_name_snapshot=equipment.name,
        )
        if status == Reservation.Status.APPROVED:
            allocate_reservation_slots(reservation.pk, ctx=ctx)
        return reservation


def _reviewable_reservation(reservation_id: int, ctx: OperationContext) -> Reservation:
    reservation = require_reservation_access(reservation_id, ctx=ctx, review=True)
    if (
        reservation.status != Reservation.Status.PENDING
        or reservation.approval_method != Reservation.ApprovalMethod.MANUAL
        or _is_due(reservation, ctx.now)
    ):
        raise StateConflict()
    require_cross_approval(
        lab_id=ctx.lab_id,
        reviewer_user_id=ctx.actor_id,
        beneficiary_membership_id=reservation.membership_id,
        action=ReviewAction.RESERVATION,
    )
    return reservation


def approve_reservation(*, reservation_id: int, ctx: OperationContext) -> Reservation:
    with business_savepoint():
        reservation = _reviewable_reservation(reservation_id, ctx)
        _require_available_interval(
            equipment_id=reservation.equipment_id, membership_id=reservation.membership_id,
            start_at=reservation.start_at, end_at=reservation.end_at, now=ctx.now,
        )
        reservation.status = Reservation.Status.APPROVED
        reservation.reviewed_by_id = ctx.actor_id
        reservation.reviewed_at = reservation.updated_at = ctx.now
        reservation.save(update_fields=("status", "reviewed_by", "reviewed_at", "updated_at"))
        allocate_reservation_slots(reservation.pk, ctx=ctx)
        return reservation


def reject_reservation(*, reservation_id: int, reason: str, ctx: OperationContext) -> Reservation:
    with business_savepoint():
        reservation = _reviewable_reservation(reservation_id, ctx)
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
            raise InvalidInput("请输入不超过 500 字的驳回理由。")
        reservation.review_reason = reason.strip()
        reservation.reviewed_by_id = ctx.actor_id
        reservation.reviewed_at = ctx.now
        _store_unstarted_transition(
            reservation, Reservation.Status.REJECTED, ctx=ctx,
            fields=("review_reason", "reviewed_by", "reviewed_at"),
        )
        return reservation


def cancel_reservation(*, reservation_id: int, ctx: OperationContext, reason: str = "") -> Reservation:
    with business_savepoint():
        reservation = require_reservation_access(reservation_id, ctx=ctx)
        if reservation.status not in _UNSTARTED_STATUSES:
            raise StateConflict()
        code = reservation_cancellation_reason(reservation, ctx=ctx)
        if not isinstance(reason, str) or len(reason) > 500:
            raise InvalidInput()
        explanation = reason.strip()
        if code == "LEADER_CANCELLED" and not explanation:
            raise InvalidInput("负责人取消他人预约时须填写理由。")
        changed = cancel_unstarted_reservations(
            reservation_ids=(reservation_id,), reason_code=code, ctx=ctx,
        )
        if changed != [reservation_id]:
            raise ServiceUnavailable()
        reservation.refresh_from_db()
        if explanation:
            reservation.cancellation_note = explanation
            reservation.save(update_fields=("cancellation_note",))
        return reservation


def reservation_cancellation_reason(reservation: Reservation, *, ctx: OperationContext) -> str:
    actor = _require_current_actor(ctx)
    return "OWNER_CANCELLED" if reservation.membership_id == actor.pk else "LEADER_CANCELLED"
