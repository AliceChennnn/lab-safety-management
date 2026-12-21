import logging
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import ip_address

from django.db import Error, connection

from common.context import AnonymousAuditContext, DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_savepoint, observed_outer_transaction
from org.models import LabRequestStatus

from .models import AuditLog, Result
from .announcement_contract import ANNOUNCEMENT_ACTIONS
from .announcement_contract import target_for as announcement_target
from .announcement_contract import validate_fields as validate_announcement_fields
from .announcement_contract import validate_payload as validate_announcement_payload
from .announcement_contract import system_created_replay_matches
from .lifecycle_contract import LIFECYCLE_ACTIONS, target_for, validate_fields, validate_payload
from .reservation_contract import RESERVATION_ACTIONS, validate_reservation_fields, validate_reservation_payload
from .usage_contract import USAGE_ACTIONS, validate_usage_fields, validate_usage_payload
from .qualification_contract import QUAL_ACTIONS
from .qualification_contract import target_for as qualification_target
from .qualification_contract import validate_fields as validate_qualification_fields
from .qualification_contract import validate_payload as validate_qualification_payload
from .qualification_lifecycle_contract import QUAL_LIFECYCLE_ACTIONS
from .qualification_lifecycle_contract import validate as validate_qualification_lifecycle
from .qualification_lifecycle_contract import validate_revocation_denial
from .fault_contract import FAULT_ACTIONS
from .fault_contract import target_for as fault_target
from .fault_contract import validate_fault_fields, validate_fault_payload

logger = logging.getLogger(__name__)


