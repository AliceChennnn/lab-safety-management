"""C09 coordinates authenticated start, fault reporting and confirmed stop."""

from dataclasses import dataclass, replace

from audit import services as audit
from audit.models import Result
from common.context import OperationContext, RequestContext, system_context
from common.enums import Scope
from common.exceptions import ExpectedBusinessError, InvalidInput, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from fault.models import FaultReport
from fault.selectors import get_open_fault
from fault.services import FaultReportResult
from org.selectors import get_effective_leader_user_ids
from qualification.models import Qualification
from reservation.models import Reservation
from reservation.selectors import _reservations_in_lab
from usage import services
from usage.models import UsageRecord
from usage.selectors import get_active_usage

from .c_context import (
    AuditAttempt, LockPlan, expire_in_scope, lab_operation, require_audit_actions, require_planned_users, valid_id,
)
from .fault import plan_fault_report, report_fault_in_transaction
from .qualification_expiry import expire_qualifications_with_events
from .usage_overdue import record_usage_overdue_with_events


def _start_plan(lab_id: int, reservation_id: int, actor_id: int) -> LockPlan:
    equipment_id = _reservations_in_lab(lab_id).filter(
        pk=reservation_id, membership__user_id=actor_id,
    ).values_list("equipment_id", flat=True).first()
    if equipment_id is None:
        return LockPlan()
    plan = plan_fault_report(lab_id=lab_id, equipment_id=equipment_id)
    return replace(plan, reservation_ids=(*plan.reservation_ids, reservation_id))


def _finish_plan(lab_id: int, usage_id: int) -> LockPlan:
    target = UsageRecord.objects.filter(
        pk=usage_id, reservation_id__in=_reservations_in_lab(lab_id).values("pk"),
    ).values_list("reservation_id", "reservation__equipment_id", "reservation__membership__user_id",
                  "reservation__membership_id", "reservation__equipment__category_id").first()
    if target is None:
        return LockPlan()
    reservation_id, equipment_id, owner_id, membership_id, category_id = target
    plan = plan_fault_report(lab_id=lab_id, equipment_id=equipment_id)
    # Include temporary grants even if they expire while waiting for a row lock.
    grants = tuple(_temporary_grants(lab_id, membership_id, category_id).values_list("pk", flat=True))
    if not grants:
        return replace(plan, user_ids=(*plan.user_ids, owner_id),
                       reservation_ids=(*plan.reservation_ids, reservation_id),
                       usage_ids=(*plan.usage_ids, usage_id))
    related = _reservations_in_lab(lab_id).filter(
        membership_id=membership_id, equipment__category_id=category_id,
        status__in=(Reservation.Status.PENDING, Reservation.Status.APPROVED, Reservation.Status.IN_USE),
    )
    bookings = tuple(related.values_list("pk", "equipment_id"))
    usages = tuple(UsageRecord.objects.filter(reservation__in=related, ended_at__isnull=True)
                   .values_list("pk", flat=True))
    return replace(
        plan,
        user_ids=(*plan.user_ids, owner_id),
        equipment_ids=(*plan.equipment_ids, *(device for _, device in bookings)),
        reservation_ids=(*plan.reservation_ids, reservation_id, *(pk for pk, _ in bookings)),
        usage_ids=(*plan.usage_ids, usage_id, *usages),
        qualification_ids=grants,
    )


def _temporary_grants(lab_id, membership_id, category_id):
    return Qualification.objects.filter(
        membership_id=membership_id, membership__lab_id=lab_id,
        category_id=category_id, category__lab_id=lab_id,
        status=Qualification.Status.ACTIVE, expires_at__isnull=False,
    )


def _synchronize_finish_qualification(*, usage, ctx):
    if usage.ended_at is not None:
        return
    booking = usage.reservation
    ids = list(_temporary_grants(ctx.lab_id, booking.membership_id, booking.equipment.category_id)
               .filter(expires_at__lte=ctx.now).values_list("pk", flat=True))
    if not ids:
        return
    require_planned_users(booking.membership.user_id, *get_effective_leader_user_ids(ctx.lab_id))
    system = system_context(now=ctx.now, scope=Scope.LAB, lab_id=ctx.lab_id, event_key=ctx.event_key)
    try:
        # The grant and all dependent bookings are still present before completion.
        expire_qualifications_with_events(ctx=system, qualification_ids=ids)
    except ExpectedBusinessError as error:
        raise ServiceUnavailable() from error


def _validate_fault_description(description: str | None) -> None:
    if not isinstance(description, str) or not 0 < len(description.strip()) <= 2000:
        raise InvalidInput("故障描述须包含 1～2000 个字符。")


def _record_usage_event(*, ctx, action_name, usage_id, after_data):
    if audit.record_event(
        ctx=ctx, action=audit.Action(action_name), target_type="USAGE_RECORD", target_id=usage_id,
        result=Result.SUCCESS, before_data=None, after_data=after_data,
    ) is None:
        raise ServiceUnavailable()


def synchronize_overdue_usage(*, usage: UsageRecord | None, ctx: OperationContext) -> None:
    if usage is None or usage.ended_at is not None or ctx.now < usage.reservation.end_at:
        return
    owner_id = usage.reservation.membership.user_id
    leaders = tuple(get_effective_leader_user_ids(ctx.lab_id))
    require_planned_users(owner_id, *leaders)
    system = system_context(now=ctx.now, scope=Scope.LAB, lab_id=ctx.lab_id, event_key=ctx.event_key)
    record_usage_overdue_with_events(
        ctx=system, usage_id=usage.pk, owner_id=owner_id,
        cutoff=usage.reservation.end_at, leader_ids=leaders,
    )


