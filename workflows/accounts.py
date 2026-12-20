"""Platform account disable/restore workflow.

The disable workflow locks the real target scope across all of the account's
labs and memberships, synchronizes natural reservation expiry before the user
decision savepoint, and then applies every account, reservation, usage, leave
and equipment request change in one business decision. Account restoration
only changes account state; it never revives old sessions or business facts.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from django.db import Error
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied,
    AuthRequired,
    CommitOutcomeUnknown,
    ExpectedBusinessError,
    InvalidInput,
    PostCommitError,
    ResourceNotFound,
    ServiceUnavailable,
    StateConflict,
)
from common.transactions import (
    TransactionOutcome, attach_rollback_receipt, business_savepoint, business_transaction, lock_users,
)
from equipment.models import EquipmentPolicyRequest
from equipment.services import invalidate_disabled_user_creation_requests
from leave.lifecycle import cancel_disabled_user_pending
from leave.models import LeaveRequest
from notice import services as notice
from notice.models import Notification
from org.models import Lab, LabMembership
from org.selectors import get_effective_leader_user_ids
from reservation.models import Reservation
from reservation.selectors import MAX_RESERVATION_EXPIRY_BATCH, list_unstarted_reservation_details
from reservation.services import cancel_unstarted_reservations
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from usage.selectors import MAX_USAGE_EXPIRY_BATCH, list_actual_usage_details

from .leave_events import leave_event
from .reservation_expiry import expire_reservations_with_events
from .usage_overdue import mark_usage_anomalies_with_events

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AccountStateResult:
    account: User
    cancelled_reservations: int = 0
    cancelled_pending_leaves: int = 0
    invalidated_policy_requests: int = 0
    new_usage_anomalies: int = 0
    retained_occupations: int = 0


def _valid_target_id(value) -> bool:
    return type(value) is int and not isinstance(value, bool) and 0 < value < 2**63


def _denial_identity(request_ctx, verified, now):
    if verified is None:
        return DeniedAuditContext(
            actor_id=None,
            actor_role=ActorRole.ANONYMOUS,
            scope=Scope.PLATFORM,
            lab_id=None,
            now=now,
            request_id=request_ctx.request_id,
            source_ip=request_ctx.source_ip,
        )
    role = ActorRole.PLATFORM_ADMIN if verified.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
    return DeniedAuditContext(
        actor_id=verified.pk,
        actor_role=role,
        scope=Scope.PLATFORM,
        lab_id=None,
        now=now,
        request_id=request_ctx.request_id,
        source_ip=request_ctx.source_ip,
    )


def _record_denial(request_ctx, action, verified, target_id, error, receipt):
    if receipt is not None and receipt.outcome is not TransactionOutcome.ROLLED_BACK:
        return
    if isinstance(error, (CommitOutcomeUnknown, PostCommitError)):
        return

    now = timezone.now()
    ctx = _denial_identity(request_ctx, verified, now)
    if isinstance(error, ExpectedBusinessError):
        result = Result.DENIED
        reason = error.code
    elif isinstance(error, TransactionManagementError):
        result = Result.FAILED
        reason = "TRANSACTION_MANAGEMENT_ERROR"
    else:
        result = Result.FAILED
        reason = "SERVICE_UNAVAILABLE"

    try:
        audit.record_denial(
            ctx=ctx,
            action=action,
            result=result,
            reason_code=reason,
            target_type="USER" if target_id is not None else None,
            target_id=target_id,
        )
    except (ValueError, Error):
        # The independent denial trail must not replace the original refusal.
        logger.error("ACCOUNT_DENIAL_AUDIT_FAILED action=%s reason=%s", action, reason)


def _account_notice(*, ctx, target, audit_log, active: bool):
    purpose = "disabled" if active is False else "restored"
    event_type = "ACCOUNT_DISABLED" if active is False else "ACCOUNT_RESTORED"
    key = f"user:{target.pk}:{audit_log.pk}:{purpose}"
    notification = notice.create_notification(
        ctx=replace(ctx, event_key=key),
        recipient_id=target.pk,
        event_type=event_type,
        event_key=key,
        data={},
        target_type="USER",
        target_id=target.pk,
    )
    if (
        not isinstance(notification, Notification) or notification.pk is None
        or notification.recipient_id != target.pk or notification.lab_id is not None
        or notification.event_type != event_type or notification.event_key != key
        or notification.target_type != "USER" or notification.target_id != target.pk
    ):
        raise ServiceUnavailable()


def _leave_changes(*, platform_ctx, target, changes):
    due_ids = set(changes.due_ids)
    disabled_ids = set(changes.changed_ids)
    if not due_ids and not disabled_ids:
        return

    rows = LeaveRequest.objects.filter(
        pk__in=due_ids | disabled_ids,
        membership__user_id=target.pk,
    ).select_related("membership")

    for row in rows.order_by("pk"):
        lab_id = row.membership.lab_id
        if row.pk in disabled_ids:
            ctx = replace(
                platform_ctx,
                scope=Scope.LAB,
                lab_id=lab_id,
                event_key=f"leave_request:{row.pk}:1:account_disabled_cancelled",
            )
            leave_event(ctx, Action.LEAVE_CANCELLED, row, "PENDING")
            key = f"leave_request:{row.pk}:1:leave_cancelled_by_disable"
            notifications = notice.create_notifications(
                ctx=replace(ctx, event_key=key),
                event_type="LEAVE_CANCELLED_BY_DISABLE",
                event_key=key,
                data={},
                target_type="LEAVE_REQUEST",
                target_id=row.pk,
                recipient_ids=[target.pk],
            )
            if len(notifications) != 1 or notifications[0].recipient_id != target.pk:
                raise ServiceUnavailable()
            continue

        old_status = "PENDING" if row.status == LeaveRequest.Status.EXPIRED else "APPROVED"
        action = Action.LEAVE_EXPIRED if old_status == "PENDING" else Action.LEAVE_COMPLETED
        ctx = replace(
            platform_ctx,
            actor_id=None,
            actor_role=ActorRole.SYSTEM,
            scope=Scope.LAB,
            lab_id=lab_id,
            request_id=platform_ctx.request_id,
            event_key=f"leave_request:{row.pk}:1:account_disable_due",
            source_ip=None,
        )
        leave_event(ctx, action, row, old_status)


def _invalidate_equipment_requests(*, platform_ctx, target):
    ids = invalidate_disabled_user_creation_requests(ctx=platform_ctx, user_id=target.pk)
    rows = EquipmentPolicyRequest.objects.filter(pk__in=ids, requested_by_id=target.pk).order_by("lab_id", "pk")
    invalidated_count = 0
    for row in rows:
        if row.status != EquipmentPolicyRequest.Status.INVALIDATED:
            raise ServiceUnavailable()
        key = f"equipment_policy_request:{row.pk}:2:invalidated"
        ctx = replace(platform_ctx, scope=Scope.LAB, lab_id=row.lab_id, event_key=key)
        log = audit.record_event(
            ctx=ctx, action=Action.EQUIPMENT_POLICY_INVALIDATED,
            target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk, result=Result.SUCCESS,
            before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"},
        )
        if log is None or not log.pk:
            raise ServiceUnavailable()
        deliveries = notice.create_notifications(
            ctx=ctx, recipient_ids=[target.pk], event_type="EQUIPMENT_POLICY_INVALIDATED",
            event_key=key, data={}, target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk,
        )
        if len(deliveries) != 1 or deliveries[0].recipient_id != target.pk:
            raise ServiceUnavailable()
        invalidated_count += 1
    if invalidated_count != len(ids):
        raise ServiceUnavailable()
    return invalidated_count


def _all_unstarted_details(*, lab_id: int, membership_id: int) -> list[dict]:
    details = []
    after_id = 0
    while True:
        page = list_unstarted_reservation_details(
            lab_id=lab_id, membership_id=membership_id, after_id=after_id,
            limit=MAX_RESERVATION_EXPIRY_BATCH,
        )
        if not page:
            break
        details.extend(page)
        after_id = page[-1]["id"]
        if len(page) < MAX_RESERVATION_EXPIRY_BATCH:
            break
    return details


def _all_actual_usage_ids(*, lab_id: int, user_id: int) -> list[int]:
    ids = []
    after_id = 0
    while True:
        page = list_actual_usage_details(
            lab_id=lab_id, user_id=user_id, after_id=after_id, limit=MAX_USAGE_EXPIRY_BATCH,
        )
        if not page:
            break
        ids.extend(row["id"] for row in page)
        after_id = page[-1]["id"]
        if len(page) < MAX_USAGE_EXPIRY_BATCH:
            break
    return ids


def _plan_disable_lock_users(*, actor_id: int, target_id: int, active: bool):
    """Plan the complete User lock set before locking Session or business rows.

    Pre-reads only size the lock plan and are never treated as authorization.
    """
    planned_users = {actor_id, target_id}
    planned_labs: set[int] = set()
    if active is False:
        account_type = (
            User.objects.filter(pk=target_id).values_list("account_type", flat=True).first()
        )
        if account_type == User.AccountType.BUSINESS:
            planned_labs = set(
                LabMembership.objects.filter(
                    user_id=target_id, lab__status=Lab.Status.ACTIVE,
                ).values_list("lab_id", flat=True).distinct()
            )
            for lab_id in sorted(planned_labs):
                planned_users.update(get_effective_leader_user_ids(lab_id))
    return sorted(planned_users), planned_labs


def _lock_disable_scope(*, target: User, planned_lab_ids: set[int], planned_user_ids: set[int]):
    """Acquire all business locks in public order after User and Session locks.

    Any post-lock scope drift is rejected instead of appending unordered User
    locks; callers may retry as a fresh transaction.
    """
    memberships = list(LabMembership.objects.filter(user_id=target.pk).order_by("pk"))
    membership_ids = [row.pk for row in memberships]
    lab_ids = sorted({row.lab_id for row in memberships})
    if not set(lab_ids) <= planned_lab_ids:
        # Archived labs need no disabled-account workflow; a newly active lab
        # was not in the User lock plan, so refuse and roll back.
        active_new = set(
            Lab.objects.filter(pk__in=lab_ids, status=Lab.Status.ACTIVE)
            .values_list("pk", flat=True)
        ) - planned_lab_ids
        if active_new:
            raise StateConflict("账号所属实验室范围在锁定前发生变化，请重试。")
    list(
        Lab.objects.filter(pk__in=lab_ids).select_for_update(of=("self",))
        .order_by("pk").values_list("pk", flat=True)
    )
    list(
        LabMembership.objects.filter(pk__in=membership_ids).select_for_update(of=("self",))
        .order_by("pk").values_list("pk", flat=True)
    )
    locked_memberships = list(
        LabMembership.objects.filter(pk__in=membership_ids).order_by("pk")
    )
    if [row.pk for row in locked_memberships] != membership_ids:
        raise StateConflict("账号成员关系在锁定前发生变化，请重试。")
    active_lab_ids = set(
        Lab.objects.filter(pk__in=lab_ids, status=Lab.Status.ACTIVE)
        .values_list("pk", flat=True)
    )
    if active_lab_ids - planned_lab_ids:
        raise StateConflict("账号所属实验室范围在锁定前发生变化，请重试。")
    active_memberships = [
        row for row in locked_memberships
        if row.lab_id in active_lab_ids
        and row.status == LabMembership.Status.ACTIVE
        and row.active_marker == 1
    ]

    details_by_lab: dict[int, list[dict]] = {}
    detail_lab: dict[int, int] = {}
    for membership in sorted(active_memberships, key=lambda row: (row.lab_id, row.pk)):
        rows = _all_unstarted_details(lab_id=membership.lab_id, membership_id=membership.pk)
        if rows:
            details_by_lab.setdefault(membership.lab_id, []).extend(rows)
            for row in rows:
                detail_lab[row["id"]] = membership.lab_id
    reservation_ids = sorted(detail_lab)
    if reservation_ids:
        list(
            Reservation.objects.filter(pk__in=reservation_ids)
            .select_for_update(of=("self",)).order_by("pk")
            .values_list("pk", flat=True)
        )

    usage_by_lab: dict[int, list[int]] = {}
    for lab_id in sorted(active_lab_ids):
        usage_ids = _all_actual_usage_ids(lab_id=lab_id, user_id=target.pk)
        if usage_ids:
            usage_by_lab[lab_id] = usage_ids
    all_usage_ids = sorted({pk for ids in usage_by_lab.values() for pk in ids})
    if all_usage_ids:
        list(
            UsageRecord.objects.filter(pk__in=all_usage_ids)
            .select_for_update(of=("self",)).order_by("pk")
            .values_list("pk", flat=True)
        )
        list(
            ActiveUsage.objects.filter(usage_id__in=all_usage_ids)
            .select_for_update(of=("self",)).order_by("pk")
            .values_list("pk", flat=True)
        )
    return {
        "active_lab_ids": active_lab_ids,
        "active_memberships": active_memberships,
        "details_by_lab": details_by_lab,
        "detail_lab": detail_lab,
        "usage_by_lab": usage_by_lab,
        "planned_user_ids": set(planned_user_ids),
    }


def _finish_disable_scope(scope: dict, *, now):
    """Revalidate the locked plan and materialize natural expiry at lock-time now."""
    active_lab_ids = scope["active_lab_ids"]
    current_leaders: set[int] = set()
    for lab_id in sorted(active_lab_ids):
        current_leaders.update(get_effective_leader_user_ids(lab_id))
    if current_leaders - scope["planned_user_ids"]:
        raise StateConflict("实验室有效负责人在锁定前发生变化，请重试。")

    details_by_lab = scope["details_by_lab"]
    detail_lab = scope["detail_lab"]
    expired_ids: set[int] = set()
    for lab_id in sorted(details_by_lab):
        ids = sorted(row["id"] for row in details_by_lab[lab_id])
        for offset in range(0, len(ids), MAX_RESERVATION_EXPIRY_BATCH):
            batch = ids[offset:offset + MAX_RESERVATION_EXPIRY_BATCH]
            ctx = system_context(
                now=now, scope=Scope.LAB, lab_id=lab_id,
                event_key=f"account_disable:reservation_expiry:{lab_id}",
            )
            expired_ids.update(
                expire_reservations_with_events(ctx=ctx, reservation_ids=batch)
            )

    remaining: dict[int, dict] = {}
    for row in (row for rows in details_by_lab.values() for row in rows):
        status = str(row["status"])
        if row["id"] in expired_ids or status not in (
            str(Reservation.Status.PENDING), str(Reservation.Status.APPROVED),
        ):
            continue
        remaining[row["id"]] = {
            "membership_id": row["membership_id"],
            "status": status,
            "lab_id": detail_lab[row["id"]],
        }
    return scope["active_memberships"], remaining, scope["usage_by_lab"]


def _cancel_disabled_reservations(*, platform_ctx, target, active_memberships, remaining):
    cancelled_count = 0
    by_membership: dict[int, list[int]] = {}
    for reservation_id in sorted(remaining):
        snapshot = remaining[reservation_id]
        by_membership.setdefault(snapshot["membership_id"], []).append(reservation_id)
    active_ids = {row.pk for row in active_memberships}
    if set(by_membership) - active_ids:
        raise ServiceUnavailable()
    for membership in sorted(active_memberships, key=lambda row: (row.lab_id, row.pk)):
        ids = sorted(by_membership.get(membership.pk, []))
        if not ids:
            continue
        lab_ctx = replace(
            platform_ctx, scope=Scope.LAB, lab_id=membership.lab_id,
            event_key=f"account_disable:reservation_cancel:{target.pk}:{membership.lab_id}",
        )
        cancelled = cancel_unstarted_reservations(
            reservation_ids=ids, reason_code="ACCOUNT_DISABLED", ctx=lab_ctx,
            affected_user_id=target.pk,
        )
        if sorted(cancelled) != ids:
            raise ServiceUnavailable()
        cancelled_count += len(cancelled)
        for reservation_id in ids:
            previous_status = remaining[reservation_id]["status"]
            key = f"reservation:{reservation_id}:1:cancelled"
            ctx = replace(lab_ctx, event_key=key)
            log = audit.record_event(
                ctx=ctx, action=Action.RESERVATION_CANCELLED, result=Result.SUCCESS,
                target_type="RESERVATION", target_id=reservation_id,
                reason_code="ACCOUNT_DISABLED",
                before_data={"status": previous_status},
                after_data={"status": str(Reservation.Status.CANCELLED)},
            )
            if (
                not isinstance(log, AuditLog) or log.pk is None
                or (log.action, log.result, log.scope, log.lab_id)
                != (Action.RESERVATION_CANCELLED, Result.SUCCESS, Scope.LAB, lab_ctx.lab_id)
                or (log.actor_id, log.actor_role) != (ctx.actor_id, ctx.actor_role)
                or (log.request_id, log.occurred_at, log.reason_code)
                != (ctx.request_id, ctx.now, "ACCOUNT_DISABLED")
                or (log.target_type, log.target_id) != ("RESERVATION", reservation_id)
                or (log.before_data, log.after_data)
                != ({"status": previous_status}, {"status": str(Reservation.Status.CANCELLED)})
            ):
                raise ServiceUnavailable()
            delivered = notice.create_notification(
                ctx=ctx, recipient_id=target.pk, event_type="RESERVATION_CANCELLED",
                event_key=key, data={}, target_type="RESERVATION", target_id=reservation_id,
            )
            if (
                not isinstance(delivered, Notification) or delivered.pk is None
                or (delivered.recipient_id, delivered.lab_id) != (target.pk, lab_ctx.lab_id)
                or (delivered.target_type, delivered.target_id) != ("RESERVATION", reservation_id)
                or (delivered.event_type, delivered.event_key)
                != ("RESERVATION_CANCELLED", key)
            ):
                raise ServiceUnavailable()

    return cancelled_count


def _mark_disabled_usages(*, platform_ctx, target, usage_by_lab):
    new_anomalies = 0
    for lab_id in sorted(usage_by_lab):
        ids = sorted(set(usage_by_lab[lab_id]))
        for offset in range(0, len(ids), MAX_USAGE_EXPIRY_BATCH):
            batch = ids[offset:offset + MAX_USAGE_EXPIRY_BATCH]
            ctx = replace(
                platform_ctx, scope=Scope.LAB, lab_id=lab_id,
                event_key=f"account_disable:usage_anomaly:{target.pk}:{lab_id}",
            )
            changed = mark_usage_anomalies_with_events(
                ctx=ctx, usage_ids=batch,
                anomaly_type=UsageAnomaly.Type.ACCOUNT_DISABLED,
                occurred_at=platform_ctx.now, affected_user_id=target.pk,
            )
            if set(changed) - set(batch):
                raise ServiceUnavailable()
            new_anomalies += len(changed)
    return new_anomalies


def _set_active(*, request_ctx: RequestContext, target_user_id: int, active: bool, action: Action):
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    if not _valid_target_id(target_user_id):
        raise InvalidInput()
    if type(active) is not bool:
        raise InvalidInput()

    receipt = None
    verified = None
    locked_target_id = None
    refusal = None
    target = None
    try:
        with business_transaction(request_id=request_ctx.request_id) as tx_receipt:
            receipt = tx_receipt
            planned_user_ids, planned_lab_ids = _plan_disable_lock_users(
                actor_id=request_ctx.actor_id, target_id=target_user_id, active=active,
            )
            users = lock_users(user_ids=planned_user_ids)
            locked_target_id = target_user_id if target_user_id in users else None
            lock_session(request_ctx)

            target = users.get(target_user_id)
            if target is None:
                raise ResourceNotFound()

            locked_scope = None
            if active is False and target.account_type == User.AccountType.BUSINESS:
                locked_scope = _lock_disable_scope(
                    target=target,
                    planned_lab_ids=planned_lab_ids,
                    planned_user_ids=set(planned_user_ids),
                )

            # Decision time is sampled only after all planned User, Session,
            # Lab, Membership, reservation and usage locks are acquired.
            now = timezone.now()
            actor = revalidate_session(request_ctx, now=now)
            verified = actor

            if actor.account_type != User.AccountType.ADMIN:
                raise AccessDenied()

            disable_scope = None
            if locked_scope is not None:
                disable_scope = _finish_disable_scope(locked_scope, now=now)

            required_write = False
            try:
                with business_savepoint():
                    if active is False:
                        if target.pk == actor.pk:
                            raise StateConflict("不能禁用当前登录的管理员账号。")
                        if not target.is_active:
                            raise StateConflict("该账号已经是禁用状态。")
                        if target.account_type == User.AccountType.ADMIN:
                            active_admins = User.objects.filter(
                                account_type=User.AccountType.ADMIN, is_active=True,
                            ).count()
                            if active_admins <= 1:
                                raise StateConflict("至少保留一名启用的平台管理员。")

                        before_status, after_status = "ACTIVE", "DISABLED"
                        required_write = True
                        target.is_active = False
                        target.session_version += 1
                        target.save(update_fields=["is_active", "session_version"])
                    else:
                        if target.is_active:
                            raise StateConflict("该账号已经是启用状态。")
                        before_status, after_status = "DISABLED", "ACTIVE"
                        required_write = True
                        # Do not roll session_version back: pre-disable sessions stay revoked.
                        target.is_active = True
                        target.save(update_fields=["is_active"])

                    event_key = (
                        f"account:{target.pk}:{target.session_version}:"
                        f"{'disabled' if active is False else 'restored'}"
                    )
                    operation_ctx = OperationContext(
                        actor_id=actor.pk,
                        actor_role=ActorRole.PLATFORM_ADMIN,
                        scope=Scope.PLATFORM,
                        lab_id=None,
                        now=now,
                        request_id=request_ctx.request_id,
                        event_key=event_key,
                        source_ip=request_ctx.source_ip,
                    )
                    account_audit = audit.record_event(
                        ctx=operation_ctx,
                        action=action,
                        target_type="USER",
                        target_id=target.pk,
                        result=Result.SUCCESS,
                        before_data={"status": before_status},
                        after_data={"status": after_status},
                    )
                    if (not isinstance(account_audit, AuditLog) or not account_audit.pk
                            or (account_audit.action, account_audit.result, account_audit.target_type,
                                account_audit.target_id, account_audit.actor_id, account_audit.request_id)
                            != (action, Result.SUCCESS, "USER", target.pk, actor.pk, request_ctx.request_id)):
                        raise ServiceUnavailable()

                    _account_notice(
                        ctx=operation_ctx,
                        target=target,
                        audit_log=account_audit,
                        active=active,
                    )
                    if active is False and target.account_type == User.AccountType.BUSINESS:
                        invalidated_count = _invalidate_equipment_requests(
                            platform_ctx=operation_ctx, target=target,
                        )
                        changes = cancel_disabled_user_pending(ctx=operation_ctx, user_id=target.pk)
                        _leave_changes(
                            platform_ctx=operation_ctx,
                            target=target,
                            changes=changes,
                        )
                        active_memberships, remaining, usage_by_lab = disable_scope
                        cancelled_count = _cancel_disabled_reservations(
                            platform_ctx=operation_ctx,
                            target=target,
                            active_memberships=active_memberships,
                            remaining=remaining,
                        )
                        new_anomalies = _mark_disabled_usages(
                            platform_ctx=operation_ctx,
                            target=target,
                            usage_by_lab=usage_by_lab,
                        )
                        result = AccountStateResult(
                            account=target,
                            cancelled_reservations=cancelled_count,
                            cancelled_pending_leaves=len(changes.changed_ids),
                            invalidated_policy_requests=invalidated_count,
                            new_usage_anomalies=new_anomalies,
                            retained_occupations=sum(len(ids) for ids in usage_by_lab.values()),
                        )
                    else:
                        result = AccountStateResult(target)

                    refresh_locked_session(request_ctx, now=now)
            except ExpectedBusinessError as error:
                if required_write:
                    raise
                refusal = error
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        _record_denial(request_ctx, action, verified, locked_target_id, error, receipt)
        attach_rollback_receipt(error, receipt=receipt, request_id=request_ctx.request_id)
        raise
    if refusal is not None:
        _record_denial(request_ctx, action, verified, locked_target_id, refusal, None)
        raise refusal
    return result


def disable_account_with_result(*, request_ctx: RequestContext, target_user_id: int) -> AccountStateResult:
    """Return effects of this committed disable; natural expiry is excluded."""
    return _set_active(
        request_ctx=request_ctx,
        target_user_id=target_user_id,
        active=False,
        action=Action.ACCOUNT_DISABLED,
    )


def disable_account(*, request_ctx: RequestContext, target_user_id: int) -> User:
    return disable_account_with_result(request_ctx=request_ctx, target_user_id=target_user_id).account


def restore_account(*, request_ctx: RequestContext, target_user_id: int) -> User:
    return _set_active(
        request_ctx=request_ctx,
        target_user_id=target_user_id,
        active=True,
        action=Action.ACCOUNT_RESTORED,
    ).account
