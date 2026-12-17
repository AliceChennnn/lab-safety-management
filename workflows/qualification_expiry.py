"""Natural qualification expiry and the consequences for its current dependencies."""
from dataclasses import replace
from datetime import datetime

from django.db.models import Q
from django.utils import timezone

from audit import services as audit
from audit.models import AuditLog, Result
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint, business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from notice import services as notice
from notice.models import Notification
from org.models import Lab, LabMembership
from org.selectors import get_effective_leader_user_ids
from qualification.lifecycle import expire_qualifications
from qualification.models import Qualification
from qualification.selectors import is_qualification_requirement_satisfied, require_qualification_for_interval
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import MAX_RESERVATION_EXPIRY_BATCH, _UNSTARTED_STATUSES, _reservations_in_lab
from reservation.services import cancel_unstarted_reservations
from reservation.validation import _validate_id
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord

from .reservation_expiry import expire_reservations_with_events
from .usage_overdue import record_system_usage_anomaly_with_events


MAX_QUALIFICATION_EXPIRY_BATCH = 100
_REASON = "QUALIFICATION_EXPIRED"


def _lock(rows):
    list(rows.select_for_update(of=("self",)).order_by("pk").values_list("pk", flat=True))


def _record(ctx, *, action, target_type, pk, owner, key, before, after, reason=""):
    event = replace(ctx, event_key=key)
    log = audit.record_event(
        ctx=event, action=action, target_type=target_type, target_id=pk, result=Result.SUCCESS,
        before_data={"status": before}, after_data={"status": after}, reason_code=reason,
    )
    if (
        not isinstance(log, AuditLog) or log.pk is None
        or (log.action, log.result, log.scope, log.lab_id) != (action, Result.SUCCESS, Scope.LAB, event.lab_id)
        or (log.actor_id, log.actor_role) != (None, ActorRole.SYSTEM)
        or (log.request_id, log.occurred_at, log.reason_code) != (event.request_id, event.now, reason)
        or (log.target_type, log.target_id) != (target_type, pk)
        or (log.before_data, log.after_data) != ({"status": before}, {"status": after})
    ):
        raise ServiceUnavailable()
    receipt = notice.create_notification(
        ctx=event, event_type=action.value, recipient_id=owner, event_key=key,
        target_type=target_type, target_id=pk, data={},
    )
    if (
        not isinstance(receipt, Notification) or receipt.pk is None
        or (receipt.recipient_id, receipt.lab_id, receipt.event_key) != (owner, event.lab_id, key)
        or (receipt.event_type, receipt.target_type, receipt.target_id) != (action.value, target_type, pk)
    ):
        raise ServiceUnavailable()


def _still_qualified_for_interval(booking, now):
    try:
        require_qualification_for_interval(
            membership_id=booking.membership_id, equipment_id=booking.equipment_id,
            start_at=booking.start_at, end_at=booking.end_at, now=now,
        )
    except (ResourceNotFound, StateConflict):
        return False
    return True


def _lock_dependencies(lab_id, grants):
    links = Q()
    for grant in grants:
        links |= Q(membership_id=grant.membership_id, equipment__category_id=grant.category_id)
    candidates = _reservations_in_lab(lab_id).filter(
        links, equipment__category__requires_qualification=True,
        status__in=(*_UNSTARTED_STATUSES, Reservation.Status.IN_USE),
    )
    planned = dict(candidates.values_list("pk", "equipment_id"))
    _lock(Equipment.objects.filter(pk__in=set(planned.values()), lab_id=lab_id, category__lab_id=lab_id))
    bookings = list(candidates.filter(pk__in=planned).select_for_update(of=("self",)).select_related("equipment__category")
                    .order_by("pk"))
    if {booking.pk: booking.equipment_id for booking in bookings} != planned:
        raise ServiceUnavailable()
    _lock(ReservationSlot.objects.filter(reservation_id__in=[row.pk for row in bookings]))
    usages = UsageRecord.objects.filter(
        reservation_id__in=[row.pk for row in bookings if row.status == Reservation.Status.IN_USE],
    )
    _lock(usages)
    _lock(ActiveUsage.objects.filter(usage_id__in=usages.values("pk")))
    return bookings


