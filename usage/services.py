from datetime import UTC, datetime

from django.db.models import Q
from django.utils.timezone import is_aware

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from equipment.selectors import require_booking_open
from fault.selectors import get_open_fault
from leave.selectors import has_approved_leave_conflict
from org.permissions import require_lab_member
from qualification.selectors import require_qualification_for_interval
from reservation.models import Reservation
from reservation.selectors import _reservations_in_lab
from reservation.services import _completion_cutoff, release_reservation_slots
from reservation.validation import START_GRACE_PERIOD

from .models import ActiveUsage, UsageAnomaly, UsageRecord
from .selectors import _validate_id, get_active_usage


def record_usage_anomaly_state(
    *, usage_id: int, anomaly_type: UsageAnomaly.Type, occurred_at: datetime, ctx: OperationContext
) -> tuple[UsageAnomaly, bool]:
    """Persist an anomaly for a locked, authorized workflow without releasing occupancy.

    The workflow authorizes the actor and event before calling, processes due events,
    and writes required notifications and audit in its outer transaction.
    """
    if (
        type(usage_id) is not int
        or not 0 < usage_id < 2**63
        or not isinstance(ctx, OperationContext)
        or ctx.scope is not Scope.LAB
        or not isinstance(occurred_at, datetime)
        or not is_aware(occurred_at)
    ):
        raise InvalidInput()
    try:
        anomaly_type = UsageAnomaly.Type(anomaly_type)
        occurred_at = occurred_at.astimezone(UTC)
        detected_at = ctx.now.astimezone(UTC)
    except (TypeError, ValueError, OverflowError) as error:
        raise InvalidInput() from error
    if occurred_at > detected_at:
        raise InvalidInput()

    with business_savepoint():
        try:
            usage = UsageRecord.objects.select_related("reservation").get(
                pk=usage_id,
                reservation__membership__lab_id=ctx.lab_id,
                reservation__equipment__lab_id=ctx.lab_id,
            )
        except UsageRecord.DoesNotExist:
            raise ResourceNotFound() from None

        if usage.ended_at is not None:
            raise StateConflict("实际使用已结束。")
        reservation = usage.reservation
        if (
            reservation.status != Reservation.Status.IN_USE
            or not ActiveUsage.objects.filter(usage=usage, equipment_id=reservation.equipment_id).exists()
        ):
            raise ServiceUnavailable()
        cutoff = reservation.end_at
        if occurred_at < usage.started_at or (
            anomaly_type == UsageAnomaly.Type.OVERDUE and occurred_at != cutoff
        ):
            raise InvalidInput()

        anomaly, created = UsageAnomaly.objects.get_or_create(
            usage=usage,
            anomaly_type=anomaly_type,
            defaults={"occurred_at": occurred_at, "detected_at": detected_at},
        )
        # A bounded QUAL batch may reach this record after USAGE has already
        # recorded a later cutoff. Only an earlier verified expiry can move it back.
        earlier_expiry = (
            created and ctx.actor_role is ActorRole.SYSTEM and anomaly_type == UsageAnomaly.Type.QUALIFICATION_LOST
            and usage.authorization_ended_at is not None and anomaly.occurred_at < usage.authorization_ended_at
        )
        if usage.authorization_ended_at is None or earlier_expiry:
            # The scheduled cutoff is effective even when a later event is detected first.
            if cutoff <= anomaly.occurred_at:
                usage.authorization_ended_at = cutoff
                usage.authorization_end_reason = UsageAnomaly.Type.OVERDUE
            else:
                usage.authorization_ended_at = anomaly.occurred_at
                usage.authorization_end_reason = anomaly.anomaly_type
            usage.save(update_fields=["authorization_ended_at", "authorization_end_reason"])
        return anomaly, created


NORMAL_CONDITION = "NORMAL"
FAULT_CONDITION = "FAULT"


