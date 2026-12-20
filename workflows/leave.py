"""LEAVE foreground operations and explicit SYSTEM batches."""
from contextlib import suppress
from dataclasses import replace

from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import (
    AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput, PostCommitError,
    ServiceUnavailable, StateConflict,
)
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from leave import lifecycle, services
from leave.models import LeaveRequest, LeaveReservationCancellation
from org.permissions import require_lab_member
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import list_unstarted_reservation_ids
from reservation.validation import START_GRACE_PERIOD
from usage.models import ActiveUsage

from .leave_events import expire_leaves, leave_event, reservation_events


class _RefusedAfterCommit(PostCommitError):
    """The outer transaction committed, but the user's savepoint did not."""

    def __init__(self, *, has_expiry):
        super().__init__()
        outcome = "独立到期处理已提交，但后续处理失败。" if has_expiry else "后续处理失败。"
        self.safe_message = f"本次请假操作已被拒绝。{outcome}请查询当前状态。"
        self.args = (self.safe_message,)


def _system(lab_id, now):
    return system_context(now=now, scope=Scope.LAB, lab_id=lab_id, event_key="leave_due")


def process_due_leaves(*, lab_id, leave_ids):
    """Internal scheduler entry. Candidate time never supplies the write decision."""
    services._id(lab_id)
    if not isinstance(leave_ids, (list, tuple, set, frozenset)):
        raise InvalidInput()
    ids = {services._id(pk) for pk in leave_ids}
    with business_transaction(lab_ids=[lab_id]):
        rows = LeaveRequest.objects.filter(membership__lab_id=lab_id, pk__in=ids)
        locked = lock_users(user_ids=list(rows.values_list("membership__user_id", flat=True)))
        snapshot = {}
        for pk, status, owner in rows.select_for_update().order_by("pk").values_list(
            "pk", "status", "membership__user_id",
        ):
            if owner not in locked:
                raise StateConflict()
            snapshot[pk] = status
        return expire_leaves(_system(lab_id, timezone.now()), snapshot)


class _RelatedRows:
    """Plan locks without making a decision about the caller or disclosing a target."""

    def __init__(self, action, fields):
        self.action = action
        self.fields = fields
        self.reservations = {}
        self.has_expiry = False
        self.interval = None

    def lock(self, member, row):
        self.leaves = {}
        self.deadlines = set()
        rows = LeaveRequest.objects.select_for_update().filter(
            membership=member, status__in=("PENDING", "APPROVED"),
        ).order_by("pk")
        for pk, status, start, end in rows.values_list("pk", "status", "start_at", "effective_end_at"):
            self.leaves[pk] = status
            self.deadlines.add(start if status == "PENDING" else end)
        if self.action not in (Action.LEAVE_SUBMITTED, Action.LEAVE_APPROVED):
            return
        if row:
            if row.status != LeaveRequest.Status.PENDING:
                return
            start, end = row.start_at, row.end_at
        else:
            if member.role != "LEADER":
                return
            try:
                start = services._minute(self.fields["start_at"])
                end = services._minute(self.fields["end_at"])
            except InvalidInput:
                return  # Report field errors only after authorization.
        if start >= end:
            return
        self.interval = dict(lab_id=member.lab_id, membership_id=member.pk, start_at=start, end_at=end)
        ids = list_unstarted_reservation_ids(**self.interval)
        rows = Reservation.objects.select_for_update().filter(pk__in=ids, membership=member)
        for pk, status, start in rows.order_by("pk").values_list("pk", "status", "start_at"):
            self.reservations[pk] = status
            # These are wake-up times only. RES decides what actually expires.
            self.deadlines.add(start if status == Reservation.Status.PENDING else start + START_GRACE_PERIOD)
        list(ReservationSlot.objects.select_for_update().filter(
            reservation_id__in=ids,
        ).order_by("pk").values_list("pk", flat=True))
        list(ActiveUsage.objects.select_for_update().filter(
            usage__reservation__membership_id=member.pk,
        ).order_by("pk").values_list("pk", flat=True))

    def expire(self, op, approving):
        system = _system(op.member.lab_id, op.now)
        changed = expire_leaves(system, self.leaves)
        for pk in changed:
            self.has_expiry = True
            del self.leaves[pk]
        if op.row and op.row.pk in changed:
            op.row.refresh_from_db()
        if approving and self.interval:
            if set(list_unstarted_reservation_ids(**self.interval)) != self.reservations.keys():
                raise StateConflict()
            expired = reservation_events(system, op.member, self.reservations, expire=True)
            for pk in expired:
                self.has_expiry = True
                del self.reservations[pk]

    def decision_snapshot(self, op, approving):
        # Each extra SYSTEM pass crosses at least one distinct locked deadline.
        # A backwards clock cannot safely establish a later decision time.
        for _ in range(len(self.deadlines) + 1):
            self.expire(op, approving)
            now = timezone.now()
            if now < op.now:
                raise ServiceUnavailable()
            previous = op.now
            op = replace(op, now=now)
            if not any(previous < deadline <= now for deadline in self.deadlines):
                return op
        raise ServiceUnavailable()

    def cancel(self, ctx, member, row):
        if self.interval is None or (row.start_at, row.end_at) != (
            self.interval["start_at"], self.interval["end_at"],
        ):
            raise StateConflict()
        ids = list_unstarted_reservation_ids(**self.interval)
        if set(ids) != self.reservations.keys():
            raise StateConflict()
        before = {pk: self.reservations[pk] for pk in ids}
        changed = reservation_events(ctx, member, before, expire=False)
        LeaveReservationCancellation.objects.bulk_create(
            [LeaveReservationCancellation(leave=row, reservation_id=pk) for pk in changed]
        )
        row.cancelled_reservation_count = len(changed)
        row.save(update_fields=["cancelled_reservation_count"])


