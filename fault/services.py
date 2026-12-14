from dataclasses import dataclass

from common.context import OperationContext
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from org.permissions import require_lab_member
from usage.models import UsageRecord

from .models import ActiveFault, FaultReport
from .selectors import get_open_fault


@dataclass(frozen=True, slots=True)
class FaultReportResult:
    report: FaultReport
    created: bool


def report_fault(
    *,
    equipment_id: int,
    description: str,
    occurrence_stage: str,
    usage_id: int | None = None,
    ctx: OperationContext,
) -> FaultReportResult:
    """Record or find an open fault inside the caller's authorized business transaction.

    The caller verifies the Session and handles first-report side effects before
    committing. The result is internal. A usage link requires the same device
    and the reporter's current membership.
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
        if usage_id is not None:
            if type(usage_id) is not int or not 0 < usage_id < 2**63:
                raise InvalidInput()
            if not UsageRecord.objects.filter(
                pk=usage_id,
                reservation__equipment_id=equipment.pk,
                reservation__membership_id=reporter.pk,
            ).exists():
                raise ResourceNotFound()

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
