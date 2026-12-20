"""Page-scoped, fail-closed occupation projection for authorized lab members."""
from collections import defaultdict

from django.db import DatabaseError, transaction

from reservation.models import Reservation
from usage.models import ActiveUsage, UsageRecord

from .models import Equipment


def occupation_by_equipment(*, lab_id, equipment_ids, user_id, leader):
    """Return only authorized page data; inconsistent facts are never shown as free."""
    ids = set(equipment_ids)
    result = {pk: {"state": "unknown"} for pk in ids}
    if not ids:
        return result
    try:
        with transaction.atomic():
            # Only equipment actually belonging to the authorized lab may be projected.
            scoped = set(Equipment.objects.filter(pk__in=ids, lab_id=lab_id).values_list("pk", flat=True))
            if not scoped:
                return result
            markers = {row["equipment_id"]: row for row in ActiveUsage.objects.filter(
                equipment_id__in=scoped, equipment__lab_id=lab_id,
            ).values("equipment_id", "usage_id", "usage__ended_at", "usage__reservation_id",
                     "usage__reservation__equipment_id", "usage__reservation__membership__lab_id",
                     "usage__reservation__membership__user_id", "usage__reservation__membership__user__username")}
            unfinished = defaultdict(list)
            for device, pk in UsageRecord.objects.filter(
                reservation__equipment_id__in=scoped, reservation__equipment__lab_id=lab_id,
                ended_at__isnull=True,
            ).values_list("reservation__equipment_id", "pk"):
                unfinished[device].append(pk)
            in_use = defaultdict(list)
            for row in Reservation.objects.filter(
                equipment_id__in=scoped, equipment__lab_id=lab_id,
                status=Reservation.Status.IN_USE,
            ).values("id", "equipment_id", "effective_end_at", "end_at"):
                in_use[row["equipment_id"]].append(row)
            for pk in scoped:
                marker = markers.get(pk)
                records, bookings = unfinished[pk], in_use[pk]
                if marker is None:
                    if not records and not bookings:
                        result[pk] = {"state": "free"}
                    continue
                if (marker["usage__ended_at"] is not None
                        or marker["usage__reservation__equipment_id"] != pk
                        or marker["usage__reservation__membership__lab_id"] != lab_id
                        or records != [marker["usage_id"]] or len(bookings) != 1
                        or bookings[0]["id"] != marker["usage__reservation_id"]
                        or bookings[0]["effective_end_at"] != bookings[0]["end_at"]):
                    continue
                result[pk] = {"state": "occupied"}
                if leader:
                    result[pk].update(username=marker["usage__reservation__membership__user__username"],
                                      usage_id=marker["usage_id"])
                elif marker["usage__reservation__membership__user_id"] == user_id:
                    result[pk]["own"] = True
    except DatabaseError:
        return {pk: {"state": "unknown"} for pk in ids}
    return result