def _decide(action, op, fields):
    if action in (Action.LEAVE_SUBMITTED, Action.LEAVE_AUTO_APPROVED):
        return services._submit_locked(
            op.member, op.now, auto=action == Action.LEAVE_AUTO_APPROVED, **fields,
        )
    if action == Action.LEAVE_APPROVED:
        return services._approve_locked(op)
    if action == Action.LEAVE_REJECTED:
        return services._reject_leave_locked(op.row, op.now, op.actor.user_id, **fields)
    if action == Action.LEAVE_WITHDRAWN:
        return services._withdraw_leave_locked(op.row, op.now)
    if action == Action.LEAVE_CANCELLED:
        return lifecycle._cancel_future_leave_locked(op.row, op.now)
    if action == Action.LEAVE_EARLY_ENDED:
        return services._end_leave_early_locked(op.row, op.now)
    raise InvalidInput()


def _unsuccessful(request, identity, action, target, error, *, required_write=False):
    # After the outer transaction only. A rejected decision can coexist with
    # committed SYSTEM facts. A failed submission has no durable target.
    with suppress(Exception):
        if identity is None or isinstance(error, AuthRequired):
            target = None
            identity = DeniedAuditContext(
                None, ActorRole.ANONYMOUS, Scope.PLATFORM, None,
                timezone.now(), request.request_id, request.source_ip,
            )
        denied = not required_write and isinstance(error, ExpectedBusinessError)
        failure = ("TRANSACTION_MANAGEMENT_ERROR" if isinstance(error, TransactionManagementError)
                   else "SERVICE_UNAVAILABLE")
        audit.record_denial(
            ctx=identity, action=action, result=Result.DENIED if denied else Result.FAILED,
            reason_code=error.code if denied else failure,
            target_type="LEAVE_REQUEST" if target else None, target_id=target,
        )


