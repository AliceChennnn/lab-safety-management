"""Read-only sources shared by reminder discovery and locked notification delivery."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.utils.timezone import is_aware

from common.exceptions import InvalidInput
from equipment.models import Equipment
from equipment.selectors import equipment_is_healthy_without_open_fault
from leave.models import LeaveRequest
from org.selectors import _effective_memberships
from qualification.selectors import current_qualification_rows
from reservation.models import Reservation
from usage.selectors import _actual_usage_rows


@dataclass(frozen=True, slots=True)
class ReminderRule:
    target_type: str
    purpose: str
    lead_time: timedelta

    def key(self, target_id: int) -> str:
        return f"{self.target_type.lower()}:{target_id}:1:{self.purpose}"


REMINDER_RULES = MappingProxyType({
    # On a busy sweep, process the shortest opportunity for delivery first.
    "USAGE_ENDING_SOON": ReminderRule("USAGE_RECORD", "ending_soon", timedelta(minutes=15)),
    "RESERVATION_STARTING_SOON": ReminderRule("RESERVATION", "starting_soon", timedelta(minutes=30)),
    "QUALIFICATION_EXPIRING_DAY": ReminderRule("QUALIFICATION", "expires_day", timedelta(days=1)),
    "QUALIFICATION_EXPIRING_WEEK": ReminderRule("QUALIFICATION", "expires_week", timedelta(days=7)),
})


def _reservation_reminders(now, deadline, memberships):
    # One predicate for all candidates, with the same full-interval qualification and
    # approved-leave rules as an individual booking. A future reminder grants no access.
    grants = current_qualification_rows(now=now).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gte=OuterRef("end_at")),
        membership_id=OuterRef("membership_id"), category_id=OuterRef("equipment__category_id"),
        valid_from__lte=OuterRef("start_at"),
    )
    leaves = LeaveRequest.objects.filter(
        membership_id=OuterRef("membership_id"), status=LeaveRequest.Status.APPROVED,
        start_at__lt=OuterRef("end_at"), effective_end_at__gt=OuterRef("start_at"),
    )
    return Reservation.objects.filter(
        ~Exists(leaves), Q(equipment__category__requires_qualification=False) | Exists(grants),
        membership_id__in=memberships, status=Reservation.Status.APPROVED,
        start_at__gt=now, start_at__lte=deadline, effective_end_at=F("end_at"),
        slots__equipment_id=F("equipment_id"), slots__slot_start=F("start_at"),
        equipment__lab_id=F("membership__lab_id"), equipment__category__lab_id=F("membership__lab_id"),
        equipment_id__in=Equipment.objects.filter(equipment_is_healthy_without_open_fault(), booking_open=True),
        usagerecord__isnull=True,
    )


def _usage_reminders(now, deadline, memberships):
    grants = current_qualification_rows(now=now).filter(
        membership_id=OuterRef("reservation__membership_id"),
        category_id=OuterRef("reservation__equipment__category_id"),
    )
    return _actual_usage_rows(None).filter(
        Q(reservation__equipment__category__requires_qualification=False) | Exists(grants),
        reservation__membership_id__in=memberships, started_at__lte=now,
        reservation__end_at__gt=now, reservation__end_at__lte=deadline,
        reservation__effective_end_at=F("reservation__end_at"),
        reservation__equipment_id__in=Equipment.objects.filter(equipment_is_healthy_without_open_fault()),
        authorization_ended_at__isnull=True, usageanomaly__isnull=True,
    )


def reminder_rows(event_type: str, *, now: datetime) -> QuerySet:
    """Return eligible objects with reminder_owner_id and reminder_lab_id at a trusted instant."""
    if not isinstance(now, datetime) or not is_aware(now):
        raise InvalidInput()
    rule = REMINDER_RULES[event_type]
    now = now.astimezone(UTC)
    deadline = now + rule.lead_time
    memberships = _effective_memberships().values("pk")
    if rule.target_type == "QUALIFICATION":
        # After downtime, deliver only the most relevant milestone still in its window.
        lower = now
        if event_type == "QUALIFICATION_EXPIRING_WEEK":
            lower += REMINDER_RULES["QUALIFICATION_EXPIRING_DAY"].lead_time
        rows = current_qualification_rows(now=now).filter(
            membership_id__in=memberships, expires_at__gt=lower, expires_at__lte=deadline,
        )
    elif rule.target_type == "RESERVATION":
        rows = _reservation_reminders(now, deadline, memberships)
    else:
        rows = _usage_reminders(now, deadline, memberships)
        return rows.annotate(
            reminder_owner_id=F("reservation__membership__user_id"),
            reminder_lab_id=F("reservation__membership__lab_id"),
        )
    return rows.annotate(reminder_owner_id=F("membership__user_id"), reminder_lab_id=F("membership__lab_id"))
