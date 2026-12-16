from common.context import OperationContext
from accounts.models import User
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.permissions import (
    ReviewAction, SoleLeaderAction, is_sole_leader_exception_applicable,
    require_cross_approval, require_lab_leader, require_lab_member,
)

from .models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from .selectors import get_equipment_in_lab


def _leader_context(ctx):
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role is not ActorRole.LEADER:
        raise AccessDenied()
    require_lab_leader(ctx.actor_id, ctx.lab_id)


def _text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit:
        raise InvalidInput()
    if required:
        value = value.strip()
        if not value:
            raise InvalidInput()
    return value


def _get_category(lab_id, category_id):
    if type(category_id) is not int or not 0 < category_id < 2**63:
        raise InvalidInput()
    try:
        return EquipmentCategory.objects.get(pk=category_id, lab_id=lab_id)
    except EquipmentCategory.DoesNotExist:
        raise ResourceNotFound() from None


def edit_equipment_details(*, ctx: OperationContext, equipment_id: int, name: str,
                           location: str, description: str) -> Equipment:
    """Edit ordinary display fields inside the caller's authorized business transaction."""
    with business_savepoint():
        _leader_context(ctx)
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能编辑。")
        equipment.name = _text(name, 100, required=True)
        equipment.location = _text(location, 100)
        equipment.description = _text(description, 2000)
        equipment.save(update_fields=("name", "location", "description"))
        return equipment


def edit_category_details(*, ctx: OperationContext, category_id: int, name: str,
                          description: str) -> EquipmentCategory:
    with business_savepoint():
        _leader_context(ctx)
        category = _get_category(ctx.lab_id, category_id)
        category.name = _text(name, 100, required=True)
        category.description = _text(description, 2000)
        category.save(update_fields=("name", "description"))
        return category


