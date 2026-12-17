import re
from collections.abc import Iterable
from datetime import datetime

from django.db.models import F, Q
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound
from common.transactions import business_savepoint
from equipment.models import EquipmentPolicyRequest
from fault.models import FaultReport
from leave.models import LeaveRequest
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.permissions import require_lab_leader, require_lab_member
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation
from usage.models import UsageAnomaly

from .events import EVENTS, Event, RecipientKind
from .models import Notification


class NotificationContractError(RuntimeError):
    """A required notification violates an internal workflow contract."""


class NotificationEventConflict(NotificationContractError):
    """An existing recipient/key pair describes a different notification."""


_EVENT_KEY = re.compile(r"[a-z][a-z0-9_]*:[1-9][0-9]*:[1-9][0-9]*:[a-z][a-z0-9_]*")


_QUAL_TERMINAL_STATES = {
    "QUALIFICATION_EXPIRED": Qualification.Status.EXPIRED,
    "QUALIFICATION_INVALIDATED": Qualification.Status.INVALIDATED,
    "QUALIFICATION_REVOKED": Qualification.Status.REVOKED,
    "QUALIFICATION_REQUEST_INVALIDATED": QualificationRequest.Status.INVALIDATED,
}

_QUAL_REQUEST_STATES = {
    "QUALIFICATION_SUBMITTED": QualificationRequest.Status.PENDING,
    "QUALIFICATION_APPROVED": QualificationRequest.Status.APPROVED,
    "QUALIFICATION_REJECTED": QualificationRequest.Status.REJECTED,
}


_LEAVE_CANCELLATION = "因请假已批准，你的一项重叠预约已取消。"
_RESERVATION_EVENTS = {
    "MANUAL_RESERVATION_SUBMITTED": (Reservation.Status.PENDING, "submitted"),
    "MANUAL_RESERVATION_APPROVED": (Reservation.Status.APPROVED, "approved"),
    "MANUAL_RESERVATION_REJECTED": (Reservation.Status.REJECTED, "rejected"),
    "RESERVATION_CANCELLED": (Reservation.Status.CANCELLED, "cancelled"),
    "RESERVATION_EXPIRED": (Reservation.Status.EXPIRED, "expired"),
}
_ANOMALY_EVENTS = {"USAGE_ANOMALY_USER", "USAGE_ANOMALY_LEADER"}
_ANOMALY_TYPES = {
    "equipment_fault": UsageAnomaly.Type.EQUIPMENT_FAULT,
    "overdue": UsageAnomaly.Type.OVERDUE,
}


def _is_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _read_rows(recipient_id: int, now: datetime):
    if not _is_id(recipient_id) or not isinstance(now, datetime) or timezone.is_naive(now):
        raise InvalidInput()
    return Notification.objects.filter(recipient_id=recipient_id)


def mark_notification_read(*, recipient_id: int, notification_id: int, now: datetime) -> bool:
    """仅供已锁定本人通知并重验会话的 workflow 调用。"""
    with business_savepoint():
        if not _is_id(notification_id):
            raise ResourceNotFound()
        rows = _read_rows(recipient_id, now).filter(pk=notification_id)
        if rows.filter(read_at__isnull=True).update(read_at=now):
            return True
        if not rows.exists():
            raise ResourceNotFound()
        return False


def mark_all_notifications_read(*, recipient_id: int, now: datetime) -> int:
    """调用方持有公共写锁和本人未读记录锁，时间取自锁后重验。"""
    with business_savepoint():
        return _read_rows(recipient_id, now).filter(read_at__isnull=True).update(read_at=now)


def _recipient_ids(values: Iterable[int]) -> list[int]:
    if isinstance(values, (str, bytes, bytearray, memoryview)):
        raise NotificationContractError("Recipient IDs must be an iterable of integers.")
    try:
        iterator = iter(values)
    except TypeError:
        raise NotificationContractError("Recipient IDs must be iterable.") from None
    ids = {}
    for value in iterator:
        if not _is_id(value):
            raise NotificationContractError("Invalid notification recipient ID.")
        ids[value] = None
    return list(ids)


