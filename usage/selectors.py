from datetime import UTC, datetime

from django.db import DatabaseError, transaction
from django.db.models import Case, Count, Exists, F, OuterRef, Prefetch, Q, Value, When
from django.utils.timezone import is_aware

from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable
from equipment.models import Equipment
from org.models import Lab, LabMembership
from org.selectors import list_my_labs
from reservation.models import Reservation
from reservation.selectors import _reservations_in_lab

from .models import ActiveUsage, UsageAnomaly, UsageRecord


MAX_USAGE_EXPIRY_BATCH = 100


def _monitor_rows(rows, *, now):
    """Order before pagination, including overdue uses the scheduler has not processed."""
    consistent = Q(
        activeusage__equipment_id=F("reservation__equipment_id"),
        reservation__status=Reservation.Status.IN_USE,
        reservation__effective_end_at=F("reservation__end_at"),
    )
    anomalies = UsageAnomaly.objects.only("usage_id", "anomaly_type").order_by("occurred_at", "pk")
    return rows.filter(ended_at__isnull=True).annotate(
        is_overdue=Q(reservation__end_at__lte=now),
        occupation_consistent=Case(When(consistent, then=Value(True)), default=Value(False)),
        has_anomaly=Exists(anomalies.filter(usage_id=OuterRef("pk"))),
    ).annotate(
        needs_attention=(Q(is_overdue=True) | Q(occupation_consistent=False)
                         | Q(authorization_ended_at__isnull=False) | Q(has_anomaly=True)),
    ).select_related(
        "reservation__membership__user", "reservation__membership__lab", "reservation__equipment",
    ).prefetch_related(Prefetch("usageanomaly_set", queryset=anomalies, to_attr="anomalies")).order_by(
        "-needs_attention", "-is_overdue", "reservation__end_at", "pk",
    )


def my_current_usage_rows(*, user_id, now):
    """Only current occupations bound to the user's exact effective membership."""
    memberships = list_my_labs(user_id=user_id).order_by().values("pk")
    rows = _actual_usage_rows(None).filter(reservation__membership_id__in=memberships)
    return _monitor_rows(rows, now=now)


def lab_usage_monitor_rows(*, lab_id, now):
    """Local leaders also need to see unfinished records whose marker is inconsistent."""
    rows = UsageRecord.objects.filter(reservation__in=_reservations_in_lab(lab_id))
    return _monitor_rows(rows, now=now)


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


def _actual_usage_rows(lab_id: int | None):
    rows = UsageRecord.objects.filter(
        ended_at__isnull=True, reservation__status=Reservation.Status.IN_USE,
        activeusage__equipment_id=F("reservation__equipment_id"),
        reservation__equipment__lab_id=F("reservation__membership__lab_id"),
        reservation__equipment__category__lab_id=F("reservation__membership__lab_id"),
    )
    if lab_id is not None:
        _validate_id(lab_id)
        rows = rows.filter(reservation__membership__lab_id=lab_id)
    return rows


def _unreported_overdue_usages(lab_id: int | None):
    already_overdue = UsageAnomaly.objects.filter(usage_id=OuterRef("pk"), anomaly_type=UsageAnomaly.Type.OVERDUE)
    return _actual_usage_rows(lab_id).filter(~Exists(already_overdue))


def list_actual_usage_details(
    *, lab_id: int, membership_id: int | None = None, equipment_id: int | None = None,
    category_id: int | None = None, user_id: int | None = None, after_id: int = 0,
    limit: int = MAX_USAGE_EXPIRY_BATCH,
) -> list[dict]:
    """Read actual occupations in a verified lab scope, including ended memberships."""
    _validate_id(lab_id)
    if (type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit <= MAX_USAGE_EXPIRY_BATCH):
        raise InvalidInput()
    filters = {
        "reservation__membership_id": membership_id,
        "reservation__equipment_id": equipment_id,
        "reservation__equipment__category_id": category_id,
        "reservation__membership__user_id": user_id,
    }
    filters = {name: value for name, value in filters.items() if value is not None}
    for value in filters.values():
        _validate_id(value)
    return list(_actual_usage_rows(lab_id).filter(pk__gt=after_id, **filters).order_by("pk").values(
        "id", "started_at", "authorization_ended_at",
        membership_id=F("reservation__membership_id"), equipment_id=F("reservation__equipment_id"),
        user_id=F("reservation__membership__user_id"), reservation_end_at=F("reservation__end_at"),
    )[:limit])


def list_due_usage_ids(
    *, now: datetime, lab_id: int | None = None, after_id: int = 0, limit: int = MAX_USAGE_EXPIRY_BATCH,
) -> list[int]:
    """Read bounded candidates for their first OVERDUE event."""
    if (not isinstance(now, datetime) or not is_aware(now)
            or type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit <= MAX_USAGE_EXPIRY_BATCH):
        raise InvalidInput()
    return list(_unreported_overdue_usages(lab_id).filter(
        pk__gt=after_id, reservation__end_at__lte=now,
    ).order_by("pk").values_list("pk", flat=True)[:limit])


class InconsistentUsageMarker(ServiceUnavailable):
    """The occupancy marker does not identify a live use of this device."""


def get_active_usage(equipment_id: int) -> UsageRecord | None:
    """Read the actual occupation of an already scoped device."""
    _validate_id(equipment_id)
    try:
        marker = ActiveUsage.objects.select_related("usage__reservation").get(equipment_id=equipment_id)
    except ActiveUsage.DoesNotExist:
        return None
    usage = marker.usage
    if usage.reservation.equipment_id != equipment_id or usage.ended_at is not None:
        raise InconsistentUsageMarker()
    return usage