class Action(StrEnum):
    REGISTER = "AUTH_REGISTER"
    CREATE_ADMIN = "AUTH_CREATE_ADMIN"
    LOGIN = "AUTH_LOGIN"
    LOGOUT = "AUTH_LOGOUT"
    CHANGE_PASSWORD = "AUTH_CHANGE_PASSWORD"
    PROTECTED_ACCESS = "AUTH_PROTECTED_ACCESS"
    ACCOUNT_DISABLED = "ACCOUNT_DISABLED"
    ACCOUNT_RESTORED = "ACCOUNT_RESTORED"
    AUDIT_QUERIED = "AUDIT_QUERIED"
    LAB_CREATION_SUBMITTED = "LAB_CREATION_SUBMITTED"
    LAB_CREATION_APPROVED = "LAB_CREATION_APPROVED"
    LAB_CREATION_REJECTED = "LAB_CREATION_REJECTED"
    LAB_JOIN_SUBMITTED = "LAB_JOIN_SUBMITTED"
    LAB_JOIN_APPROVED = "LAB_JOIN_APPROVED"
    LAB_JOIN_REJECTED = "LAB_JOIN_REJECTED"
    LAB_JOIN_INVALIDATED = "LAB_JOIN_INVALIDATED"
    LAB_DESCRIPTION_EDITED = "LAB_DESCRIPTION_EDITED"
    EQUIPMENT_CATEGORY_CREATED = "EQUIPMENT_CATEGORY_CREATED"
    EQUIPMENT_CREATED = "EQUIPMENT_CREATED"
    EQUIPMENT_CATEGORY_EDITED = "EQUIPMENT_CATEGORY_EDITED"
    EQUIPMENT_EDITED = "EQUIPMENT_EDITED"
    EQUIPMENT_BOOKING_CLOSED = "EQUIPMENT_BOOKING_CLOSED"
    EQUIPMENT_POLICY_SUBMITTED = "EQUIPMENT_POLICY_SUBMITTED"
    EQUIPMENT_POLICY_APPROVED = "EQUIPMENT_POLICY_APPROVED"
    EQUIPMENT_POLICY_REJECTED = "EQUIPMENT_POLICY_REJECTED"
    EQUIPMENT_POLICY_INVALIDATED = "EQUIPMENT_POLICY_INVALIDATED"
    EQUIPMENT_POLICY_CHANGED = "EQUIPMENT_POLICY_CHANGED"
    EQUIPMENT_ARCHIVED = "EQUIPMENT_ARCHIVED"
    LAB_LEADER_APPOINTED = "LAB_LEADER_APPOINTED"
    LAB_LEADER_REMOVED = "LAB_LEADER_REMOVED"
    LAB_MEMBER_LEFT = "LAB_MEMBER_LEFT"
    LAB_MEMBER_REMOVED = "LAB_MEMBER_REMOVED"
    LAB_DISSOLVED = "LAB_DISSOLVED"
    LEAVE_SUBMITTED = "LEAVE_SUBMITTED"
    LEAVE_APPROVED = "LEAVE_APPROVED"
    LEAVE_AUTO_APPROVED = "LEAVE_AUTO_APPROVED"
    LEAVE_REJECTED = "LEAVE_REJECTED"
    LEAVE_WITHDRAWN = "LEAVE_WITHDRAWN"
    LEAVE_CANCELLED = "LEAVE_CANCELLED"
    LEAVE_EARLY_ENDED = "LEAVE_EARLY_ENDED"
    LEAVE_EXPIRED = "LEAVE_EXPIRED"
    LEAVE_COMPLETED = "LEAVE_COMPLETED"
    LEAVE_TERMINATED = "LEAVE_TERMINATED"
    RESERVATION_SUBMITTED = "RESERVATION_SUBMITTED"
    RESERVATION_APPROVED = "RESERVATION_APPROVED"
    RESERVATION_REJECTED = "RESERVATION_REJECTED"
    RESERVATION_CANCELLED = "RESERVATION_CANCELLED"
    RESERVATION_EXPIRED = "RESERVATION_EXPIRED"
    USAGE_STARTED = "USAGE_STARTED"
    USAGE_ENDED = "USAGE_ENDED"
    USAGE_ENDED_BY_LEADER = "USAGE_ENDED_BY_LEADER"
    USAGE_OVERDUE = "USAGE_OVERDUE"
    QUALIFICATION_SUBMITTED = "QUALIFICATION_SUBMITTED"
    QUALIFICATION_APPROVED = "QUALIFICATION_APPROVED"
    QUALIFICATION_REJECTED = "QUALIFICATION_REJECTED"
    QUALIFICATION_GRANTED = "QUALIFICATION_GRANTED"
    QUALIFICATION_EXPIRED = "QUALIFICATION_EXPIRED"
    QUALIFICATION_INVALIDATED = "QUALIFICATION_INVALIDATED"
    QUALIFICATION_REVOKED = "QUALIFICATION_REVOKED"
    QUALIFICATION_REQUEST_INVALIDATED = "QUALIFICATION_REQUEST_INVALIDATED"
    FAULT_REPORTED = "FAULT_REPORTED"
    FAULT_CLOSED = "FAULT_CLOSED"
    FAULT_CONFIRMED = "FAULT_CONFIRMED"
    FAULT_DISMISSED = "FAULT_DISMISSED"
    FAULT_RESOLVED = "FAULT_RESOLVED"
    FAULT_SCRAPPED = "FAULT_SCRAPPED"
    EQUIPMENT_BOOKING_REOPENED = "EQUIPMENT_BOOKING_REOPENED"
    USAGE_ANOMALY_MARKED = "USAGE_ANOMALY_MARKED"
    ANNOUNCEMENT_PUBLISHED = "ANNOUNCEMENT_PUBLISHED"
    ANNOUNCEMENT_EDITED = "ANNOUNCEMENT_EDITED"
    ANNOUNCEMENT_WITHDRAWN = "ANNOUNCEMENT_WITHDRAWN"
    SYSTEM_ANNOUNCEMENT_CREATED = "SYSTEM_ANNOUNCEMENT_CREATED"


_POLICY_STATUS = {
    Action.EQUIPMENT_POLICY_SUBMITTED: "PENDING",
    Action.EQUIPMENT_POLICY_APPROVED: "APPROVED",
    Action.EQUIPMENT_POLICY_REJECTED: "REJECTED",
    Action.EQUIPMENT_POLICY_INVALIDATED: "INVALIDATED",
}
_EQUIP_TARGETS = {
    Action.EQUIPMENT_CATEGORY_CREATED: "EQUIPMENT_CATEGORY",
    Action.EQUIPMENT_CATEGORY_EDITED: "EQUIPMENT_CATEGORY",
    Action.EQUIPMENT_CREATED: "EQUIPMENT",
    Action.EQUIPMENT_EDITED: "EQUIPMENT",
    Action.EQUIPMENT_BOOKING_CLOSED: "EQUIPMENT",
    Action.EQUIPMENT_ARCHIVED: "EQUIPMENT",
    Action.EQUIPMENT_POLICY_CHANGED: "EQUIPMENT_CATEGORY",
    **{action: "EQUIPMENT_POLICY_REQUEST" for action in _POLICY_STATUS},
}