def _event_fields(event_type, event_key, data, ctx, target_type, target_id) -> tuple[Event, dict]:
    event = EVENTS.get(event_type) if isinstance(event_type, str) else None
    if event is None:
        raise NotificationContractError("Unknown notification event type.")
    if (
        not isinstance(event_key, str)
        or len(event_key) > 191
        or not _EVENT_KEY.fullmatch(event_key)
    ):
        raise NotificationContractError("Invalid notification event key.")
    if type(data) is not dict or (data and not (
        event_type == "RESERVATION_CANCELLED" and data == {"reason_code": "LEAVE_APPROVED"}
    )):
        raise NotificationContractError("Invalid notification data.")
    if (
        not isinstance(ctx, OperationContext)
        or ctx.scope is not event.scope
        or (ctx.scope is Scope.LAB and not _is_id(ctx.lab_id))
    ):
        raise NotificationContractError("Invalid scope for notification event.")
    if not isinstance(target_type, str) or target_type != event.target_type or not _is_id(target_id):
        raise NotificationContractError("Invalid target for notification event.")
    if target_type == "USER":
        purpose = event_type.removeprefix("ACCOUNT_").lower()
        audit_id = int(event_key.split(":")[2])
        if not _is_id(audit_id) or event_key != f"user:{target_id}:{audit_id}:{purpose}":
            raise NotificationContractError("Invalid account event key.")
    if target_type == "EQUIPMENT_POLICY_REQUEST":
        action = event_type.removeprefix("EQUIPMENT_POLICY_").lower()
        version = 1 if action == "submitted" else 2
        if event_key != f"equipment_policy_request:{target_id}:{version}:{action}":
            raise NotificationContractError("Equipment policy key does not match event and request.")
    if target_type in {"QUALIFICATION", "QUALIFICATION_REQUEST"}:
        action = event_type.rsplit("_", 1)[1].lower()
        if event_type == "QUALIFICATION_EXPIRED" and ctx.actor_role is not ActorRole.SYSTEM:
            raise NotificationContractError("Qualification expiry requires SYSTEM.")
        if action == "invalidated" and ctx.actor_role not in (
            ActorRole.MEMBER, ActorRole.LEADER, ActorRole.PLATFORM_ADMIN,
        ):
            raise NotificationContractError("Unsupported qualification invalidation actor.")
        version = 1 if action in ("submitted", "granted") else 2
        if event_key != f"{target_type.lower()}:{target_id}:{version}:{action}":
            raise NotificationContractError("Qualification key does not match event and target.")
    if event_type in _RESERVATION_EVENTS:
        _, purpose = _RESERVATION_EVENTS[event_type]
        if event_key != f"reservation:{target_id}:1:{purpose}":
            raise NotificationContractError("Reservation key does not match event and target.")
    elif event_type == "FAULT_SUSPECTED":
        if event_key != f"fault_report:{target_id}:1:reported":
            raise NotificationContractError("Fault report key does not match target.")
    elif event_type in _ANOMALY_EVENTS:
        entity, anomaly_id, version, purpose = event_key.split(":")
        if (
            entity != "usage_anomaly" or not _is_id(int(anomaly_id))
            or version != "1" or purpose not in _ANOMALY_TYPES
        ):
            raise NotificationContractError("Invalid usage anomaly key.")
    if not (0 < len(event.title) <= 100 and 0 < len(event.content) <= 2000):
        raise NotificationContractError("Notification template exceeds field limits.")
    return event, {
        "event_type": event_type,
        "lab_id": ctx.lab_id,
        "target_type": event.target_type,
        "target_id": target_id,
        "title": event.title,
        "content": _LEAVE_CANCELLATION if data else event.content,
    }


