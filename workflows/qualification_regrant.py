"""B03 qualification revocation and re-grant workflows.

Each public entry owns one public transaction and lock plan: User locks are
planned and acquired before Session and business rows, the decision time is
sampled only after all necessary locks, and natural expiry is materialized
inside that locked transaction before the rejectable user business savepoint.
"""
from contextlib import suppress
from dataclasses import replace

from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput,
    PostCommitError, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import (
    TransactionOutcome, business_savepoint, business_transaction, lock_users,
)
from equipment.models import EquipmentCategory
from notice import services as notice
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader
from org.selectors import get_effective_leader_user_ids
from qualification import revocation, services
from qualification.models import Qualification
from qualification.selectors import is_qualification_requirement_satisfied, require_qualification_for_interval
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import list_unstarted_reservation_details
from reservation.services import cancel_unstarted_reservations
from reservation.validation import START_GRACE_PERIOD
from usage.models import UsageAnomaly
from usage.selectors import list_actual_usage_details
from workflows.qualification_expiry import expire_qualifications_with_events
from workflows.reservation_expiry import expire_reservations_with_events
from workflows.usage_overdue import mark_usage_anomalies_with_events


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _all_pages(fetch):
    rows, after = [], 0
    while True:
        page = fetch(after_id=after, limit=100)
        if not page:
            return rows
        rows.extend(page)
        if len(page) < 100:
            return rows
        after = page[-1]["id"]


def _denied_identity(request_ctx, user, now):
    role = ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
    return DeniedAuditContext(
        user.pk, role, Scope.PLATFORM, None, now, request_ctx.request_id, request_ctx.source_ip,
    )


def _unsuccessful(request_ctx, identity, action, error):
    if identity is None or isinstance(error, AuthRequired):
        identity = DeniedAuditContext(
            None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, timezone.now(),
            request_ctx.request_id, request_ctx.source_ip,
        )
    if isinstance(error, ExpectedBusinessError):
        result, reason = Result.DENIED, error.code
    elif isinstance(error, TransactionManagementError):
        result, reason = Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR"
    else:
        result, reason = Result.FAILED, "SERVICE_UNAVAILABLE"
    audit.record_denial(ctx=identity, action=action, result=result, reason_code=reason)


def _record_failure(request_ctx, identity, action, error, receipt):
    if isinstance(error, (CommitOutcomeUnknown, PostCommitError)):
        return
    if receipt is not None and receipt.outcome is not TransactionOutcome.ROLLED_BACK:
        return
    if receipt is None and isinstance(error, TransactionManagementError):
        return
    with suppress(Exception):
        _unsuccessful(request_ctx, identity, action, error)


def _plan_users(request_ctx, lab_id, *, qualification_id=None, membership_id=None):
    users = set(get_effective_leader_user_ids(lab_id))
    users.add(request_ctx.actor_id)
    if qualification_id is not None:
        owner_id = Qualification.objects.filter(
            pk=qualification_id, membership__lab_id=lab_id, category__lab_id=lab_id,
        ).values_list("membership__user_id", flat=True).first()
    else:
        owner_id = LabMembership.objects.filter(
            pk=membership_id, lab_id=lab_id,
        ).values_list("user_id", flat=True).first()
    if owner_id is not None:
        users.add(owner_id)
    return users


