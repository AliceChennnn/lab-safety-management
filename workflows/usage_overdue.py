"""Materialize actual usage anomalies and their required audit and notifications."""
from dataclasses import replace
from datetime import UTC, datetime

from django.utils import timezone

from accounts.models import User
from audit import services as audit
from audit.models import AuditLog, Result
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ExpectedBusinessError, InvalidInput, ResourceNotFound, ServiceUnavailable
from common.transactions import business_savepoint, business_transaction, lock_users
from notice import services as notice
from notice.models import Notification
from org.permissions import require_active_lab, require_lab_leader
from org.selectors import get_effective_leader_user_ids
from reservation.models import Reservation
from reservation.selectors import _reservations_in_lab
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from usage.selectors import MAX_USAGE_EXPIRY_BATCH, _actual_usage_rows, _unreported_overdue_usages, _validate_id
from usage.services import record_usage_anomaly_state


def _write_anomaly_events(ctx, anomaly, owner, leaders):
    purpose = anomaly.anomaly_type.lower()
    event = replace(ctx, event_key=f"usage_anomaly:{anomaly.pk}:1:{purpose}")
    action = (audit.Action.USAGE_OVERDUE if anomaly.anomaly_type == UsageAnomaly.Type.OVERDUE
              else audit.Action.USAGE_ANOMALY_MARKED)
    snapshot = {"anomaly_type": anomaly.anomaly_type}
    log = audit.record_event(
        ctx=event, action=action, target_type="USAGE_RECORD", target_id=anomaly.usage_id,
        result=Result.SUCCESS, before_data=None, after_data=snapshot,
    )
    if (
        not isinstance(log, AuditLog) or log.pk is None
        or (log.action, log.result, log.scope, log.lab_id) != (action, Result.SUCCESS, Scope.LAB, event.lab_id)
        or (log.actor_id, log.actor_role) != (event.actor_id, event.actor_role)
        or (log.request_id, log.occurred_at, log.reason_code) != (event.request_id, event.now, "")
        or (log.target_type, log.target_id) != ("USAGE_RECORD", anomaly.usage_id)
        or (log.before_data, log.after_data) != (None, snapshot)
    ):
        raise ServiceUnavailable()

    batches = ("USAGE_ANOMALY_USER", (owner,)), ("USAGE_ANOMALY_LEADER", tuple(pk for pk in leaders if pk != owner))
    for event_type, recipients in batches:
        if not recipients:
            continue
        deliveries = notice.create_notifications(
            ctx=event, recipient_ids=recipients, event_type=event_type, event_key=event.event_key,
            target_type="USAGE_RECORD", target_id=anomaly.usage_id, data={},
        )
        if not isinstance(deliveries, list) or len(deliveries) != len(recipients) or any(
            not isinstance(row, Notification) or row.pk is None
            or (row.recipient_id, row.lab_id) != (recipient, event.lab_id)
            or (row.event_type, row.event_key) != (event_type, event.event_key)
            or (row.target_type, row.target_id) != ("USAGE_RECORD", anomaly.usage_id)
            for row, recipient in zip(deliveries, recipients)
        ):
            raise notice.NotificationContractError("Incomplete usage anomaly notifications.")


def record_usage_overdue_with_events(*, ctx: OperationContext, usage_id, owner_id, cutoff, leader_ids) -> bool:
    return record_system_usage_anomaly_with_events(
        ctx=ctx, usage_id=usage_id, owner_id=owner_id, occurred_at=cutoff,
        leader_ids=leader_ids, anomaly_type=UsageAnomaly.Type.OVERDUE,
    )


def _record_anomaly_with_events(*, ctx, usage_id, owner_id, occurred_at, leader_ids, anomaly_type) -> bool:
    try:
        anomaly, created = record_usage_anomaly_state(
            usage_id=usage_id, anomaly_type=anomaly_type, occurred_at=occurred_at, ctx=ctx,
        )
    except ExpectedBusinessError as error:
        raise ServiceUnavailable() from error
    if not created:
        return False
    if (anomaly.usage_id, anomaly.anomaly_type, anomaly.occurred_at, anomaly.detected_at) != (
        usage_id, anomaly_type, occurred_at, ctx.now,
    ):
        raise ServiceUnavailable()
    _write_anomaly_events(ctx, anomaly, owner_id, leader_ids)
    return True


def record_system_usage_anomaly_with_events(
    *, ctx: OperationContext, usage_id: int, owner_id: int, occurred_at, leader_ids, anomaly_type: UsageAnomaly.Type,
) -> bool:
    """Record a SYSTEM anomaly for the caller's already locked usage and recipients."""
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM:
        raise AccessDenied()
    if anomaly_type not in (UsageAnomaly.Type.OVERDUE, UsageAnomaly.Type.QUALIFICATION_LOST):
        raise InvalidInput()
    with business_savepoint():
        return _record_anomaly_with_events(
            ctx=ctx, usage_id=usage_id, owner_id=owner_id, occurred_at=occurred_at,
            leader_ids=leader_ids, anomaly_type=anomaly_type,
        )


def _authorize_eligibility_anomaly(ctx, anomaly_type, affected_user_id):
    if anomaly_type == UsageAnomaly.Type.ACCOUNT_DISABLED:
        _validate_id(affected_user_id)
        if ctx.actor_role is not ActorRole.PLATFORM_ADMIN or not User.objects.filter(
            pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True,
        ).exists():
            raise AccessDenied()
        require_active_lab(ctx.lab_id)
        if not User.objects.filter(
            pk=affected_user_id, account_type=User.AccountType.BUSINESS, is_active=False,
        ).exists():
            raise ResourceNotFound()
        return
    if affected_user_id is not None:
        raise InvalidInput()
    if ctx.actor_role is not ActorRole.LEADER:
        raise AccessDenied()
    require_lab_leader(ctx.actor_id, ctx.lab_id)


