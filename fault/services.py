from dataclasses import dataclass

from accounts.models import User
from audit.models import Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from org.models import Lab
from org.permissions import require_lab_leader, require_lab_member
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageRecord
from usage.selectors import get_active_usage

from .models import ActiveFault, FaultReport
from .selectors import get_open_fault


@dataclass(frozen=True, slots=True)
class FirstReportEffects:
    booking_was_open: bool
    had_active_usage: bool
    anomaly_created: bool
    leader_notice_written: bool
    anomaly_notice_written: bool


@dataclass(frozen=True, slots=True)
class FaultReportResult:
    report: FaultReport
    created: bool
    effects: FirstReportEffects | None = None


def _verify_usage_link(*, usage_id, delegated_usage_id, equipment_id, reporter, occurrence_stage):
    if delegated_usage_id is not None:
        if (
            type(delegated_usage_id) is not int
            or delegated_usage_id != usage_id
            or occurrence_stage != FaultReport.OccurrenceStage.AFTER
        ):
            raise InvalidInput()
        require_lab_leader(reporter.user_id, reporter.lab_id)
        usage = get_active_usage(equipment_id)
        if (
            usage is None
            or usage.pk != usage_id
            or usage.reservation.membership.lab_id != reporter.lab_id
        ):
            raise ResourceNotFound()
    elif usage_id is not None and not UsageRecord.objects.filter(
        pk=usage_id,
        reservation__equipment_id=equipment_id,
        reservation__membership_id=reporter.pk,
    ).exists():
        raise ResourceNotFound()


def report_fault(
    *,
    equipment_id: int,
    description: str,
    occurrence_stage: str,
    usage_id: int | None = None,
    delegated_usage_id: int | None = None,
    ctx: OperationContext,
) -> FaultReportResult:
    """Record or find an open fault inside the caller's authorized business transaction.

    The caller verifies the Session and handles first-report side effects before
    committing. The result is internal. A usage link requires the same device
    and the reporter's current membership, except for the leader handling an
    authorized safe stop. That caller supplies the exact active usage as both
    usage_id and delegated_usage_id before ending it.
    """
    with business_savepoint():
        if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB or ctx.actor_id is None:
            raise InvalidInput()
        reporter = require_lab_member(ctx.actor_id, ctx.lab_id)
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档的设备不能报告故障。")

        if not isinstance(description, str) or not 0 < len(description.strip()) <= 2000:
            raise InvalidInput("故障描述须包含 1～2000 个字符。")
        if not isinstance(occurrence_stage, str) or occurrence_stage not in FaultReport.OccurrenceStage.values:
            raise InvalidInput("故障发生阶段无效。")
        if usage_id is not None and (type(usage_id) is not int or not 0 < usage_id < 2**63):
            raise InvalidInput()
        _verify_usage_link(
            usage_id=usage_id, delegated_usage_id=delegated_usage_id,
            equipment_id=equipment.pk, reporter=reporter, occurrence_stage=occurrence_stage,
        )

        existing = get_open_fault(equipment.pk)
        if existing is not None:
            return FaultReportResult(report=existing, created=False)

        report = FaultReport.objects.create(
            equipment=equipment,
            reporter=reporter,
            usage_id=usage_id,
            description=description.strip(),
            occurrence_stage=occurrence_stage,
            reported_at=ctx.now,
        )
        ActiveFault.objects.create(equipment=equipment, fault=report)
        return FaultReportResult(report=report, created=True)


def close_fault_for_lab_dissolution(*, equipment_id: int, ctx: OperationContext) -> int | None:
    """Close the equipment's open fault in its caller's authorized dissolution transaction.

    ORG revalidates the Session, rejects any unfinished usage in the lab, and
    archives the lab before calling. Record the actual closure in the same
    savepoint as the report update and removal of its open marker.
    """
    if not isinstance(ctx, OperationContext) or type(equipment_id) is not int or not 0 < equipment_id < 2**63:
        raise InvalidInput()
    with business_savepoint():
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.PLATFORM_ADMIN:
            raise AccessDenied()
        account_type = User.objects.filter(pk=ctx.actor_id, is_active=True).values_list("account_type", flat=True).first()
        if account_type != User.AccountType.ADMIN:
            raise AccessDenied()
        lab = Lab.objects.select_for_update(of=("self",)).filter(pk=ctx.lab_id).first()
        if lab is None or lab.status != Lab.Status.ARCHIVED or lab.archived_at != ctx.now:
            raise AccessDenied()
        scoped = Equipment.objects.filter(pk=equipment_id, lab_id=lab.pk, category__lab_id=lab.pk)
        if not scoped.exists():
            raise ResourceNotFound()
        try:
            equipment = scoped.select_for_update(of=("self",)).get()
        except Equipment.DoesNotExist:
            raise ResourceNotFound() from None

        if (ActiveUsage.objects.filter(equipment_id=equipment.pk).exists()
                or UsageRecord.objects.filter(reservation__equipment_id=equipment.pk, ended_at__isnull=True).exists()
                or Reservation.objects.filter(equipment_id=equipment.pk, status=Reservation.Status.IN_USE).exists()):
            raise StateConflict("存在未结束实际使用。")

        faults = list(FaultReport.objects.select_for_update().filter(
            equipment_id=equipment.pk, status__in=FaultReport.OPEN_STATUSES,
        ).order_by("pk")[:2])
        marker = ActiveFault.objects.select_for_update().filter(equipment_id=equipment.pk).first()
        if not faults and marker is None:
            return None
        if len(faults) != 1 or marker is None or marker.fault_id != faults[0].pk:
            raise ServiceUnavailable()
        fault = faults[0]
        if (fault.reporter.lab_id != lab.pk
                or (fault.usage_id is not None and fault.usage.reservation.equipment_id != equipment.pk)
                or fault.closed_at is not None or fault.closed_by_id is not None):
            raise ServiceUnavailable()

        before_status = fault.status
        fault.status = FaultReport.Status.LAB_CLOSED
        fault.closed_by_id = ctx.actor_id
        fault.closed_at = ctx.now
        fault.save(update_fields=("status", "closed_by", "closed_at"))
        marker.delete()
        audit = record_event(
            ctx=ctx, action=Action.FAULT_CLOSED, target_type="FAULT_REPORT", target_id=fault.pk,
            result=Result.SUCCESS, reason_code="LAB_DISSOLVED",
            before_data={"status": before_status}, after_data={"status": FaultReport.Status.LAB_CLOSED},
        )
        if audit is None:
            raise ServiceUnavailable()
        return fault.pk
