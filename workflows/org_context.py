"""Internal lock and identity preparation for the ORG application workflows."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum, auto

from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from accounts.services import refresh_locked_session
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import TransactionReceipt, business_transaction, lock_users
from notice.services import NotificationContractError
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership, LabRequestStatus
from org.permissions import require_active_lab, require_lab_leader
from org.selectors import get_effective_leader_user_ids


class OrgOperation(Enum):
    SUBMIT_CREATION = auto()
    REVIEW_CREATION = auto()
    SUBMIT_JOIN = auto()
    REVIEW_JOIN = auto()


def _check_target(value: int | None, *, required: bool) -> None:
    if required:
        if type(value) is not int or not 0 < value < 2**63:
            raise InvalidInput()
    elif value is not None:
        raise InvalidInput()


@dataclass(slots=True)
class OperationEvidence:
    """Per-attempt facts available even if authorization fails before yielding."""

    receipt: TransactionReceipt | None = None
    identity: DeniedAuditContext | None = None


@dataclass(frozen=True, slots=True)
class PreparedOperation:
    ctx: OperationContext
    receipt: TransactionReceipt
    recipient_ids: tuple[int, ...]
    lab_id: int | None
    request_id: int | None

    def notification_context(self, result: LabCreationRequest | LabJoinRequest) -> OperationContext:
        """Derive NOTICE metadata only from the persisted outcome of this operation."""
        return self.persisted_outcome(result)[1]

    def persisted_outcome(
        self, result: LabCreationRequest | LabJoinRequest,
    ) -> tuple[LabCreationRequest | LabJoinRequest, OperationContext]:
        """Bind the audit snapshot and NOTICE metadata to the same database row."""
        joining = self.lab_id is not None
        model = LabJoinRequest if joining else LabCreationRequest
        if not isinstance(result, model) or type(result.pk) is not int or not 0 < result.pk < 2**63:
            raise NotificationContractError("Expected a persisted ORG request.")
        rows = model.objects.filter(pk=result.pk)
        if joining:
            rows = rows.filter(lab_id=self.lab_id)
        if self.request_id is None:
            rows = rows.filter(
                applicant_id=self.ctx.actor_id, created_at=self.ctx.now, status=LabRequestStatus.PENDING
            )
        else:
            rows = rows.filter(
                pk=self.request_id, applicant_id=self.recipient_ids[0],
                reviewed_by_id=self.ctx.actor_id, reviewed_at=self.ctx.now,
                status__in=(LabRequestStatus.APPROVED, LabRequestStatus.REJECTED),
            )
        request = rows.first()
        if request is None:
            raise NotificationContractError("Request does not match the authorized operation.")
        lab_id = self.lab_id if joining else request.created_lab_id
        if not joining and (lab_id is not None) != (request.status == LabRequestStatus.APPROVED):
            raise NotificationContractError("Creation outcome has an inconsistent lab binding.")
        entity = "lab_join_request" if joining else "lab_creation_request"
        purpose = "1:submitted" if self.request_id is None else f"2:{request.status.lower()}"
        return request, replace(
            self.ctx, scope=Scope.LAB if lab_id is not None else Scope.PLATFORM,
            lab_id=lab_id, event_key=f"{entity}:{request.pk}:{purpose}",
        )


def _submission_recipients(lab_id: int | None) -> tuple[int, ...]:
    if lab_id is not None:
        return tuple(get_effective_leader_user_ids(lab_id))
    return tuple(
        User.objects.filter(is_active=True, account_type=User.AccountType.ADMIN)
        .order_by("pk").values_list("pk", flat=True)
    )


def _lock_records(lab_id, user_ids, review_rows, actor_id) -> int | None:
    """Lock applicable rows and return the scoped applicant ID for reviews."""
    if lab_id is not None:
        Lab.objects.select_for_update().filter(pk=lab_id).first()
        list(
            LabMembership.objects.select_for_update()
            .filter(lab_id=lab_id, user_id__in=user_ids, status=LabMembership.Status.ACTIVE)
            .order_by("pk").values_list("pk", flat=True)
        )
        if review_rows is None:
            list(
                LabJoinRequest.objects.select_for_update()
                .filter(lab_id=lab_id, applicant_id=actor_id, status=LabRequestStatus.PENDING)
                .values_list("pk", flat=True)
            )
    if review_rows is not None:
        return review_rows.select_for_update().first()
    return None


def _authorize(user: User, operation: OrgOperation, lab_id: int | None) -> ActorRole:
    if operation is OrgOperation.REVIEW_CREATION:
        if user.account_type != User.AccountType.ADMIN:
            raise AccessDenied()
        return ActorRole.PLATFORM_ADMIN
    if user.account_type != User.AccountType.BUSINESS:
        raise AccessDenied()
    if operation is OrgOperation.REVIEW_JOIN:
        require_lab_leader(user.pk, lab_id)
        return ActorRole.LEADER
    if operation is OrgOperation.SUBMIT_JOIN:
        require_active_lab(lab_id)
    return ActorRole.BUSINESS_USER


@contextmanager
def prepare_operation_context(
    request_ctx: RequestContext, *, operation: OrgOperation, lab_id: int | None = None,
    request_id: int | None = None, foreground: bool = False,
    evidence: OperationEvidence | None = None,
) -> Iterator[PreparedOperation]:
    """Own the outer transaction. Only trusted workflows select the operation and foreground flag."""
    if not isinstance(request_ctx, RequestContext) or not isinstance(operation, OrgOperation):
        raise InvalidInput()
    if type(foreground) is not bool:
        raise InvalidInput()
    joining = operation in (OrgOperation.SUBMIT_JOIN, OrgOperation.REVIEW_JOIN)
    reviewing = operation in (OrgOperation.REVIEW_CREATION, OrgOperation.REVIEW_JOIN)
    _check_target(lab_id, required=joining)
    _check_target(request_id, required=reviewing)

    with business_transaction(request_id=request_ctx.request_id) as receipt:
        if evidence is not None:
            evidence.receipt = receipt
            evidence.identity = None
        # Preliminary reads plan the single ordered User lock pass. Defer object errors
        # until after Session and role checks, including for missing or foreign IDs.
        review_rows = None
        if reviewing:
            if joining:
                target = LabJoinRequest.objects.filter(pk=request_id, lab_id=lab_id)
            else:
                target = LabCreationRequest.objects.filter(pk=request_id)
            review_rows = target.values_list("applicant_id", flat=True)
            candidates = tuple(review_rows)
        else:
            candidates = _submission_recipients(lab_id)

        locked = lock_users(user_ids=(request_ctx.actor_id, *candidates))
        lock_session(request_ctx)
        applicant_id = _lock_records(lab_id, locked.keys(), review_rows, request_ctx.actor_id)
        now = timezone.now()
        user = revalidate_session(request_ctx, now=now)
        if evidence is not None:
            base_role = (
                ActorRole.PLATFORM_ADMIN if user.account_type == User.AccountType.ADMIN
                else ActorRole.BUSINESS_USER
            )
            evidence.identity = DeniedAuditContext(
                actor_id=user.pk, actor_role=base_role, scope=Scope.PLATFORM, lab_id=None,
                now=now, request_id=request_ctx.request_id, source_ip=request_ctx.source_ip,
            )
        role = _authorize(user, operation, lab_id)
        if reviewing:
            if applicant_id is None:
                raise ResourceNotFound()
            recipients = (applicant_id,)
            if recipients != candidates:
                raise StateConflict()
        else:
            recipients = _submission_recipients(lab_id)
            if not set(recipients).issubset(candidates):
                # Never acquire additional User locks after the Session or business rows.
                raise StateConflict()

        local_review = operation is OrgOperation.REVIEW_JOIN
        ctx = OperationContext(
            actor_id=user.pk, actor_role=role, scope=Scope.LAB if local_review else Scope.PLATFORM,
            lab_id=lab_id if local_review else None, now=now, request_id=request_ctx.request_id,
            event_key=request_ctx.request_id, source_ip=request_ctx.source_ip,
        )
        if foreground:
            refresh_locked_session(request_ctx, now=now)
        yield PreparedOperation(ctx, receipt, recipients, lab_id, request_id)