def start_usage(
    *, request_ctx: RequestContext, lab_id: int, reservation_id: int, fault_description: str | None = None,
) -> UsageRecord | FaultReportResult:
    valid_id(reservation_id)
    if fault_description is not None:
        _validate_fault_description(fault_description)
    with lab_operation(
        request_ctx=request_ctx, lab_id=lab_id,
        plan=lambda actor_id: _start_plan(lab_id, reservation_id, actor_id),
        attempt=AuditAttempt(audit.Action.FAULT_REPORTED if fault_description is not None
                             else audit.Action.USAGE_STARTED),
    ) as ctx:
        reservation = services.get_own_usage_reservation(reservation_id=reservation_id, ctx=ctx)
        expired_ids = expire_in_scope(ctx=ctx, reservation_ids=(reservation.pk,))
        if fault_description is not None:
            return report_fault_in_transaction(
                equipment_id=reservation.equipment_id, description=fault_description,
                occurrence_stage=FaultReport.OccurrenceStage.BEFORE, ctx=ctx,
            )

        if expired_ids:
            reservation.refresh_from_db(fields=("status", "effective_end_at"))
        synchronize_overdue_usage(usage=get_active_usage(reservation.equipment_id), ctx=ctx)
        with business_savepoint():
            services.require_usage_start_window(reservation=reservation, now=ctx.now)
            require_audit_actions("USAGE_STARTED")
            usage = services.start_usage_state(reservation_id=reservation.pk, ctx=ctx)
            event = replace(ctx, event_key=f"usage_record:{usage.pk}:1:started")
            _record_usage_event(
                ctx=event, action_name="USAGE_STARTED", usage_id=usage.pk,
                after_data={"start_condition": usage.start_condition},
            )
            return usage


def finish_usage(
    *, request_ctx: RequestContext, lab_id: int, usage_id: int, condition: str, confirmed_stopped: bool,
    remark: str = "", reason: str = "", fault_description: str | None = None,
) -> UsageRecord:
    return finish_usage_with_result(
        request_ctx=request_ctx, lab_id=lab_id, usage_id=usage_id, condition=condition,
        confirmed_stopped=confirmed_stopped, remark=remark, reason=reason, fault_description=fault_description,
    ).usage


@dataclass(frozen=True, slots=True)
class UsageFinishResult:
    usage: UsageRecord
    fault: FaultReportResult | None


def finish_usage_with_result(
    *, request_ctx: RequestContext, lab_id: int, usage_id: int, condition: str, confirmed_stopped: bool,
    remark: str = "", reason: str = "", fault_description: str | None = None,
) -> UsageFinishResult:
    valid_id(usage_id)
    services.validate_finish_usage_input(
        condition=condition, confirmed_stopped=confirmed_stopped, remark=remark, reason=reason,
    )
    if fault_description is not None:
        if condition != services.FAULT_CONDITION:
            raise InvalidInput()
        _validate_fault_description(fault_description)

    attempt = AuditAttempt(audit.Action.USAGE_ENDED)
    with lab_operation(
        request_ctx=request_ctx, lab_id=lab_id, plan=lambda _actor_id: _finish_plan(lab_id, usage_id),
        attempt=attempt,
    ) as ctx:
        usage, method = services.get_finish_usage_target(usage_id=usage_id, ctx=ctx)
        delegated = method == UsageRecord.EndMethod.LEADER
        if delegated:
            attempt.action = audit.Action.USAGE_ENDED_BY_LEADER
        attempt.target_type, attempt.target_id = "USAGE_RECORD", usage.pk
        _synchronize_finish_qualification(usage=usage, ctx=ctx)
        synchronize_overdue_usage(usage=usage, ctx=ctx)

        with business_savepoint():
            if not confirmed_stopped:
                raise StateConflict("请先确认设备已实际安全停止。")
            if delegated and not reason.strip():
                raise InvalidInput("负责人代结束必须填写原因。")
            if usage.ended_at is not None:
                raise StateConflict("实际使用已结束。")
            action_name = attempt.action.value
            require_audit_actions(action_name)
            fault = None
            if condition == services.FAULT_CONDITION:
                equipment_id = usage.reservation.equipment_id
                if fault_description is not None:
                    fault = report_fault_in_transaction(
                        equipment_id=equipment_id, description=fault_description,
                        occurrence_stage=FaultReport.OccurrenceStage.AFTER, usage_id=usage.pk,
                        delegated_usage_id=usage.pk if delegated else None, ctx=ctx,
                    )
                else:
                    existing = get_open_fault(equipment_id)
                    if existing is None:
                        raise InvalidInput("发现新故障时，请填写故障描述。")
                    fault = FaultReportResult(report=existing, created=False)
            finished = services.finish_usage_state(
                usage_id=usage.pk, condition=condition, confirmed_stopped=confirmed_stopped,
                remark=remark, reason=reason, ctx=ctx,
            )
            event = replace(ctx, event_key=f"usage_record:{finished.pk}:2:ended")
            _record_usage_event(
                ctx=event, action_name=action_name, usage_id=finished.pk,
                after_data={"end_condition": finished.end_condition, "end_method": finished.end_method},
            )
            return UsageFinishResult(usage=finished, fault=fault)
