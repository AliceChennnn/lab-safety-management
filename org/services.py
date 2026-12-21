from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.permissions import require_active_lab, require_lab_leader
from org.selectors import _active_lab_memberships


def _require_platform_actor(
    ctx: OperationContext, *, role: ActorRole, account_type: User.AccountType
) -> int:
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.PLATFORM or ctx.actor_role is not role:
        raise AccessDenied()

    try:
        return User.objects.values_list("pk", flat=True).get(
            pk=ctx.actor_id, is_active=True, account_type=account_type
        )
    except User.DoesNotExist:
        raise AccessDenied() from None


def _validate_id(value: int) -> None:
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidInput()


def _validated_text(model, field: str, value: str, *, required: bool = False) -> str:
    max_length = model._meta.get_field(field).max_length
    if not isinstance(value, str) or len(value) > max_length:
        raise InvalidInput()
    if required:
        value = value.strip()
        if not value:
            raise InvalidInput()
    return value


def _validated_creation_text(proposed_name: str, proposed_description: str) -> tuple[str, str]:
    return (
        _validated_text(LabCreationRequest, "proposed_name", proposed_name, required=True),
        _validated_text(LabCreationRequest, "proposed_description", proposed_description),
    )


def edit_lab_description(*, ctx: OperationContext, description: str) -> Lab:
    """Update only the description inside the authorized business transaction."""
    with business_savepoint():
        if not isinstance(ctx, OperationContext):
            raise InvalidInput()
        if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
            raise AccessDenied()
        _validate_id(ctx.lab_id)
        require_lab_leader(ctx.actor_id, ctx.lab_id)
        lab = require_active_lab(ctx.lab_id)
        description = _validated_text(Lab, "description", description)
        if "\x00" in description:
            raise InvalidInput()
        if lab.description != description:
            lab.description = description
            lab.save(update_fields=("description",))
        return lab


def _get_pending_creation_request(request_id: int) -> LabCreationRequest:
    _validate_id(request_id)
    try:
        request = LabCreationRequest.objects.get(pk=request_id)
    except LabCreationRequest.DoesNotExist:
        raise ResourceNotFound() from None
    if (
        request.status != LabCreationRequest.Status.PENDING
        or request.created_lab_id is not None
        or request.reviewed_by_id is not None
        or request.reviewed_at is not None
        or request.review_reason
    ):
        raise StateConflict()
    return request


def submit_lab_creation_request(
    *, ctx: OperationContext, proposed_name: str, proposed_description: str = ""
) -> LabCreationRequest:
    """Create a pending request after the caller locks and authenticates the actor."""
    with business_savepoint():
        applicant_id = _require_platform_actor(
            ctx, role=ActorRole.BUSINESS_USER, account_type=User.AccountType.BUSINESS
        )
        name, description = _validated_creation_text(proposed_name, proposed_description)
        return LabCreationRequest.objects.create(
            applicant_id=applicant_id,
            proposed_name=name,
            proposed_description=description,
            status=LabCreationRequest.Status.PENDING,
            created_at=ctx.now,
        )


def approve_lab_creation_request(*, ctx: OperationContext, request_id: int) -> LabCreationRequest:
    """Approve after the caller locks the reviewer, applicant, Session and request."""
    with business_savepoint():
        reviewer_id = _require_platform_actor(
            ctx, role=ActorRole.PLATFORM_ADMIN, account_type=User.AccountType.ADMIN
        )
        request = _get_pending_creation_request(request_id)
        if not User.objects.filter(
            pk=request.applicant_id, is_active=True, account_type=User.AccountType.BUSINESS
        ).exists():
            raise StateConflict()

        # Check the stored proposal, then copy the original values to the lab.
        try:
            _validated_creation_text(request.proposed_name, request.proposed_description)
        except InvalidInput:
            raise StateConflict() from None

        lab = Lab.objects.create(
            name=request.proposed_name,
            description=request.proposed_description,
            status=Lab.Status.ACTIVE,
            created_by_id=request.applicant_id,
            created_at=ctx.now,
        )
        LabMembership.objects.create(
            user_id=request.applicant_id,
            lab=lab,
            role=LabMembership.Role.LEADER,
            status=LabMembership.Status.ACTIVE,
            active_marker=1,
            joined_at=ctx.now,
        )
        request.status = LabCreationRequest.Status.APPROVED
        request.reviewed_by_id = reviewer_id
        request.reviewed_at = ctx.now
        request.created_lab = lab
        request.save(update_fields=("status", "reviewed_by", "reviewed_at", "created_lab"))
        return request


