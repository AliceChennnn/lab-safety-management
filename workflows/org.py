"""Foreground laboratory application workflows. Only trusted entry points supply RequestContext."""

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
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, ExpectedBusinessError, InvalidInput,
    PostCommitError, ServiceUnavailable, StateConflict,
)
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from notice import services as notice
from org import services as org
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership, LabRequestStatus
from org.permissions import require_lab_leader

from .org_context import OperationEvidence, OrgOperation, PreparedOperation, prepare_operation_context


def _record_unsuccessful(request_ctx, action, evidence, prepared, error):
    # Called only after leaving the outer transaction. A failed submission has no durable target.
    if evidence.receipt is not None and evidence.receipt.outcome is not TransactionOutcome.ROLLED_BACK:
        return
    identity = evidence.identity
    target_id = None
    target_type = None
    if identity is None or isinstance(error, AuthRequired):
        identity = DeniedAuditContext(
            actor_id=None, actor_role=ActorRole.ANONYMOUS, scope=Scope.PLATFORM, lab_id=None,
            now=timezone.now(), request_id=request_ctx.request_id, source_ip=request_ctx.source_ip,
        )
    elif prepared is not None and prepared.request_id is not None:
        target_id = prepared.request_id
        if prepared.ctx.scope is Scope.LAB:
            identity = replace(
                identity, actor_role=prepared.ctx.actor_role, scope=Scope.LAB, lab_id=prepared.ctx.lab_id
            )
            target_type = "LAB_JOIN_REQUEST"
        else:
            target_type = "LAB_CREATION_REQUEST"

    if isinstance(error, ExpectedBusinessError):
        result, reason = Result.DENIED, error.code
    elif isinstance(error, TransactionManagementError):
        result, reason = Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR"
    else:
        result, reason = Result.FAILED, "SERVICE_UNAVAILABLE"
    audit.record_denial(
        ctx=identity, action=action, result=result, reason_code=reason,
        target_type=target_type, target_id=target_id,
    )


def _complete(prepared: PreparedOperation, action: Action, result):
    request, notice_ctx = prepared.persisted_outcome(result)
    audit_ctx = prepared.ctx
    if isinstance(request, LabJoinRequest):
        target_type = "LAB_JOIN_REQUEST"
        if action is Action.LAB_JOIN_SUBMITTED:
            audit_ctx = replace(audit_ctx, scope=Scope.LAB, lab_id=request.lab_id)
    else:
        target_type = "LAB_CREATION_REQUEST"

    before = {"status": LabRequestStatus.PENDING} if prepared.request_id is not None else None
    after = {"status": request.status}
    if action is Action.LAB_CREATION_APPROVED:
        after["created_lab_id"] = request.created_lab_id
    elif action is Action.LAB_JOIN_APPROVED:
        after["created_membership_id"] = request.created_membership_id

    log = audit.record_event(
        ctx=audit_ctx, action=action, target_type=target_type, target_id=request.pk,
        result=Result.SUCCESS, before_data=before, after_data=after,
    )
    if log is None:
        raise ServiceUnavailable()
    notifications = notice.create_notifications(
        recipient_ids=prepared.recipient_ids, event_type=action.value, event_key=notice_ctx.event_key,
        data={}, ctx=notice_ctx, target_type=target_type, target_id=request.pk,
    )
    if tuple(row.recipient_id for row in notifications) != prepared.recipient_ids:
        raise notice.NotificationContractError("Incomplete ORG notification delivery.")
    return request


def _run(request_ctx, operation, action, service, *, lab_id=None, request_id=None, **fields):
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    evidence = OperationEvidence()
    prepared = None
    try:
        with prepare_operation_context(
            request_ctx, operation=operation, lab_id=lab_id, request_id=request_id,
            foreground=True, evidence=evidence,
        ) as prepared:
            with business_savepoint():
                if not prepared.recipient_ids:
                    raise StateConflict()
                if prepared.request_id is not None:
                    fields["request_id"] = prepared.request_id
                elif operation is OrgOperation.SUBMIT_JOIN:
                    fields["lab_id"] = prepared.lab_id
                result = service(ctx=prepared.ctx, **fields)
                return _complete(prepared, action, result)
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        if isinstance(error, TransactionManagementError) and evidence.receipt is None:
            # A nested caller still owns its transaction. There is no independent write here.
            raise
        # Denial logging is independent and must never replace the original exception.
        with suppress(Exception):
            _record_unsuccessful(request_ctx, action, evidence, prepared, error)
        raise