def _actor_membership(ctx: OperationContext):
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
        raise AccessDenied()
    membership = require_lab_member(ctx.actor_id, ctx.lab_id)
    if membership.role != ctx.actor_role.value:
        raise AccessDenied()
    return membership


def get_own_usage_reservation(*, reservation_id: int, ctx: OperationContext) -> Reservation:
    """Bind a start or before-use report to the actor's own current membership."""
    _validate_id(reservation_id)
    actor = _actor_membership(ctx)
    try:
        return _reservations_in_lab(ctx.lab_id).get(pk=reservation_id, membership=actor)
    except Reservation.DoesNotExist:
        raise ResourceNotFound() from None


def get_finish_usage_target(*, usage_id: int, ctx: OperationContext) -> tuple[UsageRecord, UsageRecord.EndMethod]:
    """Return the scoped usage and the server-derived owner or delegate method."""
    _validate_id(usage_id)
    actor = _actor_membership(ctx)
    try:
        usage = UsageRecord.objects.select_related("reservation__membership").get(
            pk=usage_id, reservation_id__in=_reservations_in_lab(ctx.lab_id).values("pk"),
        )
    except UsageRecord.DoesNotExist:
        raise ResourceNotFound() from None
    if usage.reservation.membership_id == actor.pk:
        return usage, UsageRecord.EndMethod.OWNER
    if ctx.actor_role is ActorRole.LEADER and usage.reservation.membership.user_id != actor.user_id:
        return usage, UsageRecord.EndMethod.LEADER
    raise ResourceNotFound()


def require_usage_start_window(*, reservation: Reservation, now: datetime) -> None:
    if reservation.status != Reservation.Status.APPROVED:
        raise StateConflict("只有有效的已批准预约可以开始使用。")
    if not reservation.start_at <= now < reservation.start_at + START_GRACE_PERIOD:
        raise StateConflict("当前时间不在预约开始后 15 分钟的开始窗口内。")
    if reservation.effective_end_at != reservation.end_at or now >= reservation.end_at:
        raise ServiceUnavailable()


class UsageStartBlocked(StateConflict):
    """An expected start refusal with a safe, actionable suggestion for the owner."""

    def __init__(self, safe_message: str, suggestion: str):
        super().__init__(safe_message)
        self.suggestion = suggestion


class OccupiedForStart(UsageStartBlocked):
    """The device has a verified, unfinished actual use."""


def require_normal_usage_start(*, reservation: Reservation, now: datetime) -> None:
    """Read start conditions for an already authorized reservation, without changing state."""
    require_usage_start_window(reservation=reservation, now=now)
    device_id = reservation.equipment_id
    try:
        require_booking_open(device_id)
    except StateConflict as error:
        raise UsageStartBlocked(error.safe_message, "请联系负责人核实设备状态和开放安排。") from error
    if get_open_fault(device_id) is not None:
        raise UsageStartBlocked("设备存在尚未关闭的故障。", "请停止相关操作并联系负责人。")
    try:
        require_qualification_for_interval(
            membership_id=reservation.membership_id, equipment_id=device_id,
            start_at=reservation.start_at, end_at=reservation.end_at, now=now,
        )
    except StateConflict as error:
        raise UsageStartBlocked(error.safe_message, "请查看本人资格或联系负责人。") from error
    if has_approved_leave_conflict(
        membership_id=reservation.membership_id,
        start_at=reservation.start_at, end_at=reservation.end_at, now=now,
    ):
        raise UsageStartBlocked("预约的剩余时段与已批准请假冲突。", "请查看本人的请假安排。")
    active = get_active_usage(device_id)
    if active is not None:
        if active.reservation.status != Reservation.Status.IN_USE:
            raise ServiceUnavailable()
        raise OccupiedForStart(
            "设备仍有未结束的实际使用。", "请联系负责人核实实际停止情况，切勿直接接手设备。",
        )
    # A missing occupation marker must never make an unfinished use appear available.
    if (
        UsageRecord.objects.filter(
            Q(reservation=reservation) | Q(reservation__equipment_id=device_id, ended_at__isnull=True),
        ).exists()
        or Reservation.objects.filter(equipment_id=device_id, status=Reservation.Status.IN_USE).exists()
    ):
        raise ServiceUnavailable()