def reject_lab_creation_request(
    *, ctx: OperationContext, request_id: int, review_reason: str
) -> LabCreationRequest:
    """Record a rejection after the caller locks the reviewer, Session and request."""
    with business_savepoint():
        reviewer_id = _require_platform_actor(
            ctx, role=ActorRole.PLATFORM_ADMIN, account_type=User.AccountType.ADMIN
        )
        request = _get_pending_creation_request(request_id)
        reason = _validated_text(LabCreationRequest, "review_reason", review_reason, required=True)
        request.status = LabCreationRequest.Status.REJECTED
        request.reviewed_by_id = reviewer_id
        request.reviewed_at = ctx.now
        request.review_reason = reason
        request.save(update_fields=("status", "reviewed_by", "reviewed_at", "review_reason"))
        return request


def submit_lab_join_request(*, ctx: OperationContext, lab_id: int) -> LabJoinRequest:
    """Submit from a verified platform context after the caller acquires the required locks."""
    with business_savepoint():
        applicant_id = _require_platform_actor(
            ctx, role=ActorRole.BUSINESS_USER, account_type=User.AccountType.BUSINESS
        )
        _validate_id(lab_id)
        lab = require_active_lab(lab_id)
        if _active_lab_memberships(lab.pk).filter(user_id=applicant_id).exists():
            raise StateConflict()
        if LabJoinRequest.objects.filter(
            lab=lab, applicant_id=applicant_id, status=LabJoinRequest.Status.PENDING
        ).exists():
            raise StateConflict()
        return LabJoinRequest.objects.create(
            applicant_id=applicant_id,
            lab=lab,
            status=LabJoinRequest.Status.PENDING,
            created_at=ctx.now,
        )


def _get_pending_join_request(ctx: OperationContext, request_id: int) -> LabJoinRequest:
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
        raise AccessDenied()
    _validate_id(ctx.lab_id)
    _validate_id(request_id)
    require_lab_leader(ctx.actor_id, ctx.lab_id)
    try:
        request = LabJoinRequest.objects.get(pk=request_id, lab_id=ctx.lab_id)
    except LabJoinRequest.DoesNotExist:
        raise ResourceNotFound() from None
    if (
        request.status != LabJoinRequest.Status.PENDING
        or request.created_membership_id is not None
        or request.reviewed_by_id is not None
        or request.reviewed_at is not None
        or request.review_reason
    ):
        raise StateConflict()
    return request


def approve_lab_join_request(*, ctx: OperationContext, request_id: int) -> LabJoinRequest:
    """Approve after the caller locks the reviewer, applicant, Session and related rows."""
    with business_savepoint():
        request = _get_pending_join_request(ctx, request_id)
        if not User.objects.filter(
            pk=request.applicant_id, is_active=True, account_type=User.AccountType.BUSINESS
        ).exists():
            raise StateConflict()
        if _active_lab_memberships(request.lab_id).filter(user_id=request.applicant_id).exists():
            raise StateConflict()

        membership = LabMembership.objects.create(
            user_id=request.applicant_id,
            lab_id=request.lab_id,
            role=LabMembership.Role.MEMBER,
            status=LabMembership.Status.ACTIVE,
            active_marker=1,
            joined_at=ctx.now,
        )
        request.status = LabJoinRequest.Status.APPROVED
        request.reviewed_by_id = ctx.actor_id
        request.reviewed_at = ctx.now
        request.created_membership = membership
        request.save(update_fields=("status", "reviewed_by", "reviewed_at", "created_membership"))
        return request


def reject_lab_join_request(
    *, ctx: OperationContext, request_id: int, review_reason: str
) -> LabJoinRequest:
    """Record a formal rejection after the caller acquires the required locks."""
    with business_savepoint():
        request = _get_pending_join_request(ctx, request_id)
        reason = _validated_text(LabJoinRequest, "review_reason", review_reason, required=True)
        request.status = LabJoinRequest.Status.REJECTED
        request.reviewed_by_id = ctx.actor_id
        request.reviewed_at = ctx.now
        request.review_reason = reason
        request.save(update_fields=("status", "reviewed_by", "reviewed_at", "review_reason"))
        return request
