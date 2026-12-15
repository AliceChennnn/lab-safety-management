import re
from collections.abc import Iterable
from datetime import datetime

from django.db.models import F
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound
from common.transactions import business_savepoint
from equipment.models import EquipmentPolicyRequest
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.permissions import require_lab_leader, require_lab_member
from qualification.models import Qualification, QualificationRequest

from .events import EVENTS, Event, RecipientKind
from .models import Notification


class NotificationContractError(RuntimeError):
    """A required notification violates an internal workflow contract."""


class NotificationEventConflict(NotificationContractError):
    """An existing recipient/key pair describes a different notification."""


_EVENT_KEY = re.compile(r"[a-z][a-z0-9_]*:[1-9][0-9]*:[1-9][0-9]*:[a-z][a-z0-9_]*")


_QUAL_REQUEST_STATES = {
    "QUALIFICATION_SUBMITTED": QualificationRequest.Status.PENDING,
    "QUALIFICATION_APPROVED": QualificationRequest.Status.APPROVED,
    "QUALIFICATION_REJECTED": QualificationRequest.Status.REJECTED,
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
    if not isinstance(data, dict) or data:
        raise NotificationContractError("This notification event requires an empty data dict.")
    if (
        not isinstance(ctx, OperationContext)
        or ctx.scope is not event.scope
        or (ctx.scope is Scope.LAB and not _is_id(ctx.lab_id))
    ):
        raise NotificationContractError("Invalid scope for notification event.")
    if not isinstance(target_type, str) or target_type != event.target_type or not _is_id(target_id):
        raise NotificationContractError("Invalid target for notification event.")
    if target_type == "EQUIPMENT_POLICY_REQUEST":
        action = event_type.removeprefix("EQUIPMENT_POLICY_").lower()
        version = 1 if action == "submitted" else 2
        if event_key != f"equipment_policy_request:{target_id}:{version}:{action}":
            raise NotificationContractError("Equipment policy key does not match event and request.")
    if event_type in _QUAL_REQUEST_STATES or event_type == "QUALIFICATION_GRANTED":
        action = event_type.removeprefix("QUALIFICATION_").lower()
        version = 1 if action in ("submitted", "granted") else 2
        if event_key != f"{target_type.lower()}:{target_id}:{version}:{action}":
            raise NotificationContractError("Qualification key does not match event and target.")
    if not (0 < len(event.title) <= 100 and 0 < len(event.content) <= 2000):
        raise NotificationContractError("Notification template exceeds field limits.")
    return event, {
        "event_type": event_type,
        "lab_id": ctx.lab_id,
        "target_type": event.target_type,
        "target_id": target_id,
        "title": event.title,
        "content": event.content,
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


def _validate_new_recipients(ids, event, fields):
    lab_id = fields["lab_id"]
    if lab_id is not None and not Lab.objects.filter(pk=lab_id).exists():
        raise NotificationContractError("Notification laboratory does not exist.")
    applicant_id = None
    if event.target_type == "EQUIPMENT_POLICY_REQUEST":
        applicant_id = EquipmentPolicyRequest.objects.filter(
            pk=fields["target_id"], lab_id=lab_id, status=event.request_status,
        ).values_list("requested_by_id", flat=True).first()
        if applicant_id is None:
            raise NotificationContractError("Equipment policy request does not match scope or state.")
        if event.recipient_kind is RecipientKind.LAB_LEADER and applicant_id in ids:
            raise NotificationContractError("The applicant cannot receive a review request.")
    elif fields["event_type"] in _QUAL_REQUEST_STATES:
        applicant_id = QualificationRequest.objects.filter(
            pk=fields["target_id"], status=_QUAL_REQUEST_STATES[fields["event_type"]],
            beneficiary_membership__lab_id=lab_id, category__lab_id=lab_id,
            requested_by_id=F("beneficiary_membership__user_id"),
        ).values_list("requested_by_id", flat=True).first()
        if applicant_id is None:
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
        applicant_id = _validate_org_target(event, lab_id, fields["target_id"])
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
            elif applicant_id is not None and user.pk != applicant_id:
                raise NotificationContractError("Notification recipient is not the applicant.")
        except (AccessDenied, ResourceNotFound):
            raise NotificationContractError("Recipient lacks the required local role.") from None


def _require_same_event(notification, event_key, fields):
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
        if not ids:
            return []
        existing = {
            row.recipient_id: row
            for row in Notification.objects.filter(recipient_id__in=ids, event_key=event_key)
        }
        for row in existing.values():
            _require_same_event(row, event_key, fields)
        pending_ids = [user_id for user_id in ids if user_id not in existing]
        if pending_ids:
            _validate_new_recipients(pending_ids, event, fields)
        for user_id in pending_ids:
            row, created = Notification.objects.get_or_create(
                recipient_id=user_id, event_key=event_key,
                defaults={**fields, "created_at": ctx.now},
            )
            if not created:
                _require_same_event(row, event_key, fields)
            existing[user_id] = row
        return [existing[user_id] for user_id in ids]
