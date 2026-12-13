from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, StateConflict
from common.transactions import business_savepoint
from org.permissions import require_lab_member

from .models import Equipment
from .selectors import get_equipment_in_lab


def mark_equipment_suspected_fault(*, equipment_id: int, ctx: OperationContext) -> Equipment:
    """Close booking after the caller creates the first open fault in the same transaction."""
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
        raise AccessDenied()

    with business_savepoint():
        membership = require_lab_member(ctx.actor_id, ctx.lab_id)
        if ctx.actor_role.value != membership.role:
            raise AccessDenied()
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能报告新故障。")
        equipment.status = Equipment.Status.SUSPECTED_FAULT
        equipment.booking_open = False
        equipment.save(update_fields=["status", "booking_open"])
        return equipment
