"""B03 qualification revocation and re-grant workflows.

Each public entry owns the public transaction, lock plan, Session and target
revalidation. Natural expiry is committed independently before the rejectable
user business savepoint so a later business failure never erases it.
"""
from dataclasses import replace

from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from audit import services as audit
from audit.models import Result
from common.context import OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, ExpectedBusinessError, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import business_savepoint, business_transaction, lock_users
from equipment.models import EquipmentCategory
from notice import services as notice
from org.models import Lab, LabMembership
from org.permissions import require_lab_leader
from org.selectors import get_effective_leader_user_ids
from qualification import revocation, services
from qualification.lifecycle import expire_qualifications
from qualification.models import Qualification
from qualification.selectors import is_qualification_requirement_satisfied, require_qualification_for_interval
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import list_unstarted_reservation_details
from reservation.services import cancel_unstarted_reservations
from reservation.validation import START_GRACE_PERIOD
from usage.models import UsageAnomaly
from usage.selectors import list_actual_usage_details
from workflows.qualification_expiry import process_due_qualifications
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


def _lock_users_and_scope(request_ctx, lab_id, user_ids):
    users = set(user_ids)
    users.update(get_effective_leader_user_ids(lab_id))
    users.add(request_ctx.actor_id)
    lock_users(user_ids=users)
    lock_session(request_ctx)
    Lab.objects.select_for_update().filter(pk=lab_id).first()
    list(LabMembership.objects.select_for_update().filter(lab_id=lab_id)
         .order_by("pk").values_list("pk", flat=True))
    return users


def _authorize(request_ctx, lab_id, qualification_id=None, membership_id=None, category_id=None):
    with business_transaction(request_id=request_ctx.request_id):
        if not _valid_id(lab_id):
            raise InvalidInput()
        candidate = None
        if qualification_id is not None:
            row = Qualification.objects.filter(pk=qualification_id, membership__lab_id=lab_id).first()
            candidate = row.membership.user_id if row else None
        elif membership_id is not None:
            row = LabMembership.objects.filter(pk=membership_id, lab_id=lab_id).first()
            candidate = row.user_id if row else None
        _lock_users_and_scope(request_ctx, lab_id, [candidate] if candidate else [])
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if user.account_type != User.AccountType.BUSINESS:
            raise AccessDenied()
        require_lab_leader(user.pk, lab_id)
        if qualification_id is not None:
            target = Qualification.objects.select_for_update().filter(
                pk=qualification_id, membership__lab_id=lab_id, category__lab_id=lab_id,
            ).first()
            if target is None:
                raise ResourceNotFound()
            return target.pk, target.membership_id, target.category_id, target.membership.user_id
        member = LabMembership.objects.select_for_update().filter(pk=membership_id, lab_id=lab_id).first()
        if member is None:
            raise ResourceNotFound()
        category = EquipmentCategory.objects.select_for_update().filter(pk=category_id, lab_id=lab_id).first()
        if category is None:
            raise ResourceNotFound()
        return None, member.pk, category.pk, member.user_id


def _pre_expire(lab_id, membership_id):
    with business_transaction(lab_ids=[lab_id]):
        due = list(Qualification.objects.filter(
            membership__lab_id=lab_id, category__lab_id=lab_id, membership_id=membership_id,
            status=Qualification.Status.ACTIVE, expires_at__isnull=False, expires_at__lte=timezone.now(),
        ).order_by("pk").values_list("pk", flat=True))
    for offset in range(0, len(due), 100):
        process_due_qualifications(lab_id=lab_id, qualification_ids=due[offset:offset + 100])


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
    qualification_id, membership_id, category_id, owner_id = _authorize(
        request_ctx, lab_id, qualification_id=qualification_id)
    _pre_expire(lab_id, membership_id)
    refusal = None
    result = None
    with business_transaction(request_id=request_ctx.request_id):
        _lock_users_and_scope(request_ctx, lab_id, [owner_id])
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if user.account_type != User.AccountType.BUSINESS:
            raise AccessDenied()
        require_lab_leader(user.pk, lab_id)
        row = Qualification.objects.select_for_update().filter(
            pk=qualification_id, membership__lab_id=lab_id, category__lab_id=lab_id,
        ).select_related("membership").first()
        if row is None:
            raise ResourceNotFound()
        ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                               request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
        _pre_expire_reservations(
            lab_id=lab_id, membership_id=membership_id, category_id=category_id,
            now=now, event_key=request_ctx.request_id,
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
        except ExpectedBusinessError as error:
            refusal = error
        if refusal is None:
            refresh_locked_session(request_ctx, now=now)
    if refusal is not None:
        raise refusal
    return result


def regrant_qualification(*, request_ctx, lab_id, beneficiary_membership_id, category_id,
                          trainer, training_date, training_evidence, expires_at=None):
    """Formally re-grant preserving history and re-evaluating reservations/usage."""
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    _, membership_id, category_id, owner_id = _authorize(
        request_ctx, lab_id, membership_id=beneficiary_membership_id, category_id=category_id)
    _pre_expire(lab_id, membership_id)
    refusal = None
    result = None
    with business_transaction(request_id=request_ctx.request_id):
        _lock_users_and_scope(request_ctx, lab_id, [owner_id])
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if user.account_type != User.AccountType.BUSINESS:
            raise AccessDenied()
        require_lab_leader(user.pk, lab_id)
        member = LabMembership.objects.select_for_update().filter(
            pk=membership_id, lab_id=lab_id, status=LabMembership.Status.ACTIVE, active_marker=1,
        ).first()
        if member is None:
            raise ResourceNotFound()
        EquipmentCategory.objects.select_for_update().filter(pk=category_id, lab_id=lab_id).first()
        ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                               request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
        _pre_expire_reservations(
            lab_id=lab_id, membership_id=membership_id, category_id=category_id,
            now=now, event_key=request_ctx.request_id,
        )
        try:
            with business_savepoint():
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
                if row.expires_at is not None:
                    rows = _all_pages(lambda **kw: list_unstarted_reservation_details(
                        lab_id=lab_id, membership_id=membership_id, category_id=category_id, **kw))
                    expired_rows = [item for item in rows if item["end_at"] > row.expires_at]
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
        except ExpectedBusinessError as error:
            refusal = error
        if refusal is None:
            refresh_locked_session(request_ctx, now=now)
    if refusal is not None:
        raise refusal
    return result