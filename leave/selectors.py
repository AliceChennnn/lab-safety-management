from datetime import UTC, datetime

from django.db.models import Q
from django.utils.timezone import is_aware

from accounts.permissions import require_business_account
from common.context import RequestContext
from common.exceptions import InvalidInput

from .models import LeaveRequest


def _query_interval(
    membership_id: int,
    start_at: datetime,
    end_at: datetime,
    now: datetime,
    exclude_request_id: int | None = None,
) -> tuple[datetime, datetime, datetime]:
    ids = (membership_id,) if exclude_request_id is None else (membership_id, exclude_request_id)
    if any(type(value) is not int or not 0 < value < 2**63 for value in ids):
        raise InvalidInput()

    times = (start_at, end_at, now)
    try:
        if any(not isinstance(value, datetime) or not is_aware(value) for value in times):
            raise InvalidInput()
        # Compare instants, including repeated local times at a DST transition.
        start_at, end_at, now = (value.astimezone(UTC) for value in times)
    except (OverflowError, ValueError) as error:
        raise InvalidInput() from error
    if end_at <= start_at:
        raise InvalidInput()
    return max(start_at, now), end_at, now


def _approved_leave_after(start_at: datetime) -> Q:
    return Q(status=LeaveRequest.Status.APPROVED, effective_end_at__gt=start_at)


def has_approved_leave_conflict(
    *,
    membership_id: int,
    start_at: datetime,
    end_at: datetime,
    now: datetime,
) -> bool:
    """Check approved leave against the remaining portion of a reservation interval.

    The caller derives the membership from a verified business object and supplies
    its lock-time snapshot of now when making a write decision.
    """
    remaining_start_at, end_at, _ = _query_interval(membership_id, start_at, end_at, now)
    if end_at <= remaining_start_at:
        return False

    return LeaveRequest.objects.filter(
        _approved_leave_after(remaining_start_at),
        membership_id=membership_id,
        start_at__lt=end_at,
    ).exists()


def has_leave_request_conflict(
    *,
    membership_id: int,
    start_at: datetime,
    end_at: datetime,
    now: datetime,
    exclude_request_id: int | None = None,
) -> bool:
    """Check eligible pending and approved leave before submitting or approving leave.

    The optional exclusion comes from the current verified leave request.
    """
    remaining_start_at, end_at, now = _query_interval(
        membership_id, start_at, end_at, now, exclude_request_id
    )
    if end_at <= remaining_start_at:
        return False

    pending = Q(
        status=LeaveRequest.Status.PENDING,
        start_at__gt=now,
        end_at__gt=remaining_start_at,
    )
    requests = LeaveRequest.objects.filter(
        pending | _approved_leave_after(remaining_start_at),
        membership_id=membership_id,
        start_at__lt=end_at,
    )
    if exclude_request_id is not None:
        requests = requests.exclude(pk=exclude_request_id)
    return requests.exists()


def list_my_leave_history(*, ctx: RequestContext) -> list[dict]:
    """Own records across membership changes. Dates alone never imply approval."""
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    actor = require_business_account(ctx)
    return list(
        LeaveRequest.objects.filter(membership__user_id=actor.pk)
        .order_by("-created_at", "-pk")
        .values("id", "lab_name_snapshot", "start_at", "end_at", "effective_end_at",
                "status", "reason", "reviewed_at", "review_reason")
    )
