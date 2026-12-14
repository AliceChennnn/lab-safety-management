from datetime import UTC, datetime

from django.utils.timezone import is_aware

from common.context import OperationContext
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from reservation.models import Reservation

from .models import ActiveUsage, UsageAnomaly, UsageRecord


def record_usage_anomaly_state(
    *, usage_id: int, anomaly_type: UsageAnomaly.Type, occurred_at: datetime, ctx: OperationContext
) -> tuple[UsageAnomaly, bool]:
    """Persist an anomaly for a locked, authorized workflow without releasing occupancy.

    The workflow authorizes the actor and event before calling, processes due events,
    and writes required notifications and audit in its outer transaction.
    """
    if (
        type(usage_id) is not int
        or not 0 < usage_id < 2**63
        or not isinstance(ctx, OperationContext)
        or ctx.scope is not Scope.LAB
        or not isinstance(occurred_at, datetime)
        or not is_aware(occurred_at)
    ):
        raise InvalidInput()
    try:
        anomaly_type = UsageAnomaly.Type(anomaly_type)
        occurred_at = occurred_at.astimezone(UTC)
        detected_at = ctx.now.astimezone(UTC)
    except (TypeError, ValueError, OverflowError) as error:
        raise InvalidInput() from error
    if occurred_at > detected_at:
        raise InvalidInput()

    with business_savepoint():
        try:
            usage = UsageRecord.objects.select_related("reservation").get(
                pk=usage_id,
                reservation__membership__lab_id=ctx.lab_id,
                reservation__equipment__lab_id=ctx.lab_id,
            )
        except UsageRecord.DoesNotExist:
            raise ResourceNotFound() from None

        if usage.ended_at is not None:
            raise StateConflict("实际使用已结束。")
        reservation = usage.reservation
        if (
            reservation.status != Reservation.Status.IN_USE
            or not ActiveUsage.objects.filter(usage=usage, equipment_id=reservation.equipment_id).exists()
        ):
            raise ServiceUnavailable()
        cutoff = reservation.end_at
        if occurred_at < usage.started_at or (
            anomaly_type == UsageAnomaly.Type.OVERDUE and occurred_at != cutoff
        ):
            raise InvalidInput()

        anomaly, created = UsageAnomaly.objects.get_or_create(
            usage=usage,
            anomaly_type=anomaly_type,
            defaults={"occurred_at": occurred_at, "detected_at": detected_at},
        )
        if usage.authorization_ended_at is None:
            # The scheduled cutoff is effective even when a later event is detected first.
            if cutoff <= anomaly.occurred_at:
                usage.authorization_ended_at = cutoff
                usage.authorization_end_reason = UsageAnomaly.Type.OVERDUE
            else:
                usage.authorization_ended_at = anomaly.occurred_at
                usage.authorization_end_reason = anomaly.anomaly_type
            usage.save(update_fields=["authorization_ended_at", "authorization_end_reason"])
        return anomaly, created