def _validate_org_target(event, lab_id, target_id):
    if event.request_status is None:
        return None
    if event.target_type == "LAB_CREATION_REQUEST":
        request = LabCreationRequest.objects.filter(pk=target_id).first()
        if request is None or request.created_lab_id != lab_id:
            raise NotificationContractError("Creation request is outside the event scope.")
    else:
        request = LabJoinRequest.objects.filter(pk=target_id, lab_id=lab_id).first()
        if request is None:
            raise NotificationContractError("Join request is outside the event scope.")
    if request.status != event.request_status:
        raise NotificationContractError("ORG request state does not match notification event.")
    return request.applicant_id


def _reservation_owner(event_type, event_key, lab_id, target_id):
    reservations = Reservation.objects.filter(
        membership__lab_id=lab_id, equipment__lab_id=lab_id, equipment__category__lab_id=lab_id,
    )
    if event_type in _ANOMALY_EVENTS:
        # The key identifies the anomaly, while the notification targets its usage.
        _, anomaly_id, _, purpose = event_key.split(":")
        reservations = reservations.filter(
            usagerecord__pk=target_id, usagerecord__usageanomaly__pk=int(anomaly_id),
            usagerecord__usageanomaly__anomaly_type=_ANOMALY_TYPES[purpose],
        )
    else:
        status, _ = _RESERVATION_EVENTS[event_type]
        reservations = reservations.filter(pk=target_id, status=status)
        if event_type.startswith("MANUAL_"):
            reservations = reservations.filter(approval_method=Reservation.ApprovalMethod.MANUAL)
    owner_id = reservations.values_list("membership__user_id", flat=True).first()
    if owner_id is None:
        raise NotificationContractError("Reservation or anomaly does not match event and scope.")
    return owner_id


def _validate_fault_report(lab_id, target_id):
    if not FaultReport.objects.filter(
        Q(usage__isnull=True) | Q(
            usage__reservation__equipment_id=F("equipment_id"),
            usage__reservation__membership__lab_id=lab_id,
        ),
        pk=target_id, status=FaultReport.Status.REPORTED, reporter__lab_id=lab_id,
        equipment__lab_id=lab_id, equipment__category__lab_id=lab_id,
    ).exists():
        raise NotificationContractError("Fault report does not match event and scope.")


def _validate_m3_target(ids, fields, ctx):
    """Check newly delivered messages only. Existing receipts retain A4 semantics."""
    target = fields["target_id"]
    kind = fields["event_type"]
    if kind == "MEMBER_REMOVED":
        subject = LabMembership.objects.filter(
            pk=target, lab_id=ctx.lab_id, status=LabMembership.Status.ENDED,
            role=LabMembership.Role.MEMBER, end_reason="REMOVED", ended_at=ctx.now,
        ).values_list("user_id", flat=True).first()
        if subject is None or ids != [subject]:
            raise NotificationContractError("Removal recipient or event mismatch.")
        return

    row = LeaveRequest.objects.filter(pk=target, membership__lab_id=ctx.lab_id).values(
        "membership__user_id", "status", "approval_method", "termination_reason",
        "terminated_at", "effective_end_at", "start_at", "reviewed_at", "created_at",
    ).first()
    if row is None:
        raise NotificationContractError("Leave request is outside the event scope.")
    owner = row["membership__user_id"]
    status = row["status"]
    manual = row["approval_method"] == LeaveRequest.ApprovalMethod.MANUAL
    code = row["termination_reason"]
    if kind == "LEAVE_SUBMITTED":
        valid = (manual and status == "PENDING" and owner not in ids
                 and row["created_at"] == ctx.now < row["start_at"])
    elif kind == "LEAVE_ENDED_EARLY":
        valid = (status == "COMPLETED" and code == "EARLY_END" and owner not in ids
                 and row["start_at"] <= ctx.now == row["terminated_at"] == row["effective_end_at"])
    elif ids != [owner]:
        valid = False
    elif kind == "LEAVE_TERMINATED":
        valid = (status == "TERMINATED" and row["terminated_at"] == ctx.now
                 and code in {"MEMBER_EXIT", "MEMBER_REMOVED", "LAB_DISSOLVED"})
    elif kind == "LEAVE_CANCELLED_BY_DISABLE":
        valid = (status == "CANCELLED" and code == "ACCOUNT_DISABLED" and row["terminated_at"] == ctx.now
                 and User.objects.filter(pk=owner, is_active=False).exists())
    elif kind == "LEAVE_EXPIRED":
        valid = status == "EXPIRED" and row["start_at"] <= ctx.now
    else:
        valid = (manual and row["reviewed_at"] == ctx.now
                 and (kind, status) in {("LEAVE_APPROVED", "APPROVED"), ("LEAVE_REJECTED", "REJECTED")})
    if not valid:
        raise NotificationContractError("Leave event or recipient mismatch.")


