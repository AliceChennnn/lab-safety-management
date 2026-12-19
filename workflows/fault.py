"""Coordinate the first report and its required writes in one business savepoint."""

from dataclasses import replace

from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import OperationContext, RequestContext
from common.exceptions import ServiceUnavailable
from common.transactions import business_savepoint
from equipment.services import mark_equipment_suspected_fault
from fault import services as faults
from fault.models import FaultReport
from fault.services import FaultReportResult
from notice import services as notice
from org.selectors import get_effective_leader_user_ids
from usage.models import ActiveUsage, UsageAnomaly
from usage.selectors import get_active_usage
from usage.services import record_usage_anomaly_state

from .c_context import AuditAttempt, LockPlan, lab_operation, require_planned_users, valid_id


def plan_fault_report(*, lab_id: int, equipment_id: int) -> LockPlan:
    """Plan row locks before AUTH revalidation, while holding the global business lock."""
    valid_id(lab_id)
    valid_id(equipment_id)
    leaders = tuple(get_effective_leader_user_ids(lab_id))
    occupation = ActiveUsage.objects.filter(
        equipment_id=equipment_id,
        equipment__lab_id=lab_id,
        usage__reservation__equipment_id=equipment_id,
        usage__reservation__membership__lab_id=lab_id,
    ).values_list(
        "usage_id", "usage__reservation_id", "usage__reservation__membership__user_id",
    ).first()
    if occupation is None:
        return LockPlan(user_ids=leaders, equipment_ids=(equipment_id,))
    usage_id, reservation_id, user_id = occupation
    return LockPlan(
        user_ids=(*leaders, user_id), equipment_ids=(equipment_id,),
        reservation_ids=(reservation_id,), usage_ids=(usage_id,),
    )


def _record(*, ctx, action, target_type, target_id, after_data):
    if audit.record_event(
        ctx=ctx, action=action, target_type=target_type, target_id=target_id,
        result=Result.SUCCESS, after_data=after_data,
    ) is None:
        raise ServiceUnavailable()


def notify_fault_recipients(*, ctx, recipient_ids, event_type, target_type, target_id):
    deliveries = notice.create_notifications(
        recipient_ids=recipient_ids, event_type=event_type, event_key=ctx.event_key,
        data={}, ctx=ctx, target_type=target_type, target_id=target_id,
    )
    if tuple(item.recipient_id for item in deliveries) != recipient_ids:
        raise notice.NotificationContractError("Incomplete fault notifications.")


def _mark_fault_anomaly(*, usage, owner_id, leader_ids, ctx):
    anomaly, created = record_usage_anomaly_state(
        usage_id=usage.pk, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
        occurred_at=ctx.now, ctx=ctx,
    )
    if created:
        event_ctx = replace(ctx, event_key=f"usage_anomaly:{anomaly.pk}:1:equipment_fault")
        _record(
            ctx=event_ctx, action=Action.USAGE_ANOMALY_MARKED, target_type="USAGE_RECORD",
            target_id=anomaly.usage_id, after_data={"anomaly_type": anomaly.anomaly_type},
        )
        notify_fault_recipients(
            ctx=event_ctx, recipient_ids=(owner_id,), event_type="USAGE_ANOMALY_USER",
            target_type="USAGE_RECORD", target_id=anomaly.usage_id,
        )
        notify_fault_recipients(
            ctx=event_ctx, recipient_ids=tuple(user_id for user_id in leader_ids if user_id != owner_id),
            event_type="USAGE_ANOMALY_LEADER", target_type="USAGE_RECORD", target_id=anomaly.usage_id,
        )


def report_fault_in_transaction(
    *, equipment_id: int, description: str, occurrence_stage: str, ctx: OperationContext,
    usage_id: int | None = None, delegated_usage_id: int | None = None,
) -> FaultReportResult:
    """Reuse first-report coordination from a prepared start or finish operation."""
    with business_savepoint():
        result = faults.report_fault(
            equipment_id=equipment_id, description=description, occurrence_stage=occurrence_stage,
            ctx=ctx, usage_id=usage_id, delegated_usage_id=delegated_usage_id,
        )
        if not result.created:
            return result

        report = result.report
        leader_ids = tuple(get_effective_leader_user_ids(ctx.lab_id))
        usage = get_active_usage(report.equipment_id)
        owner_id = None
        if usage is not None:
            membership = usage.reservation.membership
            if membership.lab_id != ctx.lab_id:
                raise ServiceUnavailable()
            owner_id = membership.user_id
            require_planned_users(owner_id)
        require_planned_users(*leader_ids)

        mark_equipment_suspected_fault(equipment_id=report.equipment_id, ctx=ctx)
        if usage is not None:
            _mark_fault_anomaly(usage=usage, owner_id=owner_id, leader_ids=leader_ids, ctx=ctx)
        event_ctx = replace(ctx, event_key=f"fault_report:{report.pk}:1:reported")
        _record(
            ctx=event_ctx, action=Action.FAULT_REPORTED, target_type="FAULT_REPORT",
            target_id=report.pk, after_data={
                "status": report.status, "occurrence_stage": report.occurrence_stage,
            },
        )
        notify_fault_recipients(
            ctx=event_ctx, recipient_ids=leader_ids, event_type="FAULT_SUSPECTED",
            target_type="FAULT_REPORT", target_id=report.pk,
        )
        return result


def report_fault(
    *, request_ctx: RequestContext, lab_id: int, equipment_id: int, description: str,
    occurrence_stage: str,
) -> FaultReportResult:
    """Report a locally scoped device without accepting a caller-chosen usage link."""
    valid_id(equipment_id)
    with lab_operation(
        request_ctx=request_ctx, lab_id=lab_id,
        plan=lambda _actor_id: plan_fault_report(lab_id=lab_id, equipment_id=equipment_id),
        attempt=AuditAttempt(Action.FAULT_REPORTED),
    ) as ctx:
        return report_fault_in_transaction(
            equipment_id=equipment_id, description=description, occurrence_stage=occurrence_stage, ctx=ctx,
        )
