from datetime import UTC, datetime

from django.db.models import Q
from django.utils.timezone import is_aware

from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable
from reservation.selectors import _reservations_in_lab

from .models import ActiveUsage, UsageRecord


def current_usage_rows(member, *, manage=False, include_confirmed_result=False):
    reservations = _reservations_in_lab(member.lab_id)
    if not manage:
        reservations = reservations.filter(membership_id=member.pk)
    rows = UsageRecord.objects.filter(reservation__in=reservations)
    if manage:
        active = Q(activeusage__isnull=False, ended_at__isnull=True)
        if include_confirmed_result:
            active |= Q(ended_at__isnull=False) & (
                Q(ended_by_id=member.user_id, end_method=UsageRecord.EndMethod.LEADER)
                | Q(reservation__membership_id=member.pk)
            )
        rows = rows.filter(active)
    return rows.select_related("reservation__membership__user")


def current_usage_detail(membership, usage_id, *, manage=False):
    """Read a detail in an already authorized current member or leader scope."""
    if not 0 < usage_id < 2**63:
        raise ResourceNotFound()
    item = current_usage_rows(membership, manage=manage, include_confirmed_result=manage).filter(
        pk=usage_id,
    ).first()
    if item is None:
        raise ResourceNotFound()
    return item


def _validate_id(value: int) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()


def get_active_usage(equipment_id: int) -> UsageRecord | None:
    """Read the actual occupation of an already scoped device."""
    _validate_id(equipment_id)
    try:
        marker = ActiveUsage.objects.select_related("usage__reservation").get(equipment_id=equipment_id)
    except ActiveUsage.DoesNotExist:
        return None
    usage = marker.usage
    if usage.reservation.equipment_id != equipment_id or usage.ended_at is not None:
        raise ServiceUnavailable()
    return usage


def has_active_usage_in_lab(lab_id: int) -> bool:
    """Check actual occupation of equipment in the specified laboratory."""
    _validate_id(lab_id)
    return ActiveUsage.objects.filter(equipment__lab_id=lab_id).exists()


def has_active_usage_for_member(membership_id: int) -> bool:
    """Check actual occupation linked to this exact membership."""
    _validate_id(membership_id)
    return ActiveUsage.objects.filter(usage__reservation__membership_id=membership_id).exists()


def has_usage_leave_conflict(
    *, membership_id: int, start_at: datetime, end_at: datetime, now: datetime
) -> bool:
    """Check reservation overlap or an overdue actual occupation for this membership.

    The caller binds the membership and samples now after the necessary locks.
    An occupation remains active until its marker is removed after confirmed stop.
    """
    _validate_id(membership_id)
    try:
        if any(not isinstance(value, datetime) or not is_aware(value) for value in (start_at, end_at, now)):
            raise InvalidInput()
        start_at, end_at, now = (value.astimezone(UTC) for value in (start_at, end_at, now))
    except (ValueError, OverflowError) as error:
        raise InvalidInput() from error
    if end_at <= start_at:
        raise InvalidInput()

    overlap = Q(usage__reservation__start_at__lt=end_at, usage__reservation__end_at__gt=start_at)
    overdue = Q(usage__reservation__end_at__lte=now)
    return ActiveUsage.objects.filter(
        overlap | overdue, usage__reservation__membership_id=membership_id
    ).exists()
