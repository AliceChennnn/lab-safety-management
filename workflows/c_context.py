"""Shared authorization and expiry coordination for the C write workflows."""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

from django.db import IntegrityError, InterfaceError, OperationalError
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit.models import AuditLog, Result
from audit.services import Action, record_denial, record_event
from common.context import DeniedAuditContext, OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput,
    PostCommitError, ResourceNotFound, ServiceUnavailable,
)
from common.transactions import TransactionOutcome, attach_rollback_receipt, business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice.models import Notification
from notice.services import NotificationContractError, create_notification
from org.models import Lab, LabMembership
from org.permissions import require_lab_member
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from reservation.services import expire_reservations
from usage.models import ActiveUsage, UsageRecord


logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AuditAttempt:
    action: Action
    target_type: str | None = None
    target_id: int | None = None


@dataclass(frozen=True)
class LockPlan:
    user_ids: tuple[int, ...] = ()
    equipment_ids: tuple[int, ...] = ()
    reservation_ids: tuple[int, ...] = ()
    usage_ids: tuple[int, ...] = ()
    fault_ids: tuple[int, ...] = ()
    qualification_ids: tuple[int, ...] = ()


_planned_users = ContextVar("c_workflow_planned_users", default=None)
_DEPENDENCY_FAILURES = (IntegrityError, InterfaceError, OperationalError, ServiceUnavailable, NotificationContractError)


def valid_id(value: int) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()
    return value


def require_planned_users(*user_ids: int) -> None:
    locked = _planned_users.get()
    if locked is None or not locked.issuperset(user_ids):
        raise ServiceUnavailable()


def _lock_rows(rows):
    list(rows.select_for_update(of=("self",)).order_by("pk").values_list("pk", flat=True))


def _lock_lab_rows(lab_id, plan, user_ids):
    _lock_rows(Lab.objects.filter(pk=lab_id))
    _lock_rows(LabMembership.objects.filter(lab_id=lab_id, user_id__in=user_ids, active_marker=1))

    equipment = Equipment.objects.filter(pk__in=plan.equipment_ids, lab_id=lab_id, category__lab_id=lab_id)
    _lock_rows(EquipmentCategory.objects.filter(pk__in=equipment.values("category_id"), lab_id=lab_id))
    if plan.qualification_ids:
        _lock_rows(Qualification.objects.filter(
            pk__in=plan.qualification_ids, membership__lab_id=lab_id, category__lab_id=lab_id,
        ))
    _lock_rows(equipment)
    reservations = Reservation.objects.filter(membership__lab_id=lab_id, equipment__lab_id=lab_id)
    _lock_rows(reservations.filter(pk__in=plan.reservation_ids))
    if plan.qualification_ids:
        _lock_rows(ReservationSlot.objects.filter(reservation__in=reservations.filter(pk__in=plan.reservation_ids)))
    _lock_rows(UsageRecord.objects.filter(pk__in=plan.usage_ids, reservation__in=reservations))
    _lock_rows(ActiveUsage.objects.filter(equipment__in=equipment))
    if plan.fault_ids:
        _lock_rows(FaultReport.objects.filter(
            pk__in=plan.fault_ids, equipment__in=equipment, reporter__lab_id=lab_id,
        ))
    _lock_rows(ActiveFault.objects.filter(equipment__in=equipment))


def _record_refusal(request_ctx, actor, action, result, reason_code, *, target_type=None, target_id=None):
    if actor is None:
        actor_id, role = None, ActorRole.ANONYMOUS
    else:
        actor_id = actor.pk
        role = ActorRole.PLATFORM_ADMIN if actor.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
    try:
        context = DeniedAuditContext(
            actor_id, role, Scope.PLATFORM, None, timezone.now(), request_ctx.request_id, request_ctx.source_ip,
        )
        fields = {} if target_id is None else {"target_type": target_type, "target_id": target_id}
        record_denial(ctx=context, action=action, result=result, reason_code=reason_code, **fields)
    except Exception:
        # An unavailable audit write or a yet-unregistered action must not hide the original result.
        logger.warning("C_INDEPENDENT_AUDIT_FAILED action=%s result=%s request_id=%s",
                       action, result, request_ctx.request_id)


def _record_operation_error(request_ctx, actor, attempt, receipt, error):
    if receipt is None:
        return
    outcome = receipt.outcome
    if isinstance(error, ExpectedBusinessError):
        if outcome not in (TransactionOutcome.COMMITTED, TransactionOutcome.ROLLED_BACK):
            return
        if isinstance(error, (AuthRequired, AccessDenied)):
            if isinstance(error, AuthRequired):
                actor = None
            _record_refusal(request_ctx, actor, Action.PROTECTED_ACCESS, Result.DENIED, error.code)
        elif attempt is not None and actor is not None:
            _record_refusal(
                request_ctx, actor, attempt.action, Result.DENIED, error.code,
                target_type=attempt.target_type, target_id=attempt.target_id,
            )
        return
    if attempt is None or actor is None or outcome is not TransactionOutcome.ROLLED_BACK:
        return
    if isinstance(error, TransactionManagementError):
        reason = "TRANSACTION_MANAGEMENT_ERROR"
    elif isinstance(error, _DEPENDENCY_FAILURES):
        reason = "SERVICE_UNAVAILABLE"
    else:
        return
    _record_refusal(
        request_ctx, actor, attempt.action, Result.FAILED, reason,
        target_type=attempt.target_type, target_id=attempt.target_id,
    )