def mark_equipment_suspected_fault(*, equipment_id: int, ctx: OperationContext) -> Equipment:
    """Close booking after the caller creates the first open fault in the same transaction."""
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
        raise AccessDenied()

    with business_savepoint():
        membership = require_lab_member(ctx.actor_id, ctx.lab_id)
        if ctx.actor_role.value != membership.role:
            raise AccessDenied()
        equipment = get_equipment_in_lab(ctx.lab_id, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能报告新故障。")
        equipment.status = Equipment.Status.SUSPECTED_FAULT
        equipment.booking_open = False
        equipment.save(update_fields=["status", "booking_open"])
        return equipment


def _category_fields(data):
    if not isinstance(data, dict) or data.keys() != {
        "name", "requires_qualification", "description", "approval_mode", "training_requirement",
    }:
        raise InvalidInput()
    if (type(data["requires_qualification"]) is not bool
            or data["approval_mode"] not in EquipmentCategory.ApprovalMode.values):
        raise InvalidInput()
    return {
        "name": _text(data["name"], 100, required=True),
        "requires_qualification": data["requires_qualification"],
        "approval_mode": data["approval_mode"],
        "description": _text(data["description"], 2000),
        "training_requirement": _text(data["training_requirement"], 2000),
    }


def _equipment_fields(data):
    if not isinstance(data, dict) or data.keys() != {
        "category_id", "name", "asset_code", "model", "location", "description",
    }:
        raise InvalidInput()
    category_id = data["category_id"]
    if type(category_id) is not int or not 0 < category_id < 2**63:
        raise InvalidInput()
    code = _text(data["asset_code"], 64)
    if not code or code != code.strip():
        raise InvalidInput("资产编号不能为空或含首尾空白。")
    return {
        "category_id": category_id,
        "asset_code": code,
        "name": _text(data["name"], 100, required=True),
        "model": _text(data["model"], 100),
        "location": _text(data["location"], 100),
        "description": _text(data["description"], 2000),
    }


def _check_asset(lab_id, code):
    if Equipment.objects.filter(lab_id=lab_id, asset_code=code).exists():
        raise StateConflict("该实验室的资产编号已使用。")


def _sole(ctx, action):
    return is_sole_leader_exception_applicable(
        lab_id=ctx.lab_id, actor_user_id=ctx.actor_id, requester_user_id=ctx.actor_id, action=action,
    )


def create_category(*, ctx: OperationContext, name: str, requires_qualification: bool, reason: str,
                    approval_mode: str = EquipmentCategory.ApprovalMode.AUTO, description: str = "",
                    training_requirement: str = "") -> EquipmentCategory | EquipmentPolicyRequest:
    with business_savepoint():
        _leader_context(ctx)
        reason = _text(reason, 500, required=True)
        fields = _category_fields({
            "name": name, "requires_qualification": requires_qualification, "approval_mode": approval_mode,
            "description": description, "training_requirement": training_requirement,
        })
        if requires_qualification or _sole(ctx, SoleLeaderAction.CREATE_NO_QUALIFICATION_CATEGORY):
            return EquipmentCategory.objects.create(lab_id=ctx.lab_id, **fields)
        return EquipmentPolicyRequest.objects.create(
            lab_id=ctx.lab_id, requested_by_id=ctx.actor_id, created_at=ctx.now, reason=reason,
            request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY, proposed_changes=fields,
        )


def add_equipment(*, ctx: OperationContext, category_id: int, name: str, asset_code: str, reason: str,
                  model: str = "", location: str = "", description: str = "") -> Equipment | EquipmentPolicyRequest:
    with business_savepoint():
        _leader_context(ctx)
        reason = _text(reason, 500, required=True)
        fields = _equipment_fields({
            "category_id": category_id, "name": name, "asset_code": asset_code,
            "model": model, "location": location, "description": description,
        })
        category = _get_category(ctx.lab_id, category_id)
        _check_asset(ctx.lab_id, asset_code)
        if category.requires_qualification or _sole(ctx, SoleLeaderAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY):
            return Equipment.objects.create(lab_id=ctx.lab_id, **fields)
        return EquipmentPolicyRequest.objects.create(
            lab_id=ctx.lab_id, requested_by_id=ctx.actor_id, created_at=ctx.now, reason=reason,
            request_type=EquipmentPolicyRequest.Kind.ADD_EQUIPMENT, target_type=EquipmentPolicyRequest.Target.EQUIPMENT,
            expected_category_version=category.policy_version, proposed_changes=fields,
        )


def invalidate_creation_requests(*, lab_id: int, requester_user_id: int) -> int:
    """Call immediately after authority loss in the same public business transaction."""
    with business_savepoint():
        for value in (lab_id, requester_user_id):
            if type(value) is not int or not 0 < value < 2**63:
                raise InvalidInput()
        try:
            require_lab_leader(requester_user_id, lab_id)
        except (AccessDenied, ResourceNotFound):
            return EquipmentPolicyRequest.objects.filter(
                lab_id=lab_id, requested_by_id=requester_user_id, status=EquipmentPolicyRequest.Status.PENDING,
            ).update(status=EquipmentPolicyRequest.Status.INVALIDATED)
        return 0


def invalidate_disabled_user_creation_requests(*, ctx: OperationContext, user_id: int) -> list[int]:
    """Invalidate a disabled BUSINESS user's pending creation requests in the caller's transaction.

    The caller holds the global lock and the actor/target User locks and has
    revalidated its session. The account must already be disabled in this transaction.
    """
    with business_savepoint():
        if not isinstance(ctx, OperationContext) or type(user_id) is not int or not 0 < user_id < 2**63:
            raise InvalidInput()
        if (ctx.scope is not Scope.PLATFORM or ctx.lab_id is not None
                or ctx.actor_role is not ActorRole.PLATFORM_ADMIN
                or not User.objects.filter(pk=ctx.actor_id, account_type=User.AccountType.ADMIN, is_active=True).exists()
                or not User.objects.filter(pk=user_id, account_type=User.AccountType.BUSINESS, is_active=False).exists()):
            raise AccessDenied()
        requests = list(EquipmentPolicyRequest.objects.select_for_update().filter(
            requested_by_id=user_id, status=EquipmentPolicyRequest.Status.PENDING,
            request_type__in=(EquipmentPolicyRequest.Kind.CREATE_CATEGORY, EquipmentPolicyRequest.Kind.ADD_EQUIPMENT),
        ).order_by("lab_id", "pk"))
        ids = [row.pk for row in requests]
        if ids:
            EquipmentPolicyRequest.objects.filter(pk__in=ids).update(status=EquipmentPolicyRequest.Status.INVALIDATED)
        return ids


def _invalidate(request):
    request.status = EquipmentPolicyRequest.Status.INVALIDATED
    request.save(update_fields=["status"])
    return request


def _review_creation(ctx, request_id, *, rejection_reason):
    _leader_context(ctx)
    if type(request_id) is not int or not 0 < request_id < 2**63:
        raise InvalidInput()
    try:
        request = EquipmentPolicyRequest.objects.select_for_update().get(pk=request_id, lab_id=ctx.lab_id)
    except EquipmentPolicyRequest.DoesNotExist:
        raise ResourceNotFound() from None
    if request.status != EquipmentPolicyRequest.Status.PENDING:
        raise StateConflict()
    if request.request_type == EquipmentPolicyRequest.Kind.CREATE_CATEGORY:
        action = ReviewAction.CREATE_NO_QUALIFICATION_CATEGORY
    elif request.request_type == EquipmentPolicyRequest.Kind.ADD_EQUIPMENT:
        action = ReviewAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY
    else:
        raise InvalidInput()
    # Only the requester's loss of authority invalidates a pending application.
    try:
        require_lab_leader(request.requested_by_id, ctx.lab_id)
    except (AccessDenied, ResourceNotFound):
        return _invalidate(request)
    require_cross_approval(
        lab_id=ctx.lab_id, reviewer_user_id=ctx.actor_id, requester_user_id=request.requested_by_id, action=action,
    )
    _text(request.reason, 500, required=True)
    if action is ReviewAction.CREATE_NO_QUALIFICATION_CATEGORY:
        fields = _category_fields(request.proposed_changes)
        if fields["requires_qualification"]:
            raise InvalidInput()
        target = EquipmentCategory
    else:
        fields = _equipment_fields(request.proposed_changes)
        if not EquipmentCategory.objects.filter(
            pk=fields["category_id"], lab_id=ctx.lab_id, requires_qualification=False,
            policy_version=request.expected_category_version,
        ).exists():
            return _invalidate(request)
        target = Equipment

    if rejection_reason is not None:
        request.status = EquipmentPolicyRequest.Status.REJECTED
        request.review_reason = rejection_reason
    else:
        if target is Equipment:
            _check_asset(ctx.lab_id, fields["asset_code"])
        request.target_id = target.objects.create(lab_id=ctx.lab_id, **fields).pk
        request.status = EquipmentPolicyRequest.Status.APPROVED
    request.reviewed_by_id = ctx.actor_id
    request.reviewed_at = ctx.now
    request.save(update_fields=["status", "review_reason", "reviewed_by", "reviewed_at", "target_id"])
    return request


def approve_creation_request(*, ctx: OperationContext, request_id: int) -> EquipmentPolicyRequest:
    with business_savepoint():
        return _review_creation(ctx, request_id, rejection_reason=None)


def reject_creation_request(*, ctx: OperationContext, request_id: int, reason: str) -> EquipmentPolicyRequest:
    with business_savepoint():
        return _review_creation(ctx, request_id, rejection_reason=_text(reason, 500, required=True))
