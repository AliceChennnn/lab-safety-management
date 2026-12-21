from datetime import UTC, datetime

from django.db.models import OuterRef, Q, Subquery
from django.utils.timezone import is_aware

from accounts.permissions import require_business_account
from common.context import RequestContext
from common.exceptions import InvalidInput, ResourceNotFound
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import list_my_labs
from reservation.models import Reservation
from reservation.selectors import rebookable_equipment

from .models import LeaveRequest, LeaveReservationCancellation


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


_HISTORY = (
    "id", "lab_name_snapshot", "start_at", "end_at", "effective_end_at",
    "status", "reason", "reviewed_at", "review_reason",
)


def list_my_leave_history(*, ctx: RequestContext) -> list[dict]:
    """Own records across membership changes. Dates alone never imply approval."""
    if not isinstance(ctx, RequestContext):
        raise InvalidInput()
    actor = require_business_account(ctx)
    return list(
        LeaveRequest.objects.filter(membership__user_id=actor.pk)
        .order_by("-created_at", "-pk")
        .values(*_HISTORY)
    )


def list_due_leave_ids(*, now, lab_id=None, after_id=0, limit=100) -> list[int]:
    """Read candidates only, including records with archived labs or ended memberships."""
    if (not isinstance(now, datetime) or not is_aware(now)
            or type(after_id) is not int or not 0 <= after_id < 2**63
            or type(limit) is not int or not 0 < limit < 2**63
            or (lab_id is not None and (type(lab_id) is not int or not 0 < lab_id < 2**63))):
        raise InvalidInput()
    rows = LeaveRequest.objects.filter(
        Q(status="PENDING", start_at__lte=now) | Q(status="APPROVED", effective_end_at__lte=now),
        pk__gt=after_id,
    )
    if lab_id is not None:
        rows = rows.filter(membership__lab_id=lab_id)
    return list(rows.order_by("pk").values_list("pk", flat=True)[:limit])


def _detail(rows, leave_id, *extra):
    if type(leave_id) is not int or not 0 < leave_id < 2**63:
        raise ResourceNotFound()
    try:
        return rows.values(*_HISTORY, *extra).get(pk=leave_id)
    except LeaveRequest.DoesNotExist:
        raise ResourceNotFound() from None


def history_detail(*, user_id, leave_id, lab_id=None):
    """Only for an authenticated business account. Optional scope binds a notification."""
    rows = LeaveRequest.objects.filter(membership__user_id=user_id)
    if lab_id is not None:
        rows = rows.filter(membership__lab_id=lab_id)
    return _detail(rows, leave_id, "membership_id", "membership__lab_id", "cancelled_reservation_count")


def _current(user_id, lab_id, review):
    if type(lab_id) is not int or not 0 < lab_id < 2**63:
        raise ResourceNotFound()
    if review:
        require_lab_leader(user_id, lab_id)
        return LeaveRequest.objects.filter(membership__lab_id=lab_id)
    member = require_lab_member(user_id, lab_id)
    return LeaveRequest.objects.filter(membership=member)


def pending_leaves(rows, *, now):
    return rows.filter(status=LeaveRequest.Status.PENDING, start_at__gt=now)


def pending_reviews(rows, *, user_id, now):
    return pending_leaves(rows, now=now).exclude(membership__user_id=user_id)


def list_current_leaves(*, user_id, lab_id, review=False, now):
    rows = _current(user_id, lab_id, review)
    fields = ["id", "start_at", "end_at", "status", "lab_name_snapshot"]
    if review:
        rows = pending_reviews(rows, user_id=user_id, now=now)
        fields.append("membership__user__username")
    return list(rows.order_by("start_at" if review else "-created_at", "pk").values(*fields))


def current_detail(*, user_id, lab_id, leave_id, review=False):
    rows = _current(user_id, lab_id, review)
    return _detail(rows, leave_id, "approval_method", "created_at",
                   "membership__user_id", "membership__user__username", "membership_id",
                   "membership__lab_id", "cancelled_reservation_count")


def approval_impact(row, *, user_id, review=False):
    """Present a previously authorized leave detail. History only exposes the owner's snapshots."""
    count = row["cancelled_reservation_count"]
    if count is None:
        was_approved = row["status"] in ("APPROVED", "COMPLETED") or (
            row["reviewed_at"] is not None and row["status"] in ("CANCELLED", "TERMINATED")
        )
        return {"unknown": True} if was_approved else None
    impact = {"count": count}
    if review or not count:
        return impact

    membership_id = row["membership_id"]
    lab_id = row["membership__lab_id"]
    records = Reservation.objects.filter(
        leavereservationcancellation__leave_id=row["id"], membership_id=membership_id,
        membership__user_id=user_id, status="CANCELLED", cancel_reason="LEAVE_APPROVED",
    )
    open_devices = rebookable_equipment(user_id=user_id, lab_id=lab_id, membership_id=membership_id)
    affected = list(records.order_by("start_at", "pk").values(
        "equipment_name_snapshot", "start_at", "end_at",
        rebook_equipment_id=Subquery(open_devices.filter(pk=OuterRef("equipment_id")).order_by().values("pk")[:1]),
    ))
    if len(affected) != count:
        return {"unknown": True}
    return {**impact, "reservations": affected}


def cancelling_leave_id(*, reservation_id, membership_id, user_id, lab_id):
    """For a reservation already bound to the viewer's current local membership."""
    return LeaveReservationCancellation.objects.filter(
        reservation_id=reservation_id, reservation__membership_id=membership_id,
        leave__membership__in=list_my_labs(user_id=user_id).filter(pk=membership_id, lab_id=lab_id).values("pk"),
    ).values_list("leave_id", flat=True).first()