def _lock_scope(request_ctx, lab_id, *, qualification_id=None, membership_id=None, category_id=None):
    if not _valid_id(lab_id):
        raise InvalidInput()
    for value in (qualification_id, membership_id, category_id):
        if value is not None and not _valid_id(value):
            raise InvalidInput()
    planned = _plan_users(request_ctx, lab_id, qualification_id=qualification_id, membership_id=membership_id)
    lock_users(user_ids=planned)
    lock_session(request_ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    list(LabMembership.objects.select_for_update().filter(lab_id=lab_id)
         .order_by("pk").values_list("pk", flat=True))
    if not set(get_effective_leader_user_ids(lab_id)).issubset(planned):
        # A leader appeared after planning; never take a User lock after business locks.
        raise StateConflict("负责人锁计划已变化，请重试。")
    return planned


def _pre_expire_qualifications(lab_id, membership_id, *, now):
    """Materialize due qualifications inside the final locked transaction."""
    after = 0
    while True:
        due = list(Qualification.objects.filter(
            membership__lab_id=lab_id, category__lab_id=lab_id, membership_id=membership_id,
            status=Qualification.Status.ACTIVE, expires_at__isnull=False,
            expires_at__lte=now, pk__gt=after,
        ).order_by("pk").values_list("pk", flat=True)[:100])
        if not due:
            return
        ctx = system_context(
            now=now, scope=Scope.LAB, lab_id=lab_id,
            event_key="qualification_regrant:qualification_expiry",
        )
        expire_qualifications_with_events(ctx=ctx, qualification_ids=due)
        after = due[-1]
        if len(due) < 100:
            return


def _notify(ctx, action, target_type, pk, owner_id, key, before, after, reason_code=""):
    audit.record_event(ctx=ctx, action=action, target_type=target_type, target_id=pk,
                       result=Result.SUCCESS, before_data=before, after_data=after,
                       reason_code=reason_code)
    notice.create_notification(ctx=replace(ctx, event_key=key), event_type=action.value,
                               recipient_id=owner_id, event_key=key, target_type=target_type,
                               target_id=pk, data={})


def _pre_expire_reservations(*, lab_id, membership_id, category_id, now, event_key):
    """Materialize due reservations in the caller's locked outer transaction before its savepoint."""
    rows = _all_pages(lambda **kw: list_unstarted_reservation_details(
        lab_id=lab_id, membership_id=membership_id, category_id=category_id, **kw))
    ids = [row["id"] for row in rows]
    if not ids:
        return []
    locked = list(Reservation.objects.select_for_update(of=("self",)).filter(
        pk__in=ids, membership__lab_id=lab_id, equipment__lab_id=lab_id, equipment__category__lab_id=lab_id,
        status__in=(Reservation.Status.PENDING, Reservation.Status.APPROVED),
    ).order_by("pk").values_list("pk", flat=True))
    list(ReservationSlot.objects.select_for_update(of=("self",)).filter(
        reservation_id__in=locked,
    ).order_by("pk").values_list("pk", flat=True))
    by_id = {row["id"]: row for row in rows}
    due_ids = [
        pk for pk in locked
        if (by_id[pk]["status"] == Reservation.Status.PENDING and by_id[pk]["start_at"] <= now)
        or (by_id[pk]["status"] == Reservation.Status.APPROVED
            and by_id[pk]["start_at"] + START_GRACE_PERIOD <= now)
    ]
    if len(set(ids)) != len(ids):
        raise ServiceUnavailable()
    system = system_context(now=now, scope=Scope.LAB, lab_id=lab_id, event_key=event_key)
    changed = []
    for offset in range(0, len(due_ids), 100):
        changed.extend(expire_reservations_with_events(
            ctx=system, reservation_ids=due_ids[offset:offset + 100],
        ))
    return changed


def _cancel_unstarted(ctx, membership_id, category_id, owner_id, reason):
    rows = _all_pages(lambda **kw: list_unstarted_reservation_details(
        lab_id=ctx.lab_id, membership_id=membership_id, category_id=category_id, **kw))
    if not rows:
        return
    ids = [row["id"] for row in rows]
    for offset in range(0, len(ids), 100):
        chunk = ids[offset:offset + 100]
        cancelled = cancel_unstarted_reservations(reservation_ids=chunk, reason_code=reason, ctx=ctx)
        if cancelled != chunk:
            raise ServiceUnavailable()
    for row in rows:
        _notify(ctx, audit.Action.RESERVATION_CANCELLED, "RESERVATION", row["id"], owner_id,
                f"reservation:{row['id']}:1:cancelled", {"status": row["status"]},
                {"status": "CANCELLED"}, reason_code=reason)


def _mark_usage(ctx, membership_id, category_id, owner_id):
    rows = _all_pages(lambda **kw: list_actual_usage_details(
        lab_id=ctx.lab_id, membership_id=membership_id, category_id=category_id, **kw))
    ids = [row["id"] for row in rows if not is_qualification_requirement_satisfied(
        membership_id=membership_id, equipment_id=row["equipment_id"], now=ctx.now)]
    for offset in range(0, len(ids), 100):
        mark_usage_anomalies_with_events(
            ctx=ctx, usage_ids=ids[offset:offset + 100],
            anomaly_type=UsageAnomaly.Type.QUALIFICATION_LOST,
        )


def revoke_qualification(*, request_ctx, lab_id, qualification_id):
    """Formally revoke one ACTIVE qualification with independent expiry first."""
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    receipt = identity = None
    refusal = result = None
    action = Action.QUALIFICATION_REVOKED
    try:
        with business_transaction(request_id=request_ctx.request_id) as tx_receipt:
            receipt = tx_receipt
            planned = _lock_scope(request_ctx, lab_id, qualification_id=qualification_id)
            now = timezone.now()
            user = revalidate_session(request_ctx, now=now)
            identity = _denied_identity(request_ctx, user, now)
            if user.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            require_lab_leader(user.pk, lab_id)
            row = Qualification.objects.select_for_update().filter(
                pk=qualification_id, membership__lab_id=lab_id, category__lab_id=lab_id,
            ).select_related("membership").first()
            if row is None:
                raise ResourceNotFound()
            if row.membership.user_id not in planned:
                raise StateConflict("目标账号锁计划已变化，请重试。")
            membership_id, category_id, owner_id = row.membership_id, row.category_id, row.membership.user_id
            _pre_expire_qualifications(lab_id, membership_id, now=now)
            require_lab_leader(user.pk, lab_id)
            ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                                   request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
            _pre_expire_reservations(
                lab_id=lab_id, membership_id=membership_id, category_id=category_id,
                now=now, event_key="qualification_regrant:reservation_expiry",
            )
            try:
                with business_savepoint():
                    refresh_locked_session(request_ctx, now=now)
                    if row.status == Qualification.Status.EXPIRED and row.invalidated_reason == "EXPIRED":
                        raise StateConflict("资格已自然到期，不能记为主动撤销。")
                    result = revocation.revoke_qualification(ctx=ctx, qualification_id=qualification_id)
                    if result.changed:
                        if result.status != Qualification.Status.REVOKED:
                            raise StateConflict("资格撤销状态异常。")
                        _notify(ctx, audit.Action.QUALIFICATION_REVOKED, "QUALIFICATION", row.pk, owner_id,
                                f"qualification:{row.pk}:2:revoked", {"status": "ACTIVE"},
                                {"status": "REVOKED", "invalidated_reason": "REVOKED"})
                        _cancel_unstarted(ctx, membership_id, category_id, owner_id, "QUALIFICATION_REVOKED")
                        _mark_usage(ctx, membership_id, category_id, owner_id)
                    elif result.status != Qualification.Status.REVOKED:
                        raise StateConflict("仅有效资格可以主动撤销。")
                    refresh_locked_session(request_ctx, now=now)
                    return result
            except ExpectedBusinessError as error:
                refusal = error
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        _record_failure(request_ctx, identity, action, error, receipt)
        raise
    if refusal is not None:
        with suppress(Exception):
            _unsuccessful(request_ctx, identity, action, refusal)
        raise refusal
    return result


def regrant_qualification(*, request_ctx, lab_id, beneficiary_membership_id, category_id,
                          trainer, training_date, training_evidence, expected_current_id,
                          expected_training_version, expires_at=None):
    """Formally re-grant preserving history and re-evaluating reservations/usage."""
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    receipt = identity = None
    refusal = result = None
    action = Action.QUALIFICATION_GRANTED
    try:
        with business_transaction(request_id=request_ctx.request_id) as tx_receipt:
            receipt = tx_receipt
            planned = _lock_scope(
                request_ctx, lab_id, membership_id=beneficiary_membership_id, category_id=category_id,
            )
            now = timezone.now()
            user = revalidate_session(request_ctx, now=now)
            identity = _denied_identity(request_ctx, user, now)
            if user.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            require_lab_leader(user.pk, lab_id)
            member = LabMembership.objects.select_for_update().filter(
                pk=beneficiary_membership_id, lab_id=lab_id,
                status=LabMembership.Status.ACTIVE, active_marker=1,
            ).first()
            if member is None:
                raise ResourceNotFound()
            if member.user_id not in planned:
                raise StateConflict("目标账号锁计划已变化，请重试。")
            category = EquipmentCategory.objects.select_for_update().filter(
                pk=category_id, lab_id=lab_id,
            ).first()
            if category is None:
                raise ResourceNotFound()
            membership_id, owner_id = member.pk, member.user_id
            _pre_expire_qualifications(lab_id, membership_id, now=now)
            require_lab_leader(user.pk, lab_id)
            ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                                   request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
            _pre_expire_reservations(
                lab_id=lab_id, membership_id=membership_id, category_id=category_id,
                now=now, event_key="qualification_regrant:reservation_expiry",
            )
            try:
                with business_savepoint():
                    current_id = Qualification.objects.select_for_update(of=("self",)).filter(
                        membership_id=membership_id, category_id=category_id, status="ACTIVE", active_marker=1,
                    ).values_list("pk", flat=True).first()
                    if current_id != expected_current_id or category.training_version != expected_training_version:
                        raise StateConflict("资格或培训版本已变化，请刷新后确认。")
                    refresh_locked_session(request_ctx, now=now)
                    result = services.regrant_qualification(
                        ctx=ctx, beneficiary_membership_id=membership_id, category_id=category_id,
                        trainer=trainer, training_date=training_date, training_evidence=training_evidence,
                        expires_at=expires_at,
                    )
                    row = result.qualification
                    if row.status != Qualification.Status.ACTIVE or row.active_marker != 1:
                        raise StateConflict("重授未产生新的有效资格。")
                    _notify(ctx, audit.Action.QUALIFICATION_GRANTED, "QUALIFICATION", row.pk, owner_id,
                            f"qualification:{row.pk}:1:granted", None, {"status": "ACTIVE"})
                    rows = _all_pages(lambda **kw: list_unstarted_reservation_details(
                        lab_id=lab_id, membership_id=membership_id, category_id=category_id, **kw))
                    expired_rows = rows
                    ids = []
                    for item in expired_rows:
                        try:
                            require_qualification_for_interval(
                                membership_id=membership_id, equipment_id=item["equipment_id"],
                                start_at=item["start_at"], end_at=item["end_at"], now=ctx.now,
                            )
                        except (ResourceNotFound, StateConflict):
                            ids.append(item["id"])
                    for offset in range(0, len(ids), 100):
                        chunk = ids[offset:offset + 100]
                        cancelled = cancel_unstarted_reservations(
                            reservation_ids=chunk, reason_code="QUALIFICATION_LOST", ctx=ctx,
                        )
                        if cancelled != chunk:
                            raise ServiceUnavailable()
                    for item in expired_rows:
                        if item["id"] in ids:
                            _notify(ctx, audit.Action.RESERVATION_CANCELLED, "RESERVATION", item["id"],
                                    owner_id, f"reservation:{item['id']}:1:cancelled",
                                    {"status": item["status"]}, {"status": "CANCELLED"},
                                    reason_code="QUALIFICATION_LOST")
                    _mark_usage(ctx, membership_id, category_id, owner_id)
                    refresh_locked_session(request_ctx, now=now)
                    return result
            except ExpectedBusinessError as error:
                refusal = error
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        _record_failure(request_ctx, identity, action, error, receipt)
        raise
    if refusal is not None:
        with suppress(Exception):
            _unsuccessful(request_ctx, identity, action, refusal)
        raise refusal
    return result