def _membership_invalidation_reason(member, ctx):
    if (member.status != LabMembership.Status.ENDED or member.active_marker is not None
            or member.ended_at != ctx.now):
        raise NotificationContractError("Expected the original membership to end in this operation.")
    if ctx.actor_role is ActorRole.PLATFORM_ADMIN:
        if (member.end_reason != "LAB_DISSOLVED"
                or member.role not in (LabMembership.Role.MEMBER, LabMembership.Role.LEADER)
                or member.lab.status != Lab.Status.ARCHIVED or member.lab.archived_at != ctx.now
                or not User.objects.filter(pk=ctx.actor_id, is_active=True,
                                           account_type=User.AccountType.ADMIN).exists()):
            raise NotificationContractError("Invalid laboratory dissolution or administrator.")
        return "LAB_DISSOLVED"
    if member.role != LabMembership.Role.MEMBER or member.lab.status != Lab.Status.ACTIVE:
        raise NotificationContractError("Exit or removal requires a member of an active laboratory.")
    if (ctx.actor_role is ActorRole.MEMBER and member.end_reason == "LEFT"
            and ctx.actor_id == member.user_id
            and User.objects.filter(pk=ctx.actor_id, is_active=True,
                                    account_type=User.AccountType.BUSINESS).exists()):
        return "MEMBER_EXIT"
    if (ctx.actor_role is ActorRole.LEADER and member.end_reason == "REMOVED"
            and ctx.actor_id != member.user_id):
        try:
            require_lab_leader(ctx.actor_id, ctx.lab_id)
        except (AccessDenied, ResourceNotFound):
            raise NotificationContractError("Removal requires a local leader.") from None
        return "MEMBER_REMOVED"
    raise NotificationContractError("Invalid membership termination actor or reason.")


