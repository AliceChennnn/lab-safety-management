from datetime import datetime

from django.db.models import Case, CharField, DateTimeField, ExpressionWrapper, F, Q, Value, When
from django.utils import timezone

from common.exceptions import InvalidInput, ResourceNotFound
from equipment.selectors import booking_open_equipment_in_lab
from org.selectors import list_my_labs

from .models import Reservation, ReservationSlot
from .validation import (
    SLOT_DURATION, START_GRACE_PERIOD, _normalize_interval, _normalize_range, _normalize_time, _validate_id,
)


_UNSTARTED_STATUSES = (Reservation.Status.PENDING, Reservation.Status.APPROVED)
MAX_RESERVATION_EXPIRY_BATCH = 100


def rebookable_equipment(*, user_id, lab_id, membership_id):
    """Bind current membership and equipment openness in the same database read."""
    member = list_my_labs(user_id=user_id).filter(pk=membership_id, lab_id=lab_id)
    return booking_open_equipment_in_lab(lab_id=lab_id).filter(lab__memberships__in=member.values("pk"))


def _reservations_in_lab(lab_id: int):
    return Reservation.objects.filter(
        membership__lab_id=lab_id, equipment__lab_id=lab_id, equipment__category__lab_id=lab_id,
    )


def visible_reservations(rows, *, now=None):
    if now is None:
        now = timezone.now()
    return rows.annotate(visible_status=Case(
        When(status=Reservation.Status.PENDING, start_at__lte=now, then=Value(Reservation.Status.EXPIRED)),
        When(status=Reservation.Status.APPROVED, start_at__lte=now - START_GRACE_PERIOD,
             then=Value(Reservation.Status.EXPIRED)),
        default=F("status"), output_field=CharField(),
    ))


def current_reservation_detail(membership, reservation_id, *, manage=False, now=None):
    """Read a detail in an already authorized current member or leader scope."""
    if not 0 < reservation_id < 2**63:
        raise ResourceNotFound()
    rows = _reservations_in_lab(membership.lab_id)
    if not manage:
        rows = rows.filter(membership_id=membership.pk)
    item = visible_reservations(rows, now=now).select_related(
        "equipment", "membership__user", "usagerecord",
    ).filter(pk=reservation_id).first()
    if item is None:
        raise ResourceNotFound()
    return item


def _unstarted_reservations(*, lab_id, membership_id, equipment_id, start_at, end_at):
    rows = _reservations_in_lab(_validate_id(lab_id)).filter(status__in=_UNSTARTED_STATUSES)
    if membership_id is not None:
        rows = rows.filter(membership_id=_validate_id(membership_id))
    if equipment_id is not None:
        rows = rows.filter(equipment_id=_validate_id(equipment_id))
    if start_at is not None or end_at is not None:
        start_at, end_at = _normalize_range(start_at, end_at)
        rows = rows.filter(start_at__lt=end_at, end_at__gt=start_at)
    return rows


def list_unstarted_reservation_ids(
    *, lab_id: int, membership_id: int | None = None, equipment_id: int | None = None,
    start_at: datetime | None = None, end_at: datetime | None = None,
) -> list[int]:
    """Find candidates in an already authorized scope, including unsynchronized due rows."""
    rows = _unstarted_reservations(
        lab_id=lab_id, membership_id=membership_id, equipment_id=equipment_id,
        start_at=start_at, end_at=end_at,
    )
    return list(rows.order_by("pk").values_list("pk", flat=True))


def list_unstarted_reservation_details(
    *, lab_id: int, membership_id: int | None = None, equipment_id: int | None = None,
    category_id: int | None = None, after_id: int = 0, limit: int = MAX_RESERVATION_EXPIRY_BATCH,
) -> list[dict]:
    """Read the original booking intervals for eligibility checks in a verified lab scope."""
    if (type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit <= MAX_RESERVATION_EXPIRY_BATCH):
        raise InvalidInput()
    rows = _unstarted_reservations(
        lab_id=lab_id, membership_id=membership_id, equipment_id=equipment_id, start_at=None, end_at=None,
    )
    if category_id is not None:
        rows = rows.filter(equipment__category_id=_validate_id(category_id))
    return list(rows.filter(pk__gt=after_id).order_by("pk").values(
        "id", "membership_id", "equipment_id", "start_at", "end_at", "status",
    )[:limit])