def _run(request, lab_id, action, leave_id=None, **fields):
    if not isinstance(request, RequestContext):
        raise InvalidInput()
    identity = target = receipt = refusal = None
    required_write = False

    def verified(user, now):
        nonlocal identity
        role = (ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN
                else ActorRole.BUSINESS_USER)
        identity = DeniedAuditContext(
            user.pk, role, Scope.PLATFORM, None, now, request.request_id, request.source_ip,
        )

    try:
        with business_transaction(lab_ids=[lab_id], request_id=request.request_id) as receipt:
            if action != Action.LEAVE_SUBMITTED:
                services._id(leave_id)
            related = _RelatedRows(action, fields)
            op = services._prepare_human(
                request, lab_id, leave_id=leave_id,
                review=action in (Action.LEAVE_APPROVED, Action.LEAVE_REJECTED),
                notify_leaders=action in (Action.LEAVE_SUBMITTED, Action.LEAVE_EARLY_ENDED),
                lock_related=related.lock, on_identity=verified,
            )
            role = ActorRole(op.actor.role)
            identity = replace(identity, actor_role=role, lab_id=lab_id, scope=Scope.LAB)
            target = leave_id
            if action == Action.LEAVE_SUBMITTED and services._sole(op.member):
                action = Action.LEAVE_AUTO_APPROVED
            approving = action in (Action.LEAVE_APPROVED, Action.LEAVE_AUTO_APPROVED)
            required_write = True
            op = related.decision_snapshot(op, approving)
            identity = replace(identity, now=op.now)
            ctx = OperationContext(
                request.actor_id, role, Scope.LAB, lab_id, op.now,
                request.request_id, action.value.lower(), request.source_ip,
            )
            old = op.row.status if op.row else None
            # Only a decision refusal is recoverable. Audit, notifications and
            # RES contract failures propagate even if they raise a business error.
            required_write = False
            try:
                with business_savepoint():
                    # All rows are still locked. Revalidate without another User lock pass.
                    actor = revalidate_session(request, now=op.now)
                    current = require_lab_member(actor.pk, lab_id)
                    if (current.pk, current.role) != (op.actor.pk, op.actor.role):
                        raise StateConflict()
                    row = _decide(action, op, fields)
                    required_write = True
                    if approving:
                        related.cancel(ctx, op.member, row)
                    leave_event(ctx, action, row, old, leaders=op.leaders)
                    refresh_locked_session(request, now=op.now)
            except ExpectedBusinessError as error:
                if required_write:
                    raise
                refusal = error
    except CommitOutcomeUnknown:
        raise
    except PostCommitError as error:
        if refusal is not None and receipt and receipt.outcome is TransactionOutcome.COMMITTED:
            raise _RefusedAfterCommit(has_expiry=related.has_expiry) from error
        raise
    except Exception as error:
        if ((receipt is None and not isinstance(error, TransactionManagementError))
                or (receipt and receipt.outcome is TransactionOutcome.ROLLED_BACK)):
            _unsuccessful(request, identity, action, target, error, required_write=required_write)
        raise
    if refusal:
        _unsuccessful(request, identity, action, target, refusal)
        raise refusal
    return row


def submit_leave(*, request_ctx, lab_id, start_at, end_at, reason):
    return _run(request_ctx, lab_id, Action.LEAVE_SUBMITTED,
                start_at=start_at, end_at=end_at, reason=reason)


def approve_leave(*, request_ctx, lab_id, leave_id):
    return _run(request_ctx, lab_id, Action.LEAVE_APPROVED, leave_id)


def reject_leave(*, request_ctx, lab_id, leave_id, review_reason):
    return _run(request_ctx, lab_id, Action.LEAVE_REJECTED, leave_id, review_reason=review_reason)


def withdraw_leave(*, request_ctx, lab_id, leave_id):
    return _run(request_ctx, lab_id, Action.LEAVE_WITHDRAWN, leave_id)


def cancel_future_leave(*, request_ctx, lab_id, leave_id):
    return _run(request_ctx, lab_id, Action.LEAVE_CANCELLED, leave_id)


def end_leave_early(*, request_ctx, lab_id, leave_id):
    return _run(request_ctx, lab_id, Action.LEAVE_EARLY_ENDED, leave_id)
