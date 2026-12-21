from dataclasses import dataclass

from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet

from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from fault.models import FaultReport
from org.models import Lab

from .models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from .policy_fields import FIELD_FOR_KIND, FIELD_LABELS, policy_value_label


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


def equipment_is_healthy_without_open_fault() -> Q:
    """Condition on Equipment rows; callers supply their own authorized scope."""
    # Check both ends independently: a missing marker or one pointing to
    # another device's closed report must not make either device look open.
    blocking_reports = FaultReport.objects.filter(
        Q(status__in=FaultReport.OPEN_STATUSES) | Q(active_marker__isnull=False),
        equipment_id=OuterRef("pk"),
    )
    return Q(status=Equipment.Status.AVAILABLE, active_fault__isnull=True) & ~Exists(blocking_reports)


def booking_open_equipment_in_lab(*, lab_id: int) -> QuerySet[Equipment]:
    """Equipment open for bookings in a lab the caller has authorized."""
    _validate_id(lab_id)
    return Equipment.objects.filter(
        equipment_is_healthy_without_open_fault(), lab_id=lab_id, lab__status=Lab.Status.ACTIVE,
        category__lab_id=lab_id, booking_open=True,
    ).order_by("name", "pk")


def booking_open_for_display(*, lab_id: int, equipment_id: int) -> bool | None:
    """Display state for a device whose scope has already been checked by the caller."""
    _validate_id(equipment_id)
    try:
        with transaction.atomic():
            return booking_open_equipment_in_lab(lab_id=lab_id).filter(pk=equipment_id).exists()
    except DatabaseError:
        return None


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


def list_categories_in_lab(*, lab_id):
    _validate_id(lab_id)
    return EquipmentCategory.objects.filter(lab_id=lab_id).order_by("name", "pk").values(
        "id", "name", "description", "requires_qualification", "approval_mode", "training_requirement",
    )


def get_category_in_lab(*, lab_id, category_id):
    _validate_id(lab_id)
    _validate_id(category_id)
    row = list_categories_in_lab(lab_id=lab_id).filter(pk=category_id).first()
    if row is None:
        raise ResourceNotFound()
    return row


def list_equipment_in_lab(*, lab_id, category_id=None):
    _validate_id(lab_id)
    rows = Equipment.objects.filter(lab_id=lab_id, category__lab_id=lab_id)
    if category_id is not None:
        _validate_id(category_id)
        rows = rows.filter(category_id=category_id)
    return rows.order_by("name", "pk").values(
        "id", "name", "asset_code", "model", "location", "description", "status", "booking_open",
        "category_id", "category__name",
    )


def get_equipment_details(*, lab_id, equipment_id):
    _validate_id(equipment_id)
    row = list_equipment_in_lab(lab_id=lab_id).filter(pk=equipment_id).first()
    if row is None:
        raise ResourceNotFound()
    return row


def list_policy_requests_in_lab(*, lab_id):
    _validate_id(lab_id)
    return EquipmentPolicyRequest.objects.filter(lab_id=lab_id).order_by("-created_at", "-pk").values(
        "id", "request_type", "status", "created_at", "requested_by__username",
    )


def get_policy_request_in_lab(*, lab_id, request_id):
    _validate_id(request_id)
    _validate_id(lab_id)
    row = EquipmentPolicyRequest.objects.filter(pk=request_id, lab_id=lab_id).values(
        "id", "request_type", "status", "created_at", "requested_by_id", "requested_by__username",
        "reason", "target_type", "target_id", "proposed_changes", "comparison_snapshot", "expected_category_version",
        "expected_policy_version", "expected_training_version", "expected_target_category_version",
        "reviewed_at", "review_reason", "reviewed_by__username",
    ).first()
    if row is None:
        raise ResourceNotFound()
    if row["request_type"] == EquipmentPolicyRequest.Kind.ADD_EQUIPMENT:
        changes = row["proposed_changes"]
        category_id = changes.get("category_id") if isinstance(changes, dict) else None
        if type(category_id) is int and 0 < category_id < 2**63:
            row["proposed_category"] = EquipmentCategory.objects.filter(lab_id=lab_id, pk=category_id).values(
                "id", "name", "requires_qualification", "policy_version",
            ).first()
    field = FIELD_FOR_KIND.get(row["request_type"])
    if field is not None:
        snapshot = row["comparison_snapshot"] or {}
        changes = row["proposed_changes"]
        before = "旧申请未保存原设置"
        if "previous_value" in snapshot:
            before = policy_value_label(field, snapshot["previous_value"])
        after = policy_value_label(field, changes[field]) if field in changes else "暂无法确认"
        if field == "category_id":
            before = snapshot.get("previous_category_name", before)
            after = snapshot.get("proposed_category_name", after)
        row["comparison"] = {"setting": FIELD_LABELS[field], "before": before, "after": after}
    return row