def list_due_reservation_ids(
    *, now: datetime, lab_id: int | None = None, after_id: int = 0, limit: int = MAX_RESERVATION_EXPIRY_BATCH,
) -> list[int]:
    """Find bounded due candidates for a scheduler without changing reservations."""
    now = _normalize_time(now)
    if (type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit <= MAX_RESERVATION_EXPIRY_BATCH):
        raise InvalidInput()
    if lab_id is None:
        rows = Reservation.objects.filter(
            equipment__lab_id=F("membership__lab_id"),
            equipment__category__lab_id=F("membership__lab_id"),
        )
    else:
        rows = _reservations_in_lab(_validate_id(lab_id))
    due = (
        Q(status=Reservation.Status.PENDING, start_at__lte=now)
        | Q(status=Reservation.Status.APPROVED, start_deadline__lte=now)
    )
    return list(rows.alias(
        start_deadline=ExpressionWrapper(F("start_at") + START_GRACE_PERIOD, output_field=DateTimeField()),
    ).filter(due, pk__gt=after_id).order_by("pk").values_list("pk", flat=True)[:limit])


def _conflicting_slots(*, start_at, end_at, now):
    """Shared slot predicate; callers restrict equipment to their authorized scope."""
    start_at, end_at, now = _normalize_interval(start_at, end_at, now)
    remaining_start = max(start_at, now)
    if remaining_start >= end_at:
        return ReservationSlot.objects.none()

    # A completed use may retain the partially elapsed slot that it consumed.
    occupied = Q(reservation__status__in=(Reservation.Status.IN_USE, Reservation.Status.COMPLETED))
    still_startable = Q(reservation__status=Reservation.Status.APPROVED, start_deadline__gt=now)
    return (
        ReservationSlot.objects.alias(
            slot_end=ExpressionWrapper(F("slot_start") + SLOT_DURATION, output_field=DateTimeField()),
            start_deadline=ExpressionWrapper(
                F("reservation__start_at") + START_GRACE_PERIOD, output_field=DateTimeField(),
            ),
        )
        .filter(
            occupied | still_startable,
            Q(reservation__effective_end_at__gt=F("slot_start")),
            reservation__equipment_id=F("equipment_id"),
            slot_start__lt=end_at,
            slot_end__gt=remaining_start,
            reservation__start_at__lte=F("slot_start"),
            reservation__effective_end_at__gt=remaining_start,
        )
    )


def conflicting_slot_starts(
    *, equipment_id: int, start_at: datetime, end_at: datetime, now: datetime,
) -> set[datetime]:
    """Return occupied slot starts in one bounded range for a weekly projection."""
    _validate_id(equipment_id)
    start_at, end_at, now = _normalize_interval(start_at, end_at, now)
    slots = _conflicting_slots(start_at=start_at, end_at=end_at, now=now).filter(
        equipment_id=equipment_id, slot_start__gte=start_at, slot_start__lt=end_at,
    )
    return set(slots.values_list("slot_start", flat=True))


def has_reservation_conflict(
    *, equipment_id: int, start_at: datetime, end_at: datetime, now: datetime | None = None,
) -> bool:
    """Read effective reservation slots for an already authorized equipment.

    A write workflow supplies its lock-time now and synchronizes due expiry before
    allocating slots. Actual equipment use is tracked separately.
    """
    _validate_id(equipment_id)
    slots = _conflicting_slots(
        start_at=start_at, end_at=end_at, now=now if now is not None else timezone.now(),
    )
    return slots.filter(equipment_id=equipment_id).exists()