def require_audit_actions(*actions: str) -> None:
    supported = {action.value for action in Action}
    if not supported.issuperset(actions):
        raise ServiceUnavailable()


@contextmanager
def lab_operation(*, request_ctx: RequestContext, lab_id: int, plan=None, attempt: AuditAttempt | None = None):
    """Own the transaction. Callers preflight, synchronize due facts, then write in a savepoint."""
    valid_id(lab_id)
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    receipt = actor = refusal = None
    try:
        with business_transaction(lab_ids=(lab_id,), request_id=request_ctx.request_id) as receipt:
            lock_plan = LockPlan() if plan is None else plan(request_ctx.actor_id)
            try:
                users = lock_users(user_ids=(request_ctx.actor_id, *lock_plan.user_ids))
            except ResourceNotFound:
                if not User.objects.filter(pk=request_ctx.actor_id).exists():
                    raise AuthRequired() from None
                raise ServiceUnavailable() from None
            lock_session(request_ctx)
            _lock_lab_rows(lab_id, lock_plan, tuple(users))
            now = timezone.now()
            actor = revalidate_session(request_ctx, now=now)
            if actor.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            membership = require_lab_member(actor.pk, lab_id)
            ctx = OperationContext(
                actor.pk, ActorRole(membership.role), Scope.LAB, lab_id, now,
                request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip,
            )
            token = _planned_users.set(frozenset(users))
            try:
                try:
                    yield ctx
                except ExpectedBusinessError as error:
                    # User mutations have already rolled back in the caller's savepoint.
                    refusal = error
                if refusal is None:
                    refresh_locked_session(request_ctx, now=now)
            finally:
                _planned_users.reset(token)
        if refusal is not None:
            raise refusal
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        if isinstance(error, (ExpectedBusinessError, TransactionManagementError, *_DEPENDENCY_FAILURES)):
            _record_operation_error(request_ctx, actor, attempt, receipt, error)
        attach_rollback_receipt(error, receipt=receipt, request_id=request_ctx.request_id)
        raise


def expire_in_scope(*, ctx: OperationContext, reservation_ids) -> list[int]:
    """Materialize and record expiry outside the user's rejectable savepoint."""
    ids = set(reservation_ids)
    rows = {
        pk: (status, user_id) for pk, status, user_id in Reservation.objects.filter(
            pk__in=ids, membership__lab_id=ctx.lab_id,
            equipment__lab_id=ctx.lab_id, equipment__category__lab_id=ctx.lab_id,
            status__in=(Reservation.Status.PENDING, Reservation.Status.APPROVED),
        ).values_list("pk", "status", "membership__user_id")
    }
    if not rows:
        return []
    require_planned_users(*(user_id for _, user_id in rows.values()))
    system = system_context(
        now=ctx.now, scope=Scope.LAB, lab_id=ctx.lab_id, event_key=ctx.event_key,
    )
    try:
        actual = expire_reservations(now=ctx.now, reservation_ids=rows.keys() & ids, ctx=system)
        for reservation_id in actual:
            status, recipient_id = rows[reservation_id]
            _record_expiry_effects(system, reservation_id, recipient_id, status)
    except ExpectedBusinessError as error:
        # A failed SYSTEM pre-pass is a failed outer operation.
        raise ServiceUnavailable() from error
    return actual


def _record_expiry_effects(system, reservation_id, recipient_id, status):
    event = replace(system, event_key=f"reservation:{reservation_id}:1:expired")
    action = Action.RESERVATION_EXPIRED
    before = {"status": status}
    after = {"status": Reservation.Status.EXPIRED}
    audit = record_event(
        ctx=event, action=action, result=Result.SUCCESS, target_type="RESERVATION",
        target_id=reservation_id, before_data=before, after_data=after,
    )
    if (
        not isinstance(audit, AuditLog) or audit.pk is None
        or (audit.action, audit.result, audit.scope, audit.lab_id) != (action, Result.SUCCESS, Scope.LAB, event.lab_id)
        or (audit.actor_id, audit.actor_role) != (None, ActorRole.SYSTEM)
        or (audit.target_type, audit.target_id) != ("RESERVATION", reservation_id)
        or (audit.before_data, audit.after_data) != (before, after)
    ):
        raise ServiceUnavailable()

    notification = create_notification(
        recipient_id=recipient_id, event_type=action.value, event_key=event.event_key,
        data={}, ctx=event, target_type="RESERVATION", target_id=reservation_id,
    )
    if (
        not isinstance(notification, Notification) or notification.pk is None
        or (notification.recipient_id, notification.lab_id) != (recipient_id, event.lab_id)
        or (notification.target_type, notification.target_id) != ("RESERVATION", reservation_id)
        or (notification.event_type, notification.event_key) != (action.value, event.event_key)
    ):
        raise ServiceUnavailable()