_C08_TARGETS = {
    Action.FAULT_REPORTED: "FAULT_REPORT",
    Action.USAGE_ANOMALY_MARKED: "USAGE_RECORD",
}


@dataclass(frozen=True)
class _OrgAction:
    scope: Scope
    role: ActorRole
    status: LabRequestStatus
    approval_id_field: str | None = None

    @property
    def target_type(self) -> str:
        return "LAB_CREATION_REQUEST" if self.scope is Scope.PLATFORM else "LAB_JOIN_REQUEST"


_ORG_ACTIONS = {
    Action.LAB_CREATION_SUBMITTED: _OrgAction(Scope.PLATFORM, ActorRole.BUSINESS_USER, LabRequestStatus.PENDING),
    Action.LAB_CREATION_APPROVED: _OrgAction(
        Scope.PLATFORM, ActorRole.PLATFORM_ADMIN, LabRequestStatus.APPROVED, "created_lab_id",
    ),
    Action.LAB_CREATION_REJECTED: _OrgAction(Scope.PLATFORM, ActorRole.PLATFORM_ADMIN, LabRequestStatus.REJECTED),
    Action.LAB_JOIN_SUBMITTED: _OrgAction(Scope.LAB, ActorRole.BUSINESS_USER, LabRequestStatus.PENDING),
    Action.LAB_JOIN_APPROVED: _OrgAction(
        Scope.LAB, ActorRole.LEADER, LabRequestStatus.APPROVED, "created_membership_id",
    ),
    Action.LAB_JOIN_REJECTED: _OrgAction(Scope.LAB, ActorRole.LEADER, LabRequestStatus.REJECTED),
}
_BUSINESS_FAILURE_REASONS = {"SERVICE_UNAVAILABLE", "TRANSACTION_MANAGEMENT_ERROR"}
_BUSINESS_DENIAL_REASONS = {"AUTH_REQUIRED", "PERMISSION_DENIED", "RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT"}
# C workflow action rows exclude auth/permission: those are represented by
# PROTECTED_ACCESS at the protected boundary instead of duplicated per action.
_C08_DENIAL_REASONS = {"RESOURCE_NOT_FOUND", "INVALID_INPUT", "STATE_CONFLICT"}


_REASONS = {
    (Action.REGISTER, Result.DENIED): {"STATE_CONFLICT", "INVALID_INPUT"},
    (Action.LOGIN, Result.DENIED): {"LOGIN_REJECTED", "LOGIN_LOCKED", "ACCOUNT_DISABLED", "WRONG_ENTRY"},
    (Action.CHANGE_PASSWORD, Result.DENIED): {"INVALID_INPUT"},
    (Action.PROTECTED_ACCESS, Result.DENIED): {"AUTH_REQUIRED", "PERMISSION_DENIED"},
}
_QUERY_ACTIONS = {Action.AUDIT_QUERIED}
_ACCOUNT_TRANSITIONS = {
    Action.ACCOUNT_DISABLED: ("ACTIVE", "DISABLED"),
    Action.ACCOUNT_RESTORED: ("DISABLED", "ACTIVE"),
}


def _valid_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


def _validate_org_fields(ctx, rule, result, reason_code, target_id):
    if result == Result.SUCCESS:
        if ctx.scope is not rule.scope or ctx.actor_role is not rule.role or reason_code not in (None, ""):
            raise ValueError("Invalid scope, actor role or reason for successful ORG audit event.")
    else:
        if ctx.scope not in (Scope.PLATFORM, rule.scope):
            raise ValueError("This ORG action does not allow the supplied denial scope.")
        if ctx.actor_role is ActorRole.ANONYMOUS and target_id is not None:
            raise ValueError("Anonymous ORG denial must omit its target.")
        allowed_reasons = _BUSINESS_DENIAL_REASONS if result == Result.DENIED else _BUSINESS_FAILURE_REASONS
        if reason_code not in allowed_reasons:
            raise ValueError("Reason is not allowed for this ORG audit action and result.")