def _qualification_subject(fields, ctx):
    action = fields["event_type"]
    # Same-event receipts have already been resolved before new recipient validation.
    if action == "QUALIFICATION_REVOKED":
        raise NotificationContractError("New revocation notices require the pending audit contract.")
    state = _QUAL_TERMINAL_STATES[action]
    lookup = dict(pk=fields["target_id"], category__lab_id=ctx.lab_id, status=state)
    after = {"status": state}
    if action == "QUALIFICATION_REQUEST_INVALIDATED":
        request = QualificationRequest.objects.select_related("beneficiary_membership__lab").filter(
            **lookup, beneficiary_membership__lab_id=ctx.lab_id,
            requested_by_id=F("beneficiary_membership__user_id"),
        ).first()
        if request is None:
            raise NotificationContractError("Invalid qualification request binding.")
        member = request.beneficiary_membership
        before = {"status": "PENDING"}
        after["invalidated_reason"] = _membership_invalidation_reason(member, ctx)
    else:
        grant = Qualification.objects.select_related("membership__lab").filter(
            **lookup, membership__lab_id=ctx.lab_id, active_marker__isnull=True,
        ).first()
        if grant is None:
            raise NotificationContractError("Invalid qualification binding.")
        member = grant.membership
        before = {"status": "ACTIVE"}
        due = grant.expires_at is not None and grant.expires_at <= ctx.now
        if action == "QUALIFICATION_EXPIRED":
            if not due or grant.invalidated_at != grant.expires_at or grant.invalidated_reason != "EXPIRED":
                raise NotificationContractError("Invalid qualification expiry fact.")
        else:
            reason = _membership_invalidation_reason(member, ctx)
            if due or grant.invalidated_at != ctx.now or grant.invalidated_reason != reason:
                raise NotificationContractError("Invalid qualification invalidation fact.")
            after["invalidated_reason"] = reason

    audits = AuditLog.objects.filter(
        request_id=ctx.request_id, occurred_at=ctx.now, scope=Scope.LAB, lab_id=ctx.lab_id,
        actor_id=ctx.actor_id, actor_role=ctx.actor_role, action=action, result=Result.SUCCESS,
        target_type=fields["target_type"], target_id=fields["target_id"], reason_code="",
    ).values_list("before_data", "after_data")
    if (before, after) not in audits:
        raise NotificationContractError("Missing matching qualification success audit.")
    return member.user_id


_LEADER_CHANGES = {
    "LAB_LEADER_APPOINTED": ("MEMBER", "LEADER", "appointed"),
    "LAB_LEADER_REMOVED": ("LEADER", "MEMBER", "removed"),
}
_GOVERNANCE = frozenset(_LEADER_CHANGES) | {"LAB_DISSOLVED", "LAB_JOIN_INVALIDATED"}


def _governance_key(kind, key, ctx, target):
    if ctx.actor_role is not ActorRole.PLATFORM_ADMIN or ctx.event_key != key:
        raise NotificationContractError("Invalid governance context.")
    if kind == "LAB_JOIN_INVALIDATED":
        if key != f"lab_join_request:{target}:2:invalidated":
            raise NotificationContractError("Invalid join invalidation key.")
    elif kind == "LAB_DISSOLVED":
        if target != ctx.lab_id or key != f"lab:{target}:1:dissolved":
            raise NotificationContractError("Invalid dissolution key.")
    else:
        audit_id = int(key.split(":")[2])
        purpose = _LEADER_CHANGES[kind][2]
        if not _is_id(audit_id) or key != f"lab_membership:{target}:{audit_id}:{purpose}":
            raise NotificationContractError("Invalid leadership key.")


def _dissolved_members(ctx):
    return LabMembership.objects.filter(
        lab_id=ctx.lab_id, lab__status=Lab.Status.ARCHIVED, lab__archived_at=ctx.now,
        status=LabMembership.Status.ENDED, active_marker=None, ended_at=ctx.now,
        end_reason="LAB_DISSOLVED", role__in=LabMembership.Role.values,
        user__account_type=User.AccountType.BUSINESS,
    )


def notify_lab_dissolved(*, ctx, recipient_ids):
    """ORG calls after archiving and auditing, with the prelocked affected users."""
    with business_savepoint():
        if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
                or ctx.actor_role is not ActorRole.PLATFORM_ADMIN):
            raise NotificationContractError("Invalid dissolution context.")
        return create_notifications(
            recipient_ids=recipient_ids, event_type="LAB_DISSOLVED", event_key=ctx.event_key,
            target_type="LAB", target_id=ctx.lab_id, ctx=ctx, data={},
        )