def start_usage_state(*, reservation_id: int, ctx: OperationContext) -> UsageRecord:
    """Record normal start. Caller owns authenticated transaction and expiry prepass."""
    with business_savepoint():
        reservation = get_own_usage_reservation(reservation_id=reservation_id, ctx=ctx)
        require_normal_usage_start(reservation=reservation, now=ctx.now)

        usage = UsageRecord.objects.create(
            reservation=reservation, started_at=ctx.now, start_condition=NORMAL_CONDITION,
        )
        ActiveUsage.objects.create(equipment_id=reservation.equipment_id, usage=usage)
        reservation.status = Reservation.Status.IN_USE
        reservation.updated_at = ctx.now
        reservation.save(update_fields=("status", "updated_at"))
        return usage


def validate_finish_usage_input(*, condition: str, confirmed_stopped: bool, remark: str, reason: str) -> None:
    if not isinstance(condition, str) or condition not in (NORMAL_CONDITION, FAULT_CONDITION):
        raise InvalidInput()
    if type(confirmed_stopped) is not bool:
        raise InvalidInput()
    if not isinstance(remark, str) or len(remark) > UsageRecord._meta.get_field("remark").max_length:
        raise InvalidInput()
    if not isinstance(reason, str) or len(reason) > UsageRecord._meta.get_field("end_reason").max_length:
        raise InvalidInput()


def finish_usage_state(
    *, usage_id: int, condition: str, confirmed_stopped: bool, remark: str, reason: str, ctx: OperationContext,
) -> UsageRecord:
    """Record confirmed stop and release only remaining full reservation slots."""
    validate_finish_usage_input(
        condition=condition, confirmed_stopped=confirmed_stopped, remark=remark, reason=reason,
    )
    with business_savepoint():
        usage, method = get_finish_usage_target(usage_id=usage_id, ctx=ctx)
        if not confirmed_stopped:
            raise StateConflict("请先确认设备已实际安全停止。")
        end_reason = reason.strip() if method == UsageRecord.EndMethod.LEADER else ""
        if method == UsageRecord.EndMethod.LEADER and not end_reason:
            raise InvalidInput("负责人代结束必须填写原因。")
        if usage.ended_at is not None:
            raise StateConflict("实际使用已结束。")

        reservation = usage.reservation
        marker = ActiveUsage.objects.filter(usage=usage, equipment_id=reservation.equipment_id).first()
        if (
            reservation.status != Reservation.Status.IN_USE
            or reservation.effective_end_at != reservation.end_at
            or marker is None
            or not reservation.start_at <= usage.started_at <= ctx.now
        ):
            raise ServiceUnavailable()
        if ctx.now >= reservation.end_at and not UsageAnomaly.objects.filter(
            usage=usage, anomaly_type=UsageAnomaly.Type.OVERDUE,
        ).exists():
            raise ServiceUnavailable()

        if condition == FAULT_CONDITION and get_open_fault(reservation.equipment_id) is None:
            raise ServiceUnavailable()

        usage.ended_at = ctx.now
        usage.ended_by_id = ctx.actor_id
        usage.end_condition = condition
        usage.end_method = method
        usage.end_reason = end_reason
        usage.remark = remark
        usage.save(update_fields=("ended_at", "ended_by", "end_condition", "end_method", "end_reason", "remark"))
        marker.delete()

        cutoff = _completion_cutoff(reservation, usage.ended_at)
        reservation.status = Reservation.Status.COMPLETED
        reservation.effective_end_at = cutoff
        reservation.updated_at = ctx.now
        reservation.save(update_fields=("status", "effective_end_at", "updated_at"))
        release_reservation_slots(reservation.pk, from_at=cutoff, ctx=ctx)
        return usage