def _validate_org_payload(rule, before_data, after_data):
    expected_before = None if rule.status == LabRequestStatus.PENDING else {"status": LabRequestStatus.PENDING}
    if (before_data is not None and type(before_data) is not dict) or before_data != expected_before:
        raise ValueError("Invalid previous status for this ORG audit action.")
    if type(after_data) is not dict or after_data.get("status") != rule.status:
        raise ValueError("Invalid resulting status for this ORG audit action.")
    extra_fields = after_data.keys() - {"status"}
    if extra_fields and (
        extra_fields != {rule.approval_id_field} or rule.approval_id_field is None
        or not _valid_id(after_data[rule.approval_id_field])
    ):
        raise ValueError("Invalid payload fields for this ORG audit action.")


def _validate_auth_fields(ctx, action, result, reason_code, target_id):
    if ctx.scope is not Scope.PLATFORM:
        raise ValueError("This action requires platform scope.")
    account_transition = _ACCOUNT_TRANSITIONS.get(action)
    if result == Result.SUCCESS:
        if not isinstance(ctx, OperationContext) or reason_code or action is Action.PROTECTED_ACCESS:
            raise ValueError("Invalid context or reason for successful audit event.")
        roles = (ActorRole.BUSINESS_USER, ActorRole.PLATFORM_ADMIN)
        if action is Action.REGISTER:
            roles = (ActorRole.BUSINESS_USER,)
        elif action is Action.CREATE_ADMIN:
            roles = (ActorRole.SYSTEM,)
        elif account_transition is not None:
            roles = (ActorRole.PLATFORM_ADMIN,)
        if ctx.actor_role not in roles:
            raise ValueError("Invalid actor role for successful audit event.")
        if (action is not Action.CREATE_ADMIN and account_transition is None
                and target_id != ctx.actor_id):
            raise ValueError("Target must be the authenticated account.")
    else:
        if account_transition is not None:
            allowed = _BUSINESS_DENIAL_REASONS if result == Result.DENIED else _BUSINESS_FAILURE_REASONS
            if reason_code not in allowed:
                raise ValueError("Reason is not allowed for this account management event.")
            return
        if reason_code not in _REASONS.get((action, result), ()) and not (
            result == Result.FAILED and reason_code == "SERVICE_UNAVAILABLE"
        ):
            raise ValueError("Reason is not allowed for this audit action and result.")


def _validate_account_payload(action, before_data, after_data):
    old_status, new_status = _ACCOUNT_TRANSITIONS[action]
    if before_data != {"status": old_status} or after_data != {"status": new_status}:
        raise ValueError("Invalid account status transition snapshot.")


def _validate_query_fields(ctx, action, result, reason_code):
    if action not in _QUERY_ACTIONS or result != Result.SUCCESS or reason_code:
        raise ValueError("Audit query access is a successful event without a failure reason.")
    if not isinstance(ctx, OperationContext):
        raise ValueError("Audit query access requires an operation context.")
    if ctx.scope is Scope.PLATFORM:
        if ctx.actor_role is not ActorRole.PLATFORM_ADMIN or ctx.lab_id is not None:
            raise ValueError("Platform audit query requires a platform administrator.")
    elif ctx.scope is Scope.LAB:
        if ctx.actor_role is not ActorRole.LEADER or not _valid_id(ctx.lab_id):
            raise ValueError("Lab audit query requires the current local leader scope.")
    else:
        raise ValueError("Invalid audit query scope.")


def _validate_query_payload(action, before_data, after_data):
    if action not in _QUERY_ACTIONS:
        raise ValueError("Not an audit query action.")
    if before_data is not None or not isinstance(after_data, dict):
        raise ValueError("Invalid audit query payload.")
    if set(after_data) != {"returned_count"}:
        raise ValueError("Audit query payload may only contain returned_count.")
    count = after_data["returned_count"]
    if type(count) is not int or isinstance(count, bool) or not 0 <= count <= 100:
        raise ValueError("Invalid audit query result count.")


