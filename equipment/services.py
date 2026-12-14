from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.permissions import require_lab_leader, require_lab_member

from .models import Equipment, EquipmentCategory
from .selectors import get_equipment_in_lab


def _ordinary_edit_context(ctx):
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
        raise AccessDenied()
    require_lab_leader(ctx.actor_id, ctx.lab_id)


def _ordinary_text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit:
        raise InvalidInput()
    if required:
        value = value.strip()
        if not value:
            raise InvalidInput()
    return value


def edit_equipment_details(*, ctx: OperationContext, equipment_id: int, name: str,
                           location: str, description: str) -> Equipment:
    """Edit ordinary display fields inside the caller's authorized business transaction."""
    with business_savepoint():
        _ordinary_edit_context(ctx)
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能编辑。")
        equipment.name = _ordinary_text(name, 100, required=True)
        equipment.location = _ordinary_text(location, 100)
        equipment.description = _ordinary_text(description, 2000)
        equipment.save(update_fields=("name", "location", "description"))
        return equipment


def edit_category_details(*, ctx: OperationContext, category_id: int, name: str,
                          description: str) -> EquipmentCategory:
    with business_savepoint():
        _ordinary_edit_context(ctx)
        if type(category_id) is not int or not 0 < category_id < 2**63:
            raise InvalidInput()
        try:
            category = EquipmentCategory.objects.get(pk=category_id, lab_id=ctx.lab_id)
        except EquipmentCategory.DoesNotExist:
            raise ResourceNotFound() from None
        category.name = _ordinary_text(name, 100, required=True)
        category.description = _ordinary_text(description, 2000)
        category.save(update_fields=("name", "description"))
        return category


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
