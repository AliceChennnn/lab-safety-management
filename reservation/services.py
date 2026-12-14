from datetime import UTC, datetime

from django.db import IntegrityError
from django.utils.timezone import is_aware

from common.context import OperationContext
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint

from .models import Reservation, ReservationSlot
from .validation import SLOT_DURATION, validate_reservation_interval


def _scoped_reservation(reservation_id: int, ctx: OperationContext) -> Reservation:
    if type(reservation_id) is not int or not 0 < reservation_id < 2**63:
        raise InvalidInput()
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB:
        raise InvalidInput()
    try:
        return Reservation.objects.get(
            pk=reservation_id,
            membership__lab_id=ctx.lab_id,
            equipment__lab_id=ctx.lab_id,
            equipment__category__lab_id=ctx.lab_id,
        )
    except Reservation.DoesNotExist:
        raise ResourceNotFound() from None


def allocate_reservation_slots(reservation_id: int, *, ctx: OperationContext) -> list[ReservationSlot]:
    """Create all slots in the caller's authorized approval transaction.

    The caller owns authorization, current device and qualification checks,
    expiry processing, and the APPROVED transition.
    """
    try:
        with business_savepoint():
            reservation = _scoped_reservation(reservation_id, ctx)
            if reservation.status != Reservation.Status.APPROVED:
                raise StateConflict()
            if reservation.effective_end_at != reservation.end_at:
                raise ServiceUnavailable()
            validate_reservation_interval(
                start_at=reservation.start_at, end_at=reservation.end_at, now=ctx.now,
            )

            count = (reservation.end_at - reservation.start_at) // SLOT_DURATION
            starts = [reservation.start_at + offset * SLOT_DURATION for offset in range(count)]
            slots = reservation.slots.order_by("slot_start", "pk")
            existing = list(slots)
            if existing:
                expected = [(reservation.equipment_id, start) for start in starts]
                if [(slot.equipment_id, slot.slot_start) for slot in existing] != expected:
                    raise ServiceUnavailable()
                return existing

            ReservationSlot.objects.bulk_create([
                ReservationSlot(
                    reservation=reservation, equipment_id=reservation.equipment_id, slot_start=start,
                )
                for start in starts
            ])
            return list(slots.all())
    except IntegrityError as error:
        if error.args and error.args[0] == 1062:
            raise ResourceConflict() from None
        raise


def _completion_cutoff(reservation: Reservation, ended_at: datetime) -> datetime:
    if ended_at >= reservation.end_at:
        return reservation.end_at
    ended_at = ended_at.astimezone(UTC)
    boundary = ended_at.replace(minute=ended_at.minute // 30 * 30, second=0, microsecond=0)
    if ended_at == boundary:
        return boundary
    if reservation.end_at - boundary <= SLOT_DURATION:
        return reservation.end_at
    return boundary + SLOT_DURATION


def release_reservation_slots(
    reservation_id: int, *, from_at: datetime | None = None, ctx: OperationContext,
) -> int:
    """Release slots in the same transaction as the authorized state transition.

    Full release applies to an unused terminal reservation. Completion releases
    only whole remaining slots, starting at the persisted effective end.
    """
    with business_savepoint():
        reservation = _scoped_reservation(reservation_id, ctx)
        slots = reservation.slots.all()
        if from_at is None:
            if reservation.status not in (
                Reservation.Status.CANCELLED, Reservation.Status.EXPIRED, Reservation.Status.REJECTED,
            ):
                raise StateConflict()
            if hasattr(reservation, "usagerecord"):
                raise ServiceUnavailable()
        else:
            if reservation.status != Reservation.Status.COMPLETED:
                raise StateConflict()
            if not isinstance(from_at, datetime) or not is_aware(from_at):
                raise InvalidInput()
            ended_at = getattr(getattr(reservation, "usagerecord", None), "ended_at", None)
            if ended_at is None or ended_at < reservation.start_at:
                raise ServiceUnavailable()
            cutoff = _completion_cutoff(reservation, ended_at)
            if cutoff != reservation.effective_end_at:
                raise ServiceUnavailable()
            if from_at.astimezone(UTC) != cutoff.astimezone(UTC):
                raise InvalidInput()
            slots = slots.filter(slot_start__gte=cutoff, slot_start__lt=reservation.end_at)

        if slots.exclude(equipment_id=reservation.equipment_id).exists():
            raise ServiceUnavailable()
        deleted, _ = slots.delete()
        return deleted