def _fields(ctx, action, result, reason_code, target_type, target_id):
    org_rule = _ORG_ACTIONS.get(action)
    if action in QUAL_LIFECYCLE_ACTIONS:
        if result != Result.SUCCESS or not isinstance(ctx, OperationContext):
            if action is Action.QUALIFICATION_REVOKED and result != Result.SUCCESS:
                validate_revocation_denial(ctx, result, reason_code, target_id)
            else:
                raise ValueError("Qualification lifecycle actions only accept verified success events.")
        allowed_target = "QUALIFICATION_REQUEST" if action is Action.QUALIFICATION_REQUEST_INVALIDATED else "QUALIFICATION"
    elif action in QUAL_ACTIONS:
        validate_qualification_fields(ctx, action, result, reason_code, target_id)
        allowed_target = qualification_target(action)
    elif (action is Action.EQUIPMENT_POLICY_INVALIDATED and result == Result.SUCCESS
          and isinstance(ctx, OperationContext) and ctx.scope is Scope.LAB
          and ctx.actor_role in (ActorRole.MEMBER, ActorRole.LEADER, ActorRole.PLATFORM_ADMIN) and reason_code in (None, "")):
        allowed_target = "EQUIPMENT_POLICY_REQUEST"
    elif action is Action.LAB_JOIN_INVALIDATED:
        if (result != Result.SUCCESS or not isinstance(ctx, OperationContext)
                or ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
                or ctx.actor_id is None or reason_code not in (None, "")):
            raise ValueError("LAB_JOIN_INVALIDATED requires a platform admin in LAB scope.")
        allowed_target = "LAB_JOIN_REQUEST"
    elif action in _EQUIP_TARGETS:
        allowed_target = _EQUIP_TARGETS[action]
        if action is Action.EQUIPMENT_BOOKING_CLOSED:
            if (result != Result.SUCCESS or not isinstance(ctx, OperationContext)
                    or ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
                    or ctx.actor_id is None or reason_code != "LAB_DISSOLVED"):
                raise ValueError("EQUIPMENT_BOOKING_CLOSED requires a platform admin and LAB_DISSOLVED.")
        elif result == Result.SUCCESS:
            if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
                    or ctx.actor_role is not ActorRole.LEADER or reason_code not in (None, "")):
                raise ValueError("EQUIP requires an authorized local leader.")
        else:
            reasons = _BUSINESS_DENIAL_REASONS if result == Result.DENIED else _BUSINESS_FAILURE_REASONS
            if (not isinstance(ctx, DeniedAuditContext) or reason_code not in reasons
                    or ctx.scope is not Scope.PLATFORM or target_id is not None):
                raise ValueError("Invalid EQUIP denial metadata.")
    elif action in RESERVATION_ACTIONS:
        validate_reservation_fields(ctx, action, result, reason_code)
        allowed_target = "RESERVATION"
    elif action in USAGE_ACTIONS:
        validate_usage_fields(ctx, action, result, reason_code)
        allowed_target = "USAGE_RECORD"
    elif action in LIFECYCLE_ACTIONS:
        validate_fields(ctx, action, result, reason_code, target_id)
        allowed_target = target_for(action)
    elif action in FAULT_ACTIONS:
        validate_fault_fields(ctx, action, result, reason_code, target_id)
        allowed_target = fault_target(action)
    elif action in _C08_TARGETS:
        allowed_target = _C08_TARGETS[action]
        if result == Result.SUCCESS:
            if action is Action.USAGE_ANOMALY_MARKED:
                allowed_roles = (ActorRole.MEMBER, ActorRole.LEADER,
                                 ActorRole.PLATFORM_ADMIN, ActorRole.SYSTEM)
            else:
                allowed_roles = (ActorRole.MEMBER, ActorRole.LEADER)
            if (not isinstance(ctx, OperationContext) or ctx.scope is not Scope.LAB
                    or ctx.actor_role not in allowed_roles
                    or reason_code not in (None, "")):
                raise ValueError("Invalid C08 success context.")
        else:
            # Only the direct first-report entry has a user refusal path. The
            # usage anomaly marker is an internal success side effect.
            reasons = _C08_DENIAL_REASONS if result == Result.DENIED else _BUSINESS_FAILURE_REASONS
            if (action is not Action.FAULT_REPORTED
                    or not isinstance(ctx, DeniedAuditContext)
                    or ctx.scope is not Scope.PLATFORM or ctx.lab_id is not None
                    or ctx.actor_id is None
                    or ctx.actor_role not in (ActorRole.BUSINESS_USER, ActorRole.MEMBER, ActorRole.LEADER)
                    or target_id is not None or reason_code not in reasons):
                raise ValueError("Invalid C08 denial metadata.")
    elif action in _QUERY_ACTIONS:
        _validate_query_fields(ctx, action, result, reason_code)
        allowed_target = ""
    elif action in ANNOUNCEMENT_ACTIONS:
        validate_announcement_fields(ctx, action, result, reason_code, target_id)
        allowed_target = announcement_target(action)
    elif org_rule is None:
        _validate_auth_fields(ctx, action, result, reason_code, target_id)
        allowed_target = "USER"
    else:
        _validate_org_fields(ctx, org_rule, result, reason_code, target_id)
        allowed_target = org_rule.target_type
    target_type = target_type or ""
    if target_type or target_id is not None:
        if action is Action.PROTECTED_ACCESS or not _valid_id(target_id):
            raise ValueError("Target is not allowed for this audit action.")
        if action is Action.EQUIPMENT_POLICY_CHANGED:
            if target_type not in ("EQUIPMENT_CATEGORY", "EQUIPMENT"):
                raise ValueError("Target is not allowed for this audit action.")
        elif target_type != allowed_target:
            raise ValueError("Target is not allowed for this audit action.")
    elif result == Result.SUCCESS and action not in _QUERY_ACTIONS:
        raise ValueError("Success requires a target.")

    return dict(
        actor_id=ctx.actor_id, actor_role=ctx.actor_role, scope=ctx.scope, lab_id=ctx.lab_id,
        occurred_at=ctx.now, request_id=ctx.request_id, action=action, result=result,
        reason_code=reason_code or "", target_type=target_type, target_id=target_id,
        source_ip=str(ip_address(ip_address(ctx.source_ip).packed)) if ctx.source_ip is not None else None,
    )


