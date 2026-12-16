from dataclasses import dataclass

from common.context import OperationContext
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from org.permissions import require_lab_leader, require_lab_member
from usage.models import UsageRecord
from usage.selectors import get_active_usage

from .models import ActiveFault, FaultReport
from .selectors import get_open_fault


@dataclass(frozen=True, slots=True)
class FaultReportResult:
    report: FaultReport
    created: bool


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
