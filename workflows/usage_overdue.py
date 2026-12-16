"""Materialize overdue use and notify its actual user and effective local leaders."""
from dataclasses import replace

from django.utils import timezone

from audit import services as audit
from audit.models import AuditLog, Result
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ExpectedBusinessError, InvalidInput, ServiceUnavailable
from common.transactions import business_savepoint, business_transaction, lock_users
from notice import services as notice
from notice.models import Notification
from org.selectors import get_effective_leader_user_ids
from reservation.selectors import _reservations_in_lab
from usage.models import ActiveUsage, UsageAnomaly
from usage.selectors import MAX_USAGE_EXPIRY_BATCH, _unreported_overdue_usages, _validate_id
from usage.services import record_usage_anomaly_state


def _notify(ctx, anomaly, owner, leaders):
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
        or (log.actor_id, log.actor_role) != (None, ActorRole.SYSTEM)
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
            raise notice.NotificationContractError("Incomplete overdue notifications.")


def record_usage_overdue_with_events(*, ctx: OperationContext, usage_id, owner_id, cutoff, leader_ids) -> bool:
    return record_system_usage_anomaly_with_events(
        ctx=ctx, usage_id=usage_id, owner_id=owner_id, occurred_at=cutoff,
        leader_ids=leader_ids, anomaly_type=UsageAnomaly.Type.OVERDUE,
    )


def record_system_usage_anomaly_with_events(
    *, ctx: OperationContext, usage_id: int, owner_id: int, occurred_at, leader_ids, anomaly_type: UsageAnomaly.Type,
) -> bool:
    """Record a SYSTEM anomaly for the caller's already locked usage and recipients."""
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.SYSTEM:
        raise AccessDenied()
    if anomaly_type not in (UsageAnomaly.Type.OVERDUE, UsageAnomaly.Type.QUALIFICATION_LOST):
        raise InvalidInput()
    with business_savepoint():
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
        _notify(ctx, anomaly, owner_id, leader_ids)
        return True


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
