from datetime import datetime

from django.db.models import DateTimeField, ExpressionWrapper, F, Q
from django.utils import timezone

from common.exceptions import InvalidInput

from .models import Reservation, ReservationSlot
from .validation import SLOT_DURATION, START_GRACE_PERIOD, _normalize_interval


def has_reservation_conflict(
    *, equipment_id: int, start_at: datetime, end_at: datetime, now: datetime | None = None,
) -> bool:
    """Read effective reservation slots for an already authorized equipment.

    A write workflow supplies its lock-time now and synchronizes due expiry before
    allocating slots. Actual equipment use is tracked separately.
    """
    if type(equipment_id) is not int or not 0 < equipment_id < 2**63:
        raise InvalidInput()
    start_at, end_at, now = _normalize_interval(
        start_at, end_at, now if now is not None else timezone.now(),
    )
    remaining_start = max(start_at, now)
    if remaining_start >= end_at:
        return False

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
            equipment_id=equipment_id,
            reservation__equipment_id=F("equipment_id"),
            slot_start__lt=end_at,
            slot_end__gt=remaining_start,
            reservation__start_at__lte=F("slot_start"),
            reservation__effective_end_at__gt=remaining_start,
        )
        .exists()
    )