def _unmatched_occupation_evidence():
    # A reservation/use can still be live even when its marker is missing.
    unmarked = Reservation.objects.filter(
        Q(status=Reservation.Status.IN_USE) | Q(usagerecord__isnull=False, usagerecord__ended_at__isnull=True),
        equipment_id=OuterRef("pk"), usagerecord__activeusage__isnull=True,
    )
    misplaced = ActiveUsage.objects.filter(usage__reservation__equipment_id=OuterRef("pk")).exclude(
        equipment_id=F("usage__reservation__equipment_id"),
    )
    return Exists(unmarked) | Exists(misplaced)


def equipment_is_confirmed_free() -> Q:
    """Equipment queryset condition for a read that specifically requires zero actual occupancy."""
    return Q(activeusage__isnull=True, category__lab_id=F("lab_id")) & ~_unmatched_occupation_evidence()


def _valid_occupation_marker():
    return Q(
        activeusage__usage__ended_at__isnull=True,
        activeusage__usage__reservation__equipment_id=F("pk"),
        activeusage__usage__reservation__membership__lab_id=F("lab_id"),
        activeusage__usage__reservation__status=Reservation.Status.IN_USE,
        activeusage__usage__reservation__effective_end_at=F("activeusage__usage__reservation__end_at"),
    )


def _inconsistent_occupation():
    return (
        ~Q(category__lab_id=F("lab_id"))
        | _unmatched_occupation_evidence()
        | (Q(activeusage__isnull=False) & ~_valid_occupation_marker())
    )


def _occupation_state():
    return Case(
        When(_inconsistent_occupation(), then=Value("unknown")),
        When(activeusage__isnull=True, then=Value("free")),
        default=Value("occupied"),
    )


def get_equipment_occupation_state(equipment_id: int) -> str:
    """Read the occupancy state of an authorized device without loading any occupant identity."""
    _validate_id(equipment_id)
    try:
        return Equipment.objects.values_list(_occupation_state(), flat=True).get(pk=equipment_id)
    except Equipment.DoesNotExist:
        raise ResourceNotFound() from None


def confirmed_actual_occupation_count_in_lab(*, lab_id: int) -> int | None:
    """Count occupied devices for an authorized active lab; return None for an unreliable total."""
    _validate_id(lab_id)
    inconsistent = Equipment.objects.filter(_inconsistent_occupation(), lab_id=OuterRef("pk"))
    try:
        with transaction.atomic():
            count, unknown = Lab.objects.filter(pk=lab_id, status=Lab.Status.ACTIVE).annotate(
                occupied=Count("equipment__activeusage"), unknown=Exists(inconsistent),
            ).values_list("occupied", "unknown").get()
    except Lab.DoesNotExist:
        raise ResourceNotFound() from None
    except DatabaseError:
        return None
    return None if unknown else count


def _viewer_occupations(*, user_id, lab_id, equipment_ids, include_details):
    for value in (user_id, lab_id, *equipment_ids):
        _validate_id(value)
    if not equipment_ids:
        return {}
    viewer = list_my_labs(user_id=user_id).order_by().values("pk")
    # Restrict the projection before reading any occupant identity. The effective
    # viewer membership and all occupation facts are evaluated in the same SELECT.
    fields = {}
    if include_details:
        fields = {
            "marked_usage": F("activeusage__usage_id"),
            "viewer_membership": F("lab__memberships__pk"),
            "using_membership": F("activeusage__usage__reservation__membership_id"),
            "display_username": Case(When(
                lab__memberships__role=LabMembership.Role.LEADER,
                then=F("activeusage__usage__reservation__membership__user__username"),
            )),
        }
    rows = Equipment.objects.filter(
        pk__in=equipment_ids, lab_id=lab_id, category__lab_id=lab_id, lab__memberships__in=viewer,
    ).values("pk", state=_occupation_state(), **fields)
    try:
        with transaction.atomic():
            result = {}
            for row in rows:
                occupation = {"state": row["state"]}
                if include_details and row["state"] == "occupied":
                    if row["display_username"] is not None:
                        occupation.update(username=row["display_username"], usage_id=row["marked_usage"])
                    elif row["viewer_membership"] == row["using_membership"]:
                        occupation["own"] = True
                result[row["pk"]] = occupation
            return result
    except (DatabaseError, ServiceUnavailable):
        return {pk: {"state": "unknown"} for pk in equipment_ids}


def equipment_occupation_states_for_viewer(*, user_id, lab_id, equipment_ids, include_details=False) -> dict:
    """Project a page in one query. Unknown or out-of-scope devices reveal no details."""
    ids = tuple(equipment_ids)
    rows = _viewer_occupations(user_id=user_id, lab_id=lab_id, equipment_ids=ids, include_details=include_details)
    return {pk: rows.get(pk, {"state": "unknown"}) for pk in ids}


def equipment_occupation_for_viewer(*, user_id: int, lab_id: int, equipment_id: int) -> dict:
    """Read one scoped device with permitted detail; hide inaccessible or missing devices."""
    rows = _viewer_occupations(user_id=user_id, lab_id=lab_id, equipment_ids=(equipment_id,), include_details=True)
    if equipment_id not in rows:
        raise ResourceNotFound()
    return rows[equipment_id]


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
