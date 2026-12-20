"""Read-only alternatives. A chosen device always goes through normal reservation submission."""

from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef

from common.exceptions import InvalidInput, StateConflict
from equipment.models import Equipment, EquipmentCategory
from equipment.selectors import get_equipment_in_lab, list_equipment_in_lab
from leave.selectors import has_approved_leave_conflict
from org.permissions import SoleLeaderAction, is_sole_leader_exception_applicable, require_lab_member
from org.selectors import get_effective_leader_user_ids
from qualification.selectors import require_qualification_for_interval
from usage.models import UsageRecord
from usage.services import OccupiedForStart, require_normal_usage_start

from .models import Reservation
from .selectors import _conflicting_slots, current_reservation_detail, has_reservation_conflict
from .validation import _normalize_time, validate_reservation_interval


@dataclass(frozen=True, slots=True)
class EquipmentRecommendation:
    equipment_id: int
    name: str
    location: str
    approval_mode: str
    start_at: datetime
    end_at: datetime


def _alternatives(member, source, *, start_at, end_at, now, for_blocked_start=False):
    # Qualification and approval policy apply to the whole category, leave to the member.
    category = source.category
    try:
        require_qualification_for_interval(
            membership_id=member.pk, equipment_id=source.pk, start_at=start_at, end_at=end_at, now=now,
        )
    except StateConflict:
        return []
    if has_approved_leave_conflict(membership_id=member.pk, start_at=start_at, end_at=end_at, now=now):
        return []
    approval_mode = category.approval_mode
    if approval_mode == EquipmentCategory.ApprovalMode.MANUAL:
        other_reviewers = set(get_effective_leader_user_ids(member.lab_id)) - {member.user_id}
        if not other_reviewers and not is_sole_leader_exception_applicable(
            lab_id=member.lab_id, actor_user_id=member.user_id, beneficiary_membership_id=member.pk,
            action=SoleLeaderAction.SUBMIT_MANUAL_RESERVATION,
        ):
            return []

    conflicts = _conflicting_slots(start_at=start_at, end_at=end_at, now=now).filter(equipment_id=OuterRef("pk"))
    # A concurrent category reassignment must not qualify the member against one
    # policy and then display devices belonging to another.
    candidates = list_equipment_in_lab(lab_id=member.lab_id, category_id=source.category_id).filter(
        ~Exists(conflicts), status=Equipment.Status.AVAILABLE, booking_open=True, active_fault__isnull=True,
        category__policy_version=category.policy_version, category__equipment__pk=source.pk,
        category__equipment__policy_version=source.policy_version, category__equipment__lab_id=member.lab_id,
    ).exclude(pk=source.pk)
    if for_blocked_start:
        in_use = Reservation.objects.filter(equipment_id=OuterRef("pk"), status=Reservation.Status.IN_USE)
        unfinished = UsageRecord.objects.filter(reservation__equipment_id=OuterRef("pk"), ended_at__isnull=True)
        candidates = candidates.filter(~Exists(in_use), ~Exists(unfinished), activeusage__isnull=True)
    return [
        EquipmentRecommendation(pk, name, location, approval_mode, start_at, end_at)
        for pk, name, location in candidates.values_list("pk", "name", "location")[:5]
    ]


def recommend_for_reservation_conflict(
    *, user_id: int, lab_id: int, equipment_id: int, start_at: datetime, end_at: datetime, now: datetime,
) -> list[EquipmentRecommendation]:
    """Use the selected interval and the authenticated actor's current lab membership."""
    member = require_lab_member(user_id, lab_id)
    source = get_equipment_in_lab(lab_id, equipment_id)
    validate_reservation_interval(start_at=start_at, end_at=end_at, now=now)
    if not has_reservation_conflict(equipment_id=source.pk, start_at=start_at, end_at=end_at, now=now):
        return []
    return _alternatives(member, source, start_at=start_at, end_at=end_at, now=now)


def recommend_for_blocked_start(
    *, user_id: int, lab_id: int, reservation_id: int, now: datetime,
    start_at: datetime | None = None, end_at: datetime | None = None,
) -> list[EquipmentRecommendation]:
    """Offer a legal new booking within the owner's original interval, on explicit selection.

    With no selection, only try the unchanged interval. Never round times or extend the
    end of the original booking. An existing physical occupation must block normal start.
    """
    member = require_lab_member(user_id, lab_id)
    now = _normalize_time(now)
    reservation = current_reservation_detail(member, reservation_id, now=now)
    try:
        require_normal_usage_start(reservation=reservation, now=now)
    except OccupiedForStart:
        pass
    except StateConflict:
        return []
    else:
        return []

    if (start_at is None) != (end_at is None):
        raise InvalidInput()
    if start_at is None:
        start_at, end_at = reservation.start_at, reservation.end_at
    else:
        start_at, end_at = _normalize_time(start_at), _normalize_time(end_at)
    if start_at < reservation.start_at or end_at > reservation.end_at:
        return []
    try:
        validate_reservation_interval(start_at=start_at, end_at=end_at, now=now)
    except InvalidInput:
        return []
    return _alternatives(member, reservation.equipment, start_at=start_at, end_at=end_at,
                         now=now, for_blocked_start=True)