def _validate_governance(ids, fields, ctx):
    """Only first deliveries need a current transition. Never infer one from a role alone."""
    kind, target = fields["event_type"], fields["target_id"]
    if not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True).exists():
        raise NotificationContractError("Invalid governance operator.")
    logs = AuditLog.objects.filter(
        result=Result.SUCCESS, scope=Scope.LAB, lab_id=ctx.lab_id, target_id=target,
        target_type=fields["target_type"], actor_id=ctx.actor_id, actor_role=ctx.actor_role,
        action=kind, request_id=ctx.request_id, occurred_at=ctx.now, reason_code="",
    )
    if kind == "LAB_DISSOLVED":
        before, after = {"status": "ACTIVE"}, {"status": "ARCHIVED"}
        members = _dissolved_members(ctx)
    elif kind == "LAB_JOIN_INVALIDATED":
        before = {"status": "PENDING"}
        after = {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}
        members = LabJoinRequest.objects.filter(
            pk=target, lab_id=ctx.lab_id, status="INVALIDATED", lab__status="ARCHIVED",
            lab__archived_at=ctx.now, applicant__account_type=User.AccountType.BUSINESS,
            created_membership__isnull=True, reviewed_by__isnull=True,
        ).annotate(user_id=F("applicant_id"))
    else:
        old, new, _ = _LEADER_CHANGES[kind]
        before, after = {"role": old}, {"role": new}
        audit_id = int(ctx.event_key.split(":")[2])
        logs = logs.filter(pk=audit_id)
        members = LabMembership.objects.filter(
            lab_id=ctx.lab_id, user__account_type=User.AccountType.BUSINESS,
            pk=target, lab__status=Lab.Status.ACTIVE, role=new,
            status=LabMembership.Status.ACTIVE, active_marker=1,
        )
        if kind == "LAB_LEADER_APPOINTED":
            members = members.filter(user__is_active=True)
        # A later cycle may have reached the same role again.
        if AuditLog.objects.filter(
            pk__gt=audit_id, result=Result.SUCCESS, scope=Scope.LAB, lab_id=ctx.lab_id,
            target_type="LAB_MEMBERSHIP", target_id=target, action__in=list(_LEADER_CHANGES),
        ).exists():
            raise NotificationContractError("Superseded leadership change.")
    matches = list(logs[:2])
    if len(matches) != 1:
        raise NotificationContractError("Missing or ambiguous governance audit.")
    log = matches[0]
    if (log.action != kind or log.request_id != ctx.request_id or log.actor_role != ctx.actor_role
            or log.target_type != fields["target_type"] or log.result != Result.SUCCESS
            or log.scope != Scope.LAB or log.reason_code != ""
            or log.before_data != before or log.after_data != after):
        raise NotificationContractError("Governance audit mismatch.")
    recipients = members.filter(user_id__in=ids).values_list("user_id", flat=True)
    if set(recipients) != set(ids):
        raise NotificationContractError("Unrelated governance recipient.")


def _validate_account_event(fields, event_key, ctx):
    uid = fields["target_id"]
    if (ctx.actor_role is not ActorRole.PLATFORM_ADMIN or not _is_id(ctx.actor_id)
            or ctx.actor_id == uid or not User.objects.filter(
                pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True,
            ).exists()):
        raise NotificationContractError("Invalid account event operator.")
    restoring = fields["event_type"] == "ACCOUNT_RESTORED"
    if not User.objects.filter(
        pk=uid, account_type__in=(User.AccountType.ADMIN, User.AccountType.BUSINESS),
        is_active=restoring,
    ).exists():
        raise NotificationContractError("Account state does not match event.")
    before, after = ("DISABLED", "ACTIVE") if restoring else ("ACTIVE", "DISABLED")
    audit = AuditLog.objects.filter(pk=int(event_key.split(":")[2])).first()
    if (audit is None or audit.result != Result.SUCCESS or audit.scope != Scope.PLATFORM
            or audit.lab_id is not None or audit.target_type != "USER" or audit.target_id != uid
            or audit.actor_id != ctx.actor_id or audit.actor_role != ctx.actor_role
            or audit.request_id != ctx.request_id or audit.occurred_at != ctx.now
            or audit.action != fields["event_type"] or audit.reason_code != ""
            or audit.before_data != {"status": before} or audit.after_data != {"status": after}):
        raise NotificationContractError("Account audit binding mismatch.")