def _finish_dependents(ctx, bookings, expired, leaders):
    affected = {}
    for booking in bookings:
        grant = expired.get((booking.membership_id, booking.equipment.category_id))
        if grant is not None and grant.training_version == booking.equipment.category.training_version:
            affected[booking.pk] = (booking, grant)

    unstarted = [pk for pk, (booking, _) in affected.items() if booking.status in _UNSTARTED_STATUSES]
    for offset in range(0, len(unstarted), MAX_RESERVATION_EXPIRY_BATCH):
        ids = unstarted[offset:offset + MAX_RESERVATION_EXPIRY_BATCH]
        naturally_expired = set(expire_reservations_with_events(ctx=ctx, reservation_ids=ids))
        cancel = [pk for pk in ids if pk not in naturally_expired and not _still_qualified_for_interval(
            affected[pk][0], ctx.now,
        )]
        cancelled = cancel_unstarted_reservations(reservation_ids=cancel, reason_code=_REASON, ctx=ctx)
        if cancelled != cancel:
            raise ServiceUnavailable()
        if cancelled and _reservations_in_lab(ctx.lab_id).filter(
            pk__in=cancelled, status=Reservation.Status.CANCELLED, cancel_reason=_REASON,
            cancelled_by__isnull=True, cancelled_at=ctx.now,
        ).count() != len(cancelled):
            raise ServiceUnavailable()
        for pk in cancelled:
            booking, grant = affected[pk]
            _record(
                ctx, action=audit.Action.RESERVATION_CANCELLED, target_type="RESERVATION", pk=pk,
                owner=grant.membership.user_id, key=f"reservation:{pk}:1:cancelled",
                before=booking.status, after=Reservation.Status.CANCELLED, reason=_REASON,
            )

    for booking, grant in affected.values():
        if booking.status != Reservation.Status.IN_USE or is_qualification_requirement_satisfied(
            membership_id=booking.membership_id, equipment_id=booking.equipment_id, now=ctx.now,
        ):
            continue
        usage = UsageRecord.objects.filter(reservation=booking, ended_at__isnull=True).first()
        if usage is None or not ActiveUsage.objects.filter(usage=usage, equipment_id=booking.equipment_id).exists():
            raise ServiceUnavailable()
        if usage.started_at >= grant.expires_at:
            # An expired grant cannot explain this start. Leave the unresolved batch for investigation.
            raise ServiceUnavailable()
        record_system_usage_anomaly_with_events(
            ctx=ctx, usage_id=usage.pk, owner_id=grant.membership.user_id, occurred_at=grant.expires_at,
            leader_ids=leaders, anomaly_type=UsageAnomaly.Type.QUALIFICATION_LOST,
        )


def _materialize_locked(ctx, *, initial, grants, leaders, bookings):
    """Apply one locked batch of due grants and write its SYSTEM audit/notifications."""
    actual = expire_qualifications(ctx=ctx, qualification_ids=[grant.pk for grant in grants])
    expired_rows = Qualification.objects.filter(pk__in=actual, status=Qualification.Status.EXPIRED,
                                               membership__lab_id=ctx.lab_id, category__lab_id=ctx.lab_id)
    confirmed = {row.pk: row for row in expired_rows.select_related("membership")}
    if set(confirmed) != set(actual):
        raise ServiceUnavailable()
    expired = {}
    for pk in actual:
        grant = confirmed[pk]
        if (grant.active_marker is not None or grant.invalidated_reason != "EXPIRED"
                or grant.expires_at is None or grant.invalidated_at != grant.expires_at or grant.expires_at > ctx.now):
            raise ServiceUnavailable()
        expired[grant.membership_id, grant.category_id] = grant
        _record(
            ctx, action=audit.Action.QUALIFICATION_EXPIRED, target_type="QUALIFICATION", pk=grant.pk,
            owner=grant.membership.user_id, key=f"qualification:{pk}:2:expired",
            before=Qualification.Status.ACTIVE, after=Qualification.Status.EXPIRED,
        )
    _finish_dependents(ctx, bookings, expired, leaders)
    return actual


