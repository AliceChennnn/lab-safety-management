from dataclasses import dataclass

from django.db.models import F

from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from org.models import Lab

from .models import Equipment, EquipmentCategory


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    """Current settings, with policy_version ordered as (equipment, category)."""

    lab_id: int
    category_id: int
    requires_qualification: bool
    approval_mode: EquipmentCategory.ApprovalMode
    policy_version: tuple[int, int]
    training_version: int


def _validate_id(value: int) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()


def _get_equipment(equipment_id: int, *, lab_id: int | None = None) -> Equipment:
    _validate_id(equipment_id)
    filters = {"pk": equipment_id}
    if lab_id is not None:
        filters["lab_id"] = lab_id
    try:
        return Equipment.objects.select_related("lab", "category").get(
            category__lab_id=F("lab_id"), **filters,
        )
    except Equipment.DoesNotExist:
        raise ResourceNotFound() from None


def get_equipment_in_lab(lab_id: int, equipment_id: int) -> Equipment:
    """Read an equipment record within a lab the caller has authorized."""
    _validate_id(lab_id)
    return _get_equipment(equipment_id, lab_id=lab_id)


def require_booking_open(equipment_id: int) -> Equipment:
    """Check current booking availability for an already scoped equipment ID."""
    equipment = _get_equipment(equipment_id)
    if equipment.lab.status != Lab.Status.ACTIVE:
        raise ResourceNotFound()
    if equipment.status != Equipment.Status.AVAILABLE or not equipment.booking_open:
        raise StateConflict("当前设备未开放预约。")
    return equipment


def get_equipment_policy(equipment_id: int) -> PolicySnapshot:
    """Read both current policy versions; workflows still recheck authorization under lock."""
    equipment = _get_equipment(equipment_id)
    category = equipment.category
    return PolicySnapshot(
        lab_id=equipment.lab_id,
        category_id=category.pk,
        requires_qualification=category.requires_qualification,
        approval_mode=EquipmentCategory.ApprovalMode(category.approval_mode),
        policy_version=(equipment.policy_version, category.policy_version),
        training_version=category.training_version,
    )