def _validate_new_recipients(ids, event, fields, event_key, ctx):
    if fields["event_type"] in _GOVERNANCE:
        return _validate_governance(ids, fields, ctx)
    if event.target_type == "USER":
        return _validate_account_event(fields, event_key, ctx)
    lab_id = fields["lab_id"]
    if lab_id is not None and not Lab.objects.filter(pk=lab_id).exists():
        raise NotificationContractError("Notification laboratory does not exist.")
    if event.target_type in {"LAB_MEMBERSHIP", "LEAVE_REQUEST"}:
        _validate_m3_target(ids, fields, ctx)
    subject_id = None
    event_type = fields["event_type"]
    if event_type in _RESERVATION_EVENTS or event_type in _ANOMALY_EVENTS:
        subject_id = _reservation_owner(event_type, event_key, lab_id, fields["target_id"])
        if event.recipient_kind is RecipientKind.LAB_LEADER and subject_id in ids:
            raise NotificationContractError("The owner cannot receive the leader notification.")
    elif event_type == "FAULT_SUSPECTED":
        _validate_fault_report(lab_id, fields["target_id"])
    elif event.target_type == "EQUIPMENT_POLICY_REQUEST":
        subject_id = EquipmentPolicyRequest.objects.filter(
            pk=fields["target_id"], lab_id=lab_id, status=event.request_status,
        ).values_list("requested_by_id", flat=True).first()
        if subject_id is None:
            raise NotificationContractError("Equipment policy request does not match scope or state.")
        if event.recipient_kind is RecipientKind.LAB_LEADER and subject_id in ids:
            raise NotificationContractError("The applicant cannot receive a review request.")
    elif event_type in _QUAL_TERMINAL_STATES:
        subject_id = _qualification_subject(fields, ctx)
    elif fields["event_type"] in _QUAL_REQUEST_STATES:
        subject_id = QualificationRequest.objects.filter(
            pk=fields["target_id"], status=_QUAL_REQUEST_STATES[fields["event_type"]],
            beneficiary_membership__lab_id=lab_id, category__lab_id=lab_id,
            requested_by_id=F("beneficiary_membership__user_id"),
        ).values_list("requested_by_id", flat=True).first()
        if subject_id is None:
            raise NotificationContractError("Qualification request does not match applicant, scope or state.")
    elif fields["event_type"] == "QUALIFICATION_GRANTED":
        # A later rejoin must not make an earlier membership's grant deliverable.
        if len(ids) != 1 or not Qualification.objects.filter(
            pk=fields["target_id"], status=Qualification.Status.ACTIVE,
            membership__lab_id=lab_id, category__lab_id=lab_id,
            membership__user_id=ids[0], membership__status=LabMembership.Status.ACTIVE,
        ).exists():
            raise NotificationContractError("Qualification does not match beneficiary, scope or state.")
    else:
        subject_id = _validate_org_target(event, lab_id, fields["target_id"])
    users = User.objects.in_bulk(ids)
    if len(users) != len(ids):
        raise NotificationContractError("Notification recipient does not exist.")
    for user in users.values():
        if event.recipient_kind is RecipientKind.PLATFORM_ADMIN:
            if user.account_type != User.AccountType.ADMIN or not user.is_active:
                raise NotificationContractError("An active platform admin is required.")
            continue
        if user.account_type != User.AccountType.BUSINESS:
            raise NotificationContractError("A business account is required.")
        try:
            if event.recipient_kind is RecipientKind.LAB_LEADER:
                require_lab_leader(user.pk, lab_id)
            elif event.recipient_kind is RecipientKind.LAB_MEMBER:
                require_lab_member(user.pk, lab_id)
            elif subject_id is not None and user.pk != subject_id:
                raise NotificationContractError("Notification recipient is not the event subject.")
        except (AccessDenied, ResourceNotFound):
            raise NotificationContractError("Recipient lacks the required local role.") from None