def _validate_batch(qualification_ids):
    if (not isinstance(qualification_ids, (list, tuple, set, frozenset))
            or len(qualification_ids) > MAX_QUALIFICATION_EXPIRY_BATCH):
        raise InvalidInput()
    return {_validate_id(pk) for pk in qualification_ids}


def expire_qualifications_with_events(*, ctx: OperationContext, qualification_ids) -> list[int]:
    """Materialize due qualifications in an already locked SYSTEM/LAB caller transaction."""
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM:
        raise AccessDenied()
    lab_id = _validate_id(ctx.lab_id)
    ids = _validate_batch(qualification_ids)
    if not ids:
        return []
    with business_savepoint():
        rows = Qualification.objects.filter(
            membership__lab_id=lab_id, category__lab_id=lab_id,
            status=Qualification.Status.ACTIVE, expires_at__isnull=False,
        )
        fields = ("pk", "membership_id", "category_id", "membership__user_id")
        initial = list(rows.filter(pk__in=ids).order_by("pk").values_list(*fields))
        if not initial:
            return []
        leaders = get_effective_leader_user_ids(lab_id)
        _lock(Lab.objects.filter(pk=lab_id))
        _lock(LabMembership.objects.filter(pk__in={member for _, member, _, _ in initial}, lab_id=lab_id))
        _lock(EquipmentCategory.objects.filter(pk__in={category for _, _, category, _ in initial}, lab_id=lab_id))
        scoped = rows.filter(pk__in=[pk for pk, _, _, _ in initial]).order_by("pk")
        _lock(scoped)
        grants = list(scoped.select_related("membership"))
        if [(grant.pk, grant.membership_id, grant.category_id, grant.membership.user_id) for grant in grants] != initial:
            raise ServiceUnavailable()
        bookings = _lock_dependencies(lab_id, grants)
        if get_effective_leader_user_ids(lab_id) != leaders:
            raise ServiceUnavailable()
        return _materialize_locked(ctx, initial=initial, grants=grants, leaders=leaders, bookings=bookings)


def process_due_qualifications(*, lab_id: int, qualification_ids, now=None) -> list[int]:
    """Materialize an explicit SYSTEM batch only with its required auditable consequences."""
    _validate_id(lab_id)
    if now is not None and (not isinstance(now, datetime) or not timezone.is_aware(now)):
        raise InvalidInput()
    ids = _validate_batch(qualification_ids)
    if not ids:
        return []

    with business_transaction(lab_ids=[lab_id]):
        rows = Qualification.objects.filter(
            membership__lab_id=lab_id, category__lab_id=lab_id,
            status=Qualification.Status.ACTIVE, expires_at__isnull=False,
        )
        fields = ("pk", "membership_id", "category_id", "membership__user_id")
        initial = list(rows.filter(pk__in=ids).order_by("pk").values_list(*fields))
        if not initial:
            return []

        leaders = get_effective_leader_user_ids(lab_id)
        lock_users(user_ids=(*leaders, *(owner for _, _, _, owner in initial)))
        _lock(Lab.objects.filter(pk=lab_id))
        _lock(LabMembership.objects.filter(pk__in={member for _, member, _, _ in initial}, lab_id=lab_id))
        _lock(EquipmentCategory.objects.filter(pk__in={category for _, _, category, _ in initial}, lab_id=lab_id))
        scoped = rows.filter(pk__in=[pk for pk, _, _, _ in initial]).order_by("pk")
        _lock(scoped)
        grants = list(scoped.select_related("membership"))
        if [(grant.pk, grant.membership_id, grant.category_id, grant.membership.user_id) for grant in grants] != initial:
            raise ServiceUnavailable()
        bookings = _lock_dependencies(lab_id, grants)
        ctx = system_context(now=timezone.now() if now is None else now, scope=Scope.LAB, lab_id=lab_id,
                             event_key="qualification_due")
        if get_effective_leader_user_ids(lab_id) != leaders:
            raise ServiceUnavailable()
        return _materialize_locked(ctx, initial=initial, grants=grants, leaders=leaders, bookings=bookings)
