from datetime import UTC, datetime

from django.db import IntegrityError
from django.utils.timezone import is_aware

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import business_savepoint

from .models import Reservation, ReservationSlot
from .selectors import _UNSTARTED_STATUSES, _reservations_in_lab
from .validation import (
    SLOT_DURATION, START_GRACE_PERIOD, _normalize_time, _validate_id, validate_reservation_interval,
)


_CANCELLATION_ROLES = {
    "LEAVE_APPROVED": ActorRole.LEADER,
    "MEMBER_EXIT": ActorRole.MEMBER,
    "MEMBER_REMOVED": ActorRole.LEADER,
    "LAB_DISSOLVED": ActorRole.PLATFORM_ADMIN,
    "FAULT_CONFIRMED": ActorRole.LEADER,
}


def _scoped_reservation(reservation_id: int, ctx: OperationContext) -> Reservation:
    _validate_id(reservation_id)
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB:
        raise InvalidInput()
    try:
        return _reservations_in_lab(ctx.lab_id).get(pk=reservation_id)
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


def _require_lab_context(ctx: OperationContext) -> None:
    if not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB:
        raise InvalidInput()
    _validate_id(ctx.lab_id)


def _reservation_id_set(reservation_ids) -> set[int]:
    if not isinstance(reservation_ids, (list, tuple, set, frozenset)):
        raise InvalidInput()
    return {_validate_id(reservation_id) for reservation_id in reservation_ids}


def _lock_reservations(lab_id: int, reservation_ids: set[int]) -> list[Reservation]:
    rows = _reservations_in_lab(lab_id).filter(pk__in=reservation_ids)
    return list(rows.select_for_update(of=("self",)).order_by("pk"))


def _is_due(reservation: Reservation, now: datetime) -> bool:
    if reservation.status == Reservation.Status.PENDING:
        return now >= reservation.start_at
    return reservation.status == Reservation.Status.APPROVED and now - reservation.start_at >= START_GRACE_PERIOD


def _store_unstarted_transition(reservation: Reservation, status, *, ctx: OperationContext, fields=()) -> None:
    reservation.status = status
    reservation.updated_at = ctx.now
    reservation.save(update_fields=("status", "updated_at", *fields))
    release_reservation_slots(reservation.pk, ctx=ctx)


def cancel_unstarted_reservations(*, reservation_ids, reason_code: str, ctx: OperationContext) -> list[int]:
    """Cancel authorized unstarted reservations after the caller synchronizes due facts."""
    with business_savepoint():
        _require_lab_context(ctx)
        if not isinstance(reason_code, str) or reason_code not in _CANCELLATION_ROLES:
            raise InvalidInput()
        if ctx.actor_role is not _CANCELLATION_ROLES[reason_code]:
            raise AccessDenied()
        ids = _reservation_id_set(reservation_ids)
        rows = _lock_reservations(ctx.lab_id, ids)
        if len(rows) != len(ids):
            raise ResourceNotFound()

        now = _normalize_time(ctx.now)
        unstarted = [row for row in rows if row.status in _UNSTARTED_STATUSES]
        if any(_is_due(row, now) for row in unstarted):
            raise StateConflict("请先同步已到期的预约。")
        for row in unstarted:
            row.cancelled_by_id = ctx.actor_id
            row.cancelled_at = ctx.now
            row.cancel_reason = reason_code
            _store_unstarted_transition(
                row, Reservation.Status.CANCELLED, ctx=ctx,
                fields=("cancelled_by", "cancelled_at", "cancel_reason"),
            )
        return [row.pk for row in unstarted]


def expire_reservations(*, now: datetime, reservation_ids, ctx: OperationContext) -> list[int]:
    """Materialize due reservations from explicit IDs in one SYSTEM lab scope."""
    with business_savepoint():
        _require_lab_context(ctx)
        if ctx.actor_role is not ActorRole.SYSTEM:
            raise AccessDenied()
        now = _normalize_time(now)
        if now != _normalize_time(ctx.now):
            raise InvalidInput()
        ids = _reservation_id_set(reservation_ids)
        due = [row for row in _lock_reservations(ctx.lab_id, ids) if _is_due(row, now)]
        for row in due:
            _store_unstarted_transition(row, Reservation.Status.EXPIRED, ctx=ctx)
        return [row.pk for row in due]