def _require_same_event(notification, event_key, fields):
    if fields["event_type"] == "RESERVATION_CANCELLED" and notification.content != fields["content"]:
        # Only the two fixed renderings of the same verified cancellation may coexist.
        if {notification.content, fields["content"]} == {
            EVENTS["RESERVATION_CANCELLED"].content, _LEAVE_CANCELLATION,
        } and Reservation.objects.filter(
            pk=fields["target_id"], membership__lab_id=fields["lab_id"],
            membership__user_id=notification.recipient_id, status=Reservation.Status.CANCELLED,
            cancel_reason="LEAVE_APPROVED",
        ).exists():
            fields = {**fields, "content": notification.content}
    if notification.event_key != event_key or any(
        getattr(notification, name) != value for name, value in fields.items()
    ):
        raise NotificationEventConflict("Notification key is already bound to a different event.")


def create_notification(
    *, recipient_id, event_type, event_key, data, ctx, target_type=None, target_id=None
) -> Notification:
    """Write a required notification inside the caller's locked business transaction."""
    return create_notifications(
        recipient_ids=(recipient_id,), event_type=event_type, event_key=event_key, data=data,
        ctx=ctx, target_type=target_type, target_id=target_id,
    )[0]


def create_notifications(
    *, recipient_ids, event_type, event_key, data, ctx, target_type=None, target_id=None
) -> list[Notification]:
    """Return one notification per recipient, in first-occurrence order.

    The workflow authenticates and authorizes the event, binds objects to recipients,
    and acquires any needed row locks before calling this service.
    """
    with business_savepoint():
        ids = _recipient_ids(recipient_ids)
        event, fields = _event_fields(event_type, event_key, data, ctx, target_type, target_id)
        if event_type in _QUAL_TERMINAL_STATES and len(ids) != 1:
            raise NotificationContractError("A qualification change requires exactly one subject.")
        if target_type == "USER" and (ids != [target_id] or ctx.event_key != event_key):
            raise NotificationContractError("Account recipient or context key mismatch.")
        if event_type in _GOVERNANCE:
            _governance_key(event_type, event_key, ctx, target_id)
            if not ids or (event_type != "LAB_DISSOLVED" and len(ids) != 1):
                raise NotificationContractError("Invalid governance recipient count.")
        elif not ids:
            return []
        elif target_type in {"LAB_MEMBERSHIP", "LEAVE_REQUEST"}:
            canonical = f"{target_type.lower()}:{target_id}:1:{event_type.lower()}"
            if event_key != canonical or ctx.event_key != canonical:
                raise NotificationContractError("Invalid membership or leave event key.")
        if data:
            owner = _reservation_owner(event_type, event_key, ctx.lab_id, target_id)
            if ids != [owner] or not Reservation.objects.filter(
                pk=target_id, cancel_reason="LEAVE_APPROVED",
            ).exists():
                raise NotificationContractError("Invalid leave cancellation binding.")
        existing = {
            row.recipient_id: row
            for row in Notification.objects.filter(recipient_id__in=ids, event_key=event_key)
        }
        for row in existing.values():
            _require_same_event(row, event_key, fields)
        pending_ids = [user_id for user_id in ids if user_id not in existing]
        if pending_ids:
            if event_type == "LAB_DISSOLVED":
                actual = set(_dissolved_members(ctx).values_list("user_id", flat=True))
                if set(ids) != actual:
                    raise NotificationContractError("Dissolution recipient set changed.")
            _validate_new_recipients(pending_ids, event, fields, event_key, ctx)
        for user_id in pending_ids:
            row, created = Notification.objects.get_or_create(
                recipient_id=user_id, event_key=event_key,
                defaults={**fields, "created_at": ctx.now},
            )
            if not created:
                _require_same_event(row, event_key, fields)
            existing[user_id] = row
        return [existing[user_id] for user_id in ids]
