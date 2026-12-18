"""System reservation expiry and delivery of its required events."""
from dataclasses import replace
from datetime import datetime

from django.utils import timezone

from audit import services as audit
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ExpectedBusinessError, InvalidInput, ServiceUnavailable
from common.transactions import business_savepoint, business_transaction, lock_users
from notice import services as notice
from notice.models import Notification
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import MAX_RESERVATION_EXPIRY_BATCH, _UNSTARTED_STATUSES, _reservations_in_lab
from reservation.services import expire_reservations
from reservation.validation import _validate_id


def _expiry_ids(reservation_ids) -> set[int]:
    if (not isinstance(reservation_ids, (list, tuple, set, frozenset))
            or len(reservation_ids) > MAX_RESERVATION_EXPIRY_BATCH):
        raise InvalidInput()
    return {_validate_id(pk) for pk in reservation_ids}


def _record_expiry(ctx, reservation_id, recipient_id, previous_status):
    event = replace(ctx, event_key=f"reservation:{reservation_id}:1:expired")
    action = Action.RESERVATION_EXPIRED
    before = {"status": previous_status}
    after = {"status": Reservation.Status.EXPIRED}
    log = audit.record_event(
        ctx=event, action=action, result=Result.SUCCESS, target_type="RESERVATION",
        target_id=reservation_id, before_data=before, after_data=after,
    )
    if (
        not isinstance(log, AuditLog) or log.pk is None
        or (log.action, log.result, log.scope, log.lab_id) != (action, Result.SUCCESS, Scope.LAB, event.lab_id)
        or (log.actor_id, log.actor_role) != (None, ActorRole.SYSTEM)
        or (log.request_id, log.occurred_at, log.reason_code) != (event.request_id, event.now, "")
        or (log.target_type, log.target_id) != ("RESERVATION", reservation_id)
        or (log.before_data, log.after_data) != (before, after)
    ):
        raise ServiceUnavailable()
    delivered = notice.create_notification(
        recipient_id=recipient_id, event_type=action.value, event_key=event.event_key,
        ctx=event, target_type="RESERVATION", target_id=reservation_id, data={},
    )
    if (
        not isinstance(delivered, Notification) or delivered.pk is None
        or (delivered.recipient_id, delivered.lab_id) != (recipient_id, event.lab_id)
        or (delivered.target_type, delivered.target_id) != ("RESERVATION", reservation_id)
        or (delivered.event_type, delivered.event_key) != (action.value, event.event_key)
    ):
        raise ServiceUnavailable()


def expire_reservations_with_events(*, ctx: OperationContext, reservation_ids) -> list[int]:
    """Write expiry and its events in a trusted caller's already locked SYSTEM/LAB transaction."""
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM:
        raise AccessDenied()
    ids = _expiry_ids(reservation_ids)
    with business_savepoint():
        rows = _reservations_in_lab(_validate_id(ctx.lab_id)).filter(pk__in=ids)
        snapshot = {
            pk: (status, owner)
            for pk, status, owner in rows.filter(status__in=_UNSTARTED_STATUSES).values_list(
                "pk", "status", "membership__user_id",
            )
        }
        if not snapshot:
            return []

        try:
            changed = expire_reservations(now=ctx.now, reservation_ids=set(snapshot), ctx=ctx)
            expired = dict(rows.filter(
                pk__in=changed, status=Reservation.Status.EXPIRED,
            ).values_list("pk", "membership__user_id"))
            if len(expired) != len(changed):
                raise ServiceUnavailable()
            for pk in changed:
                if pk not in snapshot or expired[pk] != snapshot[pk][1]:
                    raise ServiceUnavailable()
                previous_status, owner = snapshot[pk]
                _record_expiry(ctx, pk, owner, previous_status)
        except ExpectedBusinessError as error:
            # A failed system step must roll back the transaction that invoked it too.
            raise ServiceUnavailable() from error
        return changed


def process_due_reservations(*, lab_id: int, reservation_ids, now=None) -> list[int]:
    """Process one system batch. Sample the decision time only after obtaining its locks."""
    _validate_id(lab_id)
    if now is not None and (not isinstance(now, datetime) or not timezone.is_aware(now)):
        raise InvalidInput()
    ids = _expiry_ids(reservation_ids)
    if not ids:
        return []
    with business_transaction(lab_ids=[lab_id]):
        rows = _reservations_in_lab(lab_id).filter(status__in=_UNSTARTED_STATUSES)
        eligible = dict(rows.filter(pk__in=ids).values_list("pk", "membership__user_id"))
        if not eligible:
            return []
        lock_users(user_ids=eligible.values())
        # The database may lock rows while evaluating a join, so only pass scoped IDs to it.
        locked = list(rows.filter(pk__in=eligible).select_for_update(of=("self",)).order_by("pk").values_list(
            "pk", "membership__user_id",
        ))
        if any(owner != eligible[pk] for pk, owner in locked):
            raise ServiceUnavailable()
        locked_ids = [pk for pk, _ in locked]
        list(ReservationSlot.objects.select_for_update(of=("self",)).filter(
            reservation_id__in=locked_ids,
        ).order_by("pk").values_list("pk", flat=True))
        ctx = system_context(now=timezone.now() if now is None else now, scope=Scope.LAB, lab_id=lab_id,
                             event_key="reservation_due")
        return expire_reservations_with_events(ctx=ctx, reservation_ids=locked_ids)
