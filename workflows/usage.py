"""C09 coordinates authenticated start, fault reporting and confirmed stop."""

from dataclasses import replace

from audit import services as audit
from audit.models import Result
from common.context import OperationContext, RequestContext, system_context
from common.enums import Scope
from common.exceptions import ExpectedBusinessError, InvalidInput, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from fault.models import FaultReport
from fault.selectors import get_open_fault
from fault.services import FaultReportResult
from notice import services as notice
from org.selectors import get_effective_leader_user_ids
from reservation.selectors import _reservations_in_lab
from usage import services
from usage.models import UsageAnomaly, UsageRecord
from usage.selectors import get_active_usage

from .c_context import (
    AuditAttempt, LockPlan, expire_in_scope, lab_operation, require_audit_actions, require_planned_users, valid_id,
)
from .fault import plan_fault_report, report_fault_in_transaction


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
    ).values_list("reservation_id", "reservation__equipment_id", "reservation__membership__user_id").first()
    if target is None:
        return LockPlan()
    reservation_id, equipment_id, owner_id = target
    plan = plan_fault_report(lab_id=lab_id, equipment_id=equipment_id)
    return replace(
        plan,
        user_ids=(*plan.user_ids, owner_id),
        reservation_ids=(*plan.reservation_ids, reservation_id),
        usage_ids=(*plan.usage_ids, usage_id),
    )


def _validate_fault_description(description: str | None) -> None:
    if not isinstance(description, str) or not 0 < len(description.strip()) <= 2000:
        raise InvalidInput("故障描述须包含 1～2000 个字符。")


def _record_usage_event(*, ctx, action_name, usage_id, after_data):
    if audit.record_event(
        ctx=ctx, action=audit.Action(action_name), target_type="USAGE_RECORD", target_id=usage_id,
        result=Result.SUCCESS, before_data=None, after_data=after_data,
    ) is None:
        raise ServiceUnavailable()


def _record_overdue(*, usage: UsageRecord | None, ctx: OperationContext) -> None:
    if usage is None or usage.ended_at is not None or ctx.now < usage.reservation.end_at:
        return
    owner_id = usage.reservation.membership.user_id
    leaders = tuple(get_effective_leader_user_ids(ctx.lab_id))
    require_planned_users(owner_id, *leaders)
    system = system_context(now=ctx.now, scope=Scope.LAB, lab_id=ctx.lab_id, event_key=ctx.event_key)
    try:
        anomaly, created = services.record_usage_anomaly_state(
            usage_id=usage.pk, anomaly_type=UsageAnomaly.Type.OVERDUE,
            occurred_at=usage.reservation.end_at, ctx=system,
        )
    except ExpectedBusinessError as error:
        raise ServiceUnavailable() from error
    if not created:
        return

    require_audit_actions("USAGE_OVERDUE")
    event = replace(system, event_key=f"usage_anomaly:{anomaly.pk}:1:overdue")
    _record_usage_event(
        ctx=event, action_name="USAGE_OVERDUE", usage_id=anomaly.usage_id,
        after_data={"anomaly_type": anomaly.anomaly_type},
    )
    for event_type, recipients in (
        ("USAGE_ANOMALY_USER", (owner_id,)),
        ("USAGE_ANOMALY_LEADER", tuple(user_id for user_id in leaders if user_id != owner_id)),
    ):
        deliveries = notice.create_notifications(
            ctx=event, recipient_ids=recipients, event_type=event_type, event_key=event.event_key,
            target_type="USAGE_RECORD", target_id=anomaly.usage_id, data={},
        )
        if tuple(row.recipient_id for row in deliveries) != recipients:
            raise notice.NotificationContractError("Incomplete overdue notifications.")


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
        _record_overdue(usage=get_active_usage(reservation.equipment_id), ctx=ctx)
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
        _record_overdue(usage=usage, ctx=ctx)

        with business_savepoint():
            if not confirmed_stopped:
                raise StateConflict("请先确认设备已实际安全停止。")
            if delegated and not reason.strip():
                raise InvalidInput("负责人代结束必须填写原因。")
            if usage.ended_at is not None:
                raise StateConflict("实际使用已结束。")
            action_name = attempt.action.value
            require_audit_actions(action_name)
            if condition == services.FAULT_CONDITION:
                equipment_id = usage.reservation.equipment_id
                if fault_description is not None:
                    report_fault_in_transaction(
                        equipment_id=equipment_id, description=fault_description,
                        occurrence_stage=FaultReport.OccurrenceStage.AFTER, usage_id=usage.pk,
                        delegated_usage_id=usage.pk if delegated else None, ctx=ctx,
                    )
                elif get_open_fault(equipment_id) is None:
                    raise InvalidInput("发现新故障时，请填写故障描述。")
            finished = services.finish_usage_state(
                usage_id=usage.pk, condition=condition, confirmed_stopped=confirmed_stopped,
                remark=remark, reason=reason, ctx=ctx,
            )
            event = replace(ctx, event_key=f"usage_record:{finished.pk}:2:ended")
            _record_usage_event(
                ctx=event, action_name=action_name, usage_id=finished.pk,
                after_data={"end_condition": finished.end_condition, "end_method": finished.end_method},
            )
            return finished