def submit_lab_creation_request(
    *, request_ctx: RequestContext, proposed_name: str, proposed_description: str = ""
) -> LabCreationRequest:
    return _run(
        request_ctx, OrgOperation.SUBMIT_CREATION, Action.LAB_CREATION_SUBMITTED,
        org.submit_lab_creation_request, proposed_name=proposed_name, proposed_description=proposed_description,
    )


def approve_lab_creation_request(*, request_ctx: RequestContext, request_id: int) -> LabCreationRequest:
    return _run(
        request_ctx, OrgOperation.REVIEW_CREATION, Action.LAB_CREATION_APPROVED,
        org.approve_lab_creation_request, request_id=request_id,
    )


def reject_lab_creation_request(
    *, request_ctx: RequestContext, request_id: int, review_reason: str
) -> LabCreationRequest:
    return _run(
        request_ctx, OrgOperation.REVIEW_CREATION, Action.LAB_CREATION_REJECTED,
        org.reject_lab_creation_request, request_id=request_id, review_reason=review_reason,
    )


def submit_lab_join_request(*, request_ctx: RequestContext, lab_id: int) -> LabJoinRequest:
    return _run(
        request_ctx, OrgOperation.SUBMIT_JOIN, Action.LAB_JOIN_SUBMITTED,
        org.submit_lab_join_request, lab_id=lab_id,
    )


def approve_lab_join_request(
    *, request_ctx: RequestContext, lab_id: int, request_id: int
) -> LabJoinRequest:
    return _run(
        request_ctx, OrgOperation.REVIEW_JOIN, Action.LAB_JOIN_APPROVED,
        org.approve_lab_join_request, lab_id=lab_id, request_id=request_id,
    )


def reject_lab_join_request(
    *, request_ctx: RequestContext, lab_id: int, request_id: int, review_reason: str
) -> LabJoinRequest:
    return _run(
        request_ctx, OrgOperation.REVIEW_JOIN, Action.LAB_JOIN_REJECTED,
        org.reject_lab_join_request, lab_id=lab_id, request_id=request_id, review_reason=review_reason,
    )


def edit_lab_description(*, request_ctx: RequestContext, lab_id: int, description: str) -> Lab:
    if not isinstance(request_ctx, RequestContext):
        raise InvalidInput()
    org._validate_id(lab_id)
    action = Action.LAB_DESCRIPTION_EDITED
    evidence = OperationEvidence()
    try:
        with business_transaction(lab_ids=(lab_id,), request_id=request_ctx.request_id) as receipt:
            evidence.receipt = receipt
            lock_users(user_ids=(request_ctx.actor_id,))
            lock_session(request_ctx)
            lab = Lab.objects.select_for_update().filter(pk=lab_id).first()
            list(LabMembership.objects.select_for_update().filter(
                lab_id=lab_id, user_id=request_ctx.actor_id, status=LabMembership.Status.ACTIVE,
            ).order_by("pk").values_list("pk", flat=True))
            now = timezone.now()
            user = revalidate_session(request_ctx, now=now)
            role = ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN else ActorRole.BUSINESS_USER
            evidence.identity = DeniedAuditContext(
                user.pk, role, Scope.PLATFORM, None, now, request_ctx.request_id, request_ctx.source_ip,
            )
            if user.account_type != User.AccountType.BUSINESS:
                raise AccessDenied()
            require_lab_leader(user.pk, lab_id)
            ctx = OperationContext(user.pk, ActorRole.LEADER, Scope.LAB, lab_id, now,
                                   request_ctx.request_id, request_ctx.request_id, request_ctx.source_ip)
            with business_savepoint():
                refresh_locked_session(request_ctx, now=now)
                updated = org.edit_lab_description(ctx=ctx, description=description)
                if lab.description == updated.description:
                    return updated
                log = audit.record_event(
                    ctx=ctx, action=action, target_type="LAB", target_id=lab_id, result=Result.SUCCESS,
                    after_data={"changed_fields": ["description"]},
                )
                if log is None:
                    raise ServiceUnavailable()
                return updated
    except (CommitOutcomeUnknown, PostCommitError):
        raise
    except Exception as error:
        if not (isinstance(error, TransactionManagementError) and evidence.receipt is None):
            with suppress(Exception):
                _record_unsuccessful(request_ctx, action, evidence, None, error)
        raise