def mark_usage_anomalies_with_events(
    *, ctx: OperationContext, usage_ids, anomaly_type: UsageAnomaly.Type, occurred_at: datetime | None = None,
    affected_user_id: int | None = None,
) -> list[int]:
    """Apply vetted account, policy or qualification loss to still-active usage.

    The caller holds the public transaction plus affected account, Session and business
    row locks, revalidates the triggering event, and gives this service the exact usage IDs.
    """
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB:
        raise AccessDenied()
    if anomaly_type not in (
        UsageAnomaly.Type.ACCOUNT_DISABLED, UsageAnomaly.Type.POLICY_CHANGED, UsageAnomaly.Type.QUALIFICATION_LOST,
    ):
        raise InvalidInput()
    if not isinstance(usage_ids, (list, tuple, set, frozenset)) or len(usage_ids) > MAX_USAGE_EXPIRY_BATCH:
        raise InvalidInput()
    for pk in usage_ids:
        _validate_id(pk)
    ids = set(usage_ids)
    occurred_at = ctx.now if occurred_at is None else occurred_at
    if not isinstance(occurred_at, datetime) or not timezone.is_aware(occurred_at):
        raise InvalidInput()
    try:
        occurred_at = occurred_at.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise InvalidInput() from error
    if occurred_at > ctx.now:
        raise InvalidInput()

    with business_savepoint():
        _authorize_eligibility_anomaly(ctx, anomaly_type, affected_user_id)
        scoped = UsageRecord.objects.filter(pk__in=ids, reservation__in=_reservations_in_lab(ctx.lab_id))
        if affected_user_id is not None:
            scoped = scoped.filter(reservation__membership__user_id=affected_user_id)
        usage_states = list(scoped.values_list("pk", "ended_at", "reservation__status", "activeusage__pk"))
        if {pk for pk, _, _, _ in usage_states} != ids:
            raise ResourceNotFound()
        actual_rows = list(_actual_usage_rows(ctx.lab_id).filter(pk__in=ids).order_by("pk").values_list(
            "pk", "reservation__membership__user_id", "started_at",
        ))
        actual_ids = {pk for pk, _, _ in actual_rows}
        for pk, ended_at, status, marker_id in usage_states:
            if pk not in actual_ids and (ended_at is None or status == Reservation.Status.IN_USE or marker_id is not None):
                raise ServiceUnavailable()
        if any(occurred_at < started_at for _, _, started_at in actual_rows):
            raise InvalidInput()
        if not actual_rows:
            return []

        leaders = get_effective_leader_user_ids(ctx.lab_id)
        return [
            pk for pk, owner, _ in actual_rows
            if _record_anomaly_with_events(
                ctx=ctx, usage_id=pk, owner_id=owner, occurred_at=occurred_at,
                leader_ids=leaders, anomaly_type=anomaly_type,
            )
        ]


def process_due_usages(*, lab_id: int, usage_ids) -> list[int]:
    """Own the SYSTEM/LAB transaction for one bounded, explicitly scoped batch."""
    _validate_id(lab_id)
    if not isinstance(usage_ids, (list, tuple, set, frozenset)) or len(usage_ids) > MAX_USAGE_EXPIRY_BATCH:
        raise InvalidInput()
    for pk in usage_ids:
        _validate_id(pk)
    if not usage_ids:
        return []

    with business_transaction(lab_ids=[lab_id]):
        rows = _unreported_overdue_usages(lab_id)
        fields = ("pk", "reservation__membership__user_id", "reservation_id", "activeusage__pk")
        planned = list(rows.filter(pk__in=set(usage_ids)).values_list(*fields))
        if not planned:
            return []
        leaders = get_effective_leader_user_ids(lab_id)
        lock_users(user_ids=(*leaders, *(owner for _, owner, _, _ in planned)))

        reservation_ids = {pk for _, _, pk, _ in planned}
        list(_reservations_in_lab(lab_id).filter(pk__in=reservation_ids).select_for_update(of=("self",))
             .order_by("pk").values_list("pk", flat=True))
        usage_pks = {pk for pk, _, _, _ in planned}
        locked = rows.filter(pk__in=usage_pks).select_for_update(of=("self",)).order_by("pk")
        list(locked.values_list("pk", flat=True))
        marker_ids = {pk for _, _, _, pk in planned}
        list(ActiveUsage.objects.filter(pk__in=marker_ids).select_for_update(of=("self",))
             .order_by("pk").values_list("pk", flat=True))

        now = timezone.now()
        if set(rows.filter(pk__in=usage_pks).values_list(*fields)) != set(planned):
            raise ServiceUnavailable()
        if get_effective_leader_user_ids(lab_id) != leaders:
            raise ServiceUnavailable()
        ctx = system_context(now=now, scope=Scope.LAB, lab_id=lab_id, event_key="usage_due")
        changed = []
        due = rows.filter(pk__in=usage_pks, reservation__end_at__lte=now).order_by("pk")
        for pk, owner, cutoff in due.values_list("pk", "reservation__membership__user_id", "reservation__end_at"):
            if record_usage_overdue_with_events(
                ctx=ctx, usage_id=pk, owner_id=owner, cutoff=cutoff, leader_ids=leaders,
            ):
                changed.append(pk)
        return changed