def _write_independent(fields):
    if connection.in_atomic_block:
        raise ValueError("Failure audit requires an independent write after the business transaction.")
    try:
        if not connection.get_autocommit():
            raise ValueError("Failure audit requires autocommit.")
        return AuditLog.objects.create(**fields)
    except Error:
        logger.error("AUDIT_STORAGE_FAILED action=%s", fields["action"])
        return None


def record_event(*, ctx, action, target_type, target_id, result, reason_code=None,
                 before_data=None, after_data=None):
    """Write a success within its caller's transaction or an independently confirmed failure."""
    if not isinstance(ctx, (OperationContext, AnonymousAuditContext)):
        raise ValueError("A verified operation or anonymous login context is required.")
    action, result = Action(action), Result(result)
    anonymous_login = action is Action.LOGIN and result != Result.SUCCESS
    if isinstance(ctx, AnonymousAuditContext) != anonymous_login:
        raise ValueError("Anonymous audit context is required only for unsuccessful login attempts.")
    if action in _QUERY_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Audit query access must use a successful event.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_query_payload(action, before_data, after_data)
        audit_fields = {**fields, "before_data": before_data, "after_data": after_data}
        if connection.in_atomic_block:
            return AuditLog.objects.create(**audit_fields)
        # HEAD and non-document GET requests do not enter the foreground
        # session-refresh transaction. The access event is the only write, so
        # give it its own observed audit transaction instead of skipping it.
        with observed_outer_transaction(request_id=ctx.request_id):
            return AuditLog.objects.create(**audit_fields)
    if action in QUAL_LIFECYCLE_ACTIONS:
        validate_qualification_lifecycle(ctx, action, result, reason_code, before_data, after_data)
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in QUAL_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful qualification events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_qualification_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action is Action.LAB_JOIN_INVALIDATED:
        if result != Result.SUCCESS:
            raise ValueError("LAB_JOIN_INVALIDATED only accepts verified success.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_lab_join_invalidated_payload(before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in _EQUIP_TARGETS:
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_equipment_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in RESERVATION_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful reservation events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_reservation_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in USAGE_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful usage events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_usage_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in LIFECYCLE_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful lifecycle events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_payload(ctx, action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in FAULT_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Fault lifecycle actions only accept verified success.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_fault_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in _C08_TARGETS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful C08 events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_c08_payload(ctx, action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in ANNOUNCEMENT_ACTIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful announcement events must use the protected denial boundary.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        validate_announcement_payload(action, before_data, after_data)
        with business_savepoint():
            if action == Action.SYSTEM_ANNOUNCEMENT_CREATED:
                existing_rows = list(AuditLog.objects.filter(
                    action=action,
                    target_type=fields["target_type"],
                    target_id=fields["target_id"],
                ).order_by("pk"))
                if existing_rows:
                    if not all(
                        system_created_replay_matches(row, lab_id=fields["lab_id"])
                        for row in existing_rows
                    ):
                        raise ValueError("Conflicting system announcement audit record.")
                    return existing_rows[0]
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    if action in _ACCOUNT_TRANSITIONS:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful account events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_account_payload(action, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)
    org_rule = _ORG_ACTIONS.get(action)
    if org_rule is not None:
        if result != Result.SUCCESS:
            raise ValueError("Unsuccessful ORG audit events must use record_denial.")
        fields = _fields(ctx, action, result, reason_code, target_type, target_id)
        _validate_org_payload(org_rule, before_data, after_data)
        with business_savepoint():
            return AuditLog.objects.create(**fields, before_data=before_data, after_data=after_data)

    if any(value is not None and (type(value) is not dict or value)
           for value in (before_data, after_data)):
        raise ValueError("This audit action does not accept payload fields.")
    fields = _fields(ctx, action, result, reason_code, target_type, target_id)
    if fields["result"] == Result.SUCCESS:
        if not connection.in_atomic_block:
            raise ValueError("Success audit requires the caller's transaction.")
        return AuditLog.objects.create(**fields)
    return _write_independent(fields)


def _validate_c08_payload(ctx, action, before_data, after_data):
    if before_data is not None or type(after_data) is not dict:
        raise ValueError("C08 requires an absent before snapshot and a structured after snapshot.")
    if action is Action.FAULT_REPORTED:
        if (after_data.keys() != {"status", "occurrence_stage"}
                or after_data["status"] != "REPORTED"
                or not isinstance(after_data["occurrence_stage"], str)
                or after_data["occurrence_stage"] not in ("BEFORE", "DURING", "AFTER", "OTHER")):
            raise ValueError("Invalid first fault report snapshot.")
        return
    if set(after_data) != {"anomaly_type"} or not isinstance(after_data["anomaly_type"], str):
        raise ValueError("Invalid usage anomaly snapshot.")
    anomaly_type = after_data["anomaly_type"]
    allowed_roles = {
        "EQUIPMENT_FAULT": (ActorRole.MEMBER, ActorRole.LEADER),
        "ACCOUNT_DISABLED": (ActorRole.PLATFORM_ADMIN,),
        "POLICY_CHANGED": (ActorRole.LEADER,),
        "QUALIFICATION_LOST": (ActorRole.LEADER, ActorRole.SYSTEM),
    }.get(anomaly_type)
    if allowed_roles is None or ctx.actor_role not in allowed_roles:
        raise ValueError("Unsupported usage anomaly type or actor role for this audit action.")


def record_denial(*, ctx, action, result, reason_code, target_type=None, target_id=None):
    """Persist verified refusal facts without using them as business authorization."""
    action, result = Action(action), Result(result)
    if not isinstance(ctx, DeniedAuditContext) or result == Result.SUCCESS:
        raise ValueError("An independently verified denial or failure is required.")
    if action is Action.LOGIN:
        raise ValueError("Login failures must use record_event with AnonymousAuditContext.")
    fields = _fields(ctx, action, result, reason_code, target_type, target_id)
    return _write_independent(fields)


def _validate_lab_join_invalidated_payload(before_data, after_data):
    if (type(before_data) is not dict or before_data != {"status": "PENDING"}
            or type(after_data) is not dict
            or after_data != {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}):
        raise ValueError("Invalid lab join invalidation snapshot.")


def _validate_policy_change_snapshot(before, after):
    if type(before) is not dict or type(after) is not dict:
        raise ValueError("Invalid policy change snapshot.")
    changed = set(before) - {"policy_version", "training_version"}
    if len(changed) != 1:
        raise ValueError("Invalid policy change snapshot.")
    field = next(iter(changed))
    if field not in ("approval_mode", "requires_qualification", "training_requirement", "category_id", "model"):
        raise ValueError("Invalid policy change snapshot.")
    before_fields = {"policy_version", field}
    if field == "training_requirement":
        before_fields.add("training_version")
    after_fields = before_fields | {"approval_method"}
    if set(before) != before_fields or set(after) != after_fields:
        raise ValueError("Invalid policy change snapshot.")
    if (not _valid_id(before["policy_version"]) or not _valid_id(after["policy_version"])
            or after["policy_version"] <= before["policy_version"]):
        raise ValueError("Invalid policy version snapshot.")
    if field == "training_requirement":
        if (not _valid_id(before["training_version"]) or not _valid_id(after["training_version"])
                or after["training_version"] <= before["training_version"]):
            raise ValueError("Invalid training version snapshot.")
    if after["approval_method"] not in ("SOLE_LEADER", "MANUAL"):
        raise ValueError("Invalid policy approval method.")
    old, new = before[field], after[field]
    if field == "approval_mode":
        if old not in ("AUTO", "MANUAL") or new not in ("AUTO", "MANUAL"):
            raise ValueError("Invalid policy approval mode snapshot.")
    elif field == "requires_qualification":
        if type(old) is not bool or type(new) is not bool:
            raise ValueError("Invalid qualification policy snapshot.")
    elif field == "category_id":
        if not _valid_id(old) or not _valid_id(new):
            raise ValueError("Invalid equipment category snapshot.")
    elif field == "model":
        if type(old) is not str or type(new) is not str or len(old) > 100 or len(new) > 100:
            raise ValueError("Invalid equipment model snapshot.")
    elif field == "training_requirement":
        if (type(old) is not str or type(new) is not str or len(old) > 2000 or len(new) > 2000
                or not new.strip()):
            raise ValueError("Invalid training requirement snapshot.")
    if old == new:
        raise ValueError("Policy change snapshot must record an actual change.")


def _validate_equipment_payload(action, before, after):
    if action is Action.EQUIPMENT_ARCHIVED:
        if (before != {"status": "AVAILABLE"} or after != {"status": "ARCHIVED", "booking_open": False}):
            raise ValueError("Invalid ordinary equipment archive snapshot.")
        return
    if action is Action.EQUIPMENT_POLICY_CHANGED:
        _validate_policy_change_snapshot(before, after)
        return
    if action is Action.EQUIPMENT_BOOKING_CLOSED:
        if (type(before) is not dict or set(before) != {"booking_open"} or before["booking_open"] is not True
                or type(after) is not dict or set(after) != {"booking_open"} or after["booking_open"] is not False):
            raise ValueError("Equipment booking closure requires boolean booking_open true to false.")
        return
    status = _POLICY_STATUS.get(action)
    expected = {"status": "PENDING"} if status and status != "PENDING" else None
    if (before is not None and type(before) is not dict) or before != expected or type(after) is not dict:
        raise ValueError("Invalid EQUIP transition.")
    if status:
        fields = {"status"}
        if status == "APPROVED":
            fields.add("target_id")
            if not _valid_id(after.get("target_id")):
                raise ValueError("Approved creation requires the created object ID.")
        if after.keys() != fields or after["status"] != status:
            raise ValueError("Unexpected equipment policy outcome.")
        return

    if action in (Action.EQUIPMENT_EDITED, Action.EQUIPMENT_CATEGORY_EDITED):
        allowed = ["name", "description"]
        if action is Action.EQUIPMENT_EDITED:
            allowed.insert(1, "location")
        changed = after.get("changed_fields")
        if (after.keys() != {"changed_fields"} or type(changed) is not list
                or changed != [key for key in allowed if key in changed]):
            raise ValueError("Only ordered ordinary field names are allowed.")
        return

    reason = after.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("Missing equipment creation reason.")
    required = after.get("requires_qualification")
    if type(required) is not bool or after.get("approval_path") != ("DIRECT" if required else "SOLE_LEADER"):
        raise ValueError("Invalid equipment creation path.")
    keys = {"approval_path", "requires_qualification", "reason"}
    if action is Action.EQUIPMENT_CATEGORY_CREATED:
        keys.add("approval_mode")
        if after.get("approval_mode") not in ("AUTO", "MANUAL"):
            raise ValueError("Invalid category approval mode.")
    else:
        keys.update(("category_id", "status", "booking_open"))
        if (not _valid_id(after.get("category_id")) or after.get("status") != "AVAILABLE"
                or after.get("booking_open") is not True):
            raise ValueError("Invalid initial equipment policy.")
    if after.keys() != keys:
        raise ValueError("Unexpected creation fields.")
