from common.context import OperationContext
from accounts.models import User
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from fault.models import ActiveFault, FaultReport
from org.permissions import (
    ReviewAction, SoleLeaderAction, is_sole_leader_exception_applicable,
    require_cross_approval, require_lab_leader, require_lab_member,
)
from usage.models import ActiveUsage, UsageRecord
from reservation.models import Reservation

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


def _valid_fault_target(*, ctx, equipment_id, fault_id) -> None:
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    for value in (equipment_id, fault_id):
        if type(value) is not int or not 0 < value < 2**63:
            raise InvalidInput()


def _locked_lab_equipment(ctx, equipment_id: int) -> Equipment:
    try:
        return Equipment.objects.select_for_update().select_related("lab").get(
            pk=equipment_id, lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
        )
    except Equipment.DoesNotExist:
        raise ResourceNotFound() from None


def _bound_fault(ctx, equipment: Equipment, fault_id: int, allowed_statuses) -> FaultReport:
    fault = FaultReport.objects.select_for_update().filter(
        pk=fault_id, equipment_id=equipment.pk, equipment__lab_id=ctx.lab_id,
        equipment__category__lab_id=ctx.lab_id,
    ).first()
    if fault is None:
        raise ResourceNotFound()
    if fault.status not in allowed_statuses:
        raise StateConflict("故障状态与设备操作不匹配。")
    return fault


def _require_no_active_fault(equipment: Equipment) -> None:
    if ActiveFault.objects.select_for_update().filter(equipment_id=equipment.pk).first() is not None:
        raise StateConflict("存在未关闭故障。")


def _require_no_open_fault_reports(equipment: Equipment, *, exclude_fault_id: int | None = None) -> None:
    query = FaultReport.objects.select_for_update().filter(
        equipment_id=equipment.pk, status__in=FaultReport.OPEN_STATUSES,
    )
    if exclude_fault_id is not None:
        query = query.exclude(pk=exclude_fault_id)
    if query.exists():
        raise StateConflict("存在未解决故障。")


def _require_no_active_usage(equipment: Equipment) -> None:
    if (ActiveUsage.objects.filter(equipment_id=equipment.pk).exists()
            or UsageRecord.objects.filter(reservation__equipment_id=equipment.pk, ended_at__isnull=True).exists()
            or Reservation.objects.filter(equipment_id=equipment.pk, status=Reservation.Status.IN_USE).exists()):
        raise StateConflict("存在未结束实际使用。")


def _require_latest_fault(equipment, fault):
    latest = FaultReport.objects.filter(equipment_id=equipment.pk).order_by("-reported_at", "-pk").values_list("pk", flat=True).first()
    if latest != fault.pk:
        raise StateConflict("只能使用设备最新故障事实。")


def _require_current_actor_closure(fault: FaultReport, ctx) -> None:
    if fault.closed_by_id != ctx.actor_id or fault.closed_at is None:
        raise StateConflict("故障关闭事实无效。")


def confirm_equipment_fault(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None:
    """Move a suspected-fault device to FAULTED after a real leader confirmation.

    The FAULT workflow must persist the confirmed FaultReport and keep its
    ActiveFault marker in the caller's transaction before invoking this service.
    Returns the changed equipment ID, or None for an already-applied operation.
    """
    _valid_fault_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        fault = _bound_fault(ctx, equipment, fault_id, (FaultReport.Status.CONFIRMED,))
        _require_latest_fault(equipment, fault)
        if fault.confirmed_by_id != ctx.actor_id or fault.confirmed_at is None:
            raise StateConflict("故障确认事实无效。")
        _require_no_open_fault_reports(equipment, exclude_fault_id=fault.pk)
        marker = ActiveFault.objects.select_for_update().filter(equipment_id=equipment.pk).first()
        if marker is None or marker.fault_id != fault.pk:
            raise StateConflict("故障确认必须绑定真实的开放故障。")
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能确认故障。")
        if equipment.status == Equipment.Status.FAULTED:
            return None
        if fault.confirmed_at != ctx.now:
            raise StateConflict("故障确认时间不匹配。")
        if equipment.status != Equipment.Status.SUSPECTED_FAULT:
            raise StateConflict("仅疑似故障设备可确认正式故障。")
        equipment.status = Equipment.Status.FAULTED
        equipment.booking_open = False
        equipment.save(update_fields=("status", "booking_open"))
        return equipment.pk


def dismiss_equipment_fault(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None:
    """Restore AVAILABLE health after a real false-alarm closure without reopening booking."""
    _valid_fault_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        fault = _bound_fault(ctx, equipment, fault_id, (FaultReport.Status.DISMISSED,))
        _require_latest_fault(equipment, fault)
        _require_current_actor_closure(fault, ctx)
        _require_no_open_fault_reports(equipment)
        _require_no_active_fault(equipment)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能恢复健康状态。")
        if equipment.status == Equipment.Status.AVAILABLE:
            return None
        if fault.closed_at != ctx.now:
            raise StateConflict("故障关闭时间不匹配。")
        if equipment.status != Equipment.Status.SUSPECTED_FAULT:
            raise StateConflict("仅疑似故障设备可按误报恢复健康状态。")
        equipment.status = Equipment.Status.AVAILABLE
        equipment.booking_open = False
        equipment.save(update_fields=("status", "booking_open"))
        return equipment.pk


def complete_equipment_repair(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None:
    """Restore AVAILABLE health after a real RESOLVED fault while keeping booking closed."""
    _valid_fault_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        fault = _bound_fault(ctx, equipment, fault_id, (FaultReport.Status.RESOLVED,))
        _require_latest_fault(equipment, fault)
        _require_current_actor_closure(fault, ctx)
        _require_no_open_fault_reports(equipment)
        _require_no_active_fault(equipment)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不能恢复健康状态。")
        if equipment.status == Equipment.Status.AVAILABLE:
            return None
        if fault.closed_at != ctx.now:
            raise StateConflict("故障关闭时间不匹配。")
        if equipment.status != Equipment.Status.FAULTED:
            raise StateConflict("仅正式故障设备可完成维修恢复健康状态。")
        equipment.status = Equipment.Status.AVAILABLE
        equipment.booking_open = False
        equipment.save(update_fields=("status", "booking_open"))
        return equipment.pk


def reopen_equipment_booking(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None:
    """Reopen booking only for a healthy, unarchived, fault-free device without active usage.

    The FAULT workflow owns FaultBookingRecovery creation when this call returns
    an actual changed equipment ID. This service does not revive reservations or
    terminated usage authorization, and does not release ActiveUsage.
    """
    _valid_fault_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        fault = _bound_fault(
            ctx, equipment, fault_id, (FaultReport.Status.RESOLVED, FaultReport.Status.DISMISSED),
        )
        if fault.closed_by_id is None or fault.closed_at is None:
            raise StateConflict("故障关闭事实无效。")
        _require_latest_fault(equipment, fault)
        _require_no_open_fault_reports(equipment)
        _require_no_active_fault(equipment)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不得重新开放预约。")
        if equipment.status != Equipment.Status.AVAILABLE:
            raise StateConflict("设备健康状态恢复前不得开放预约。")
        _require_no_active_usage(equipment)
        if equipment.booking_open:
            return None
        equipment.booking_open = True
        equipment.save(update_fields=("booking_open",))
        return equipment.pk


def archive_scrapped_equipment(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None:
    """Archive faulted equipment after a real SCRAPPED closure when no active usage exists."""
    _valid_fault_target(ctx=ctx, equipment_id=equipment_id, fault_id=fault_id)
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        fault = _bound_fault(ctx, equipment, fault_id, (FaultReport.Status.SCRAPPED,))
        _require_latest_fault(equipment, fault)
        _require_current_actor_closure(fault, ctx)
        _require_no_open_fault_reports(equipment)
        _require_no_active_fault(equipment)
        _require_no_active_usage(equipment)
        if equipment.status == Equipment.Status.ARCHIVED:
            return None
        if fault.closed_at != ctx.now:
            raise StateConflict("故障关闭时间不匹配。")
        if equipment.status != Equipment.Status.FAULTED:
            raise StateConflict("仅正式故障设备可报废归档。")
        equipment.status = Equipment.Status.ARCHIVED
        equipment.booking_open = False
        equipment.save(update_fields=("status", "booking_open"))
        return equipment.pk


def archive_equipment(*, ctx: OperationContext, equipment_id: int) -> int:
    """Ordinary equipment archive; never recorded as fault scrapping and never reopens."""
    with business_savepoint():
        _leader_context(ctx)
        equipment = _locked_lab_equipment(ctx, equipment_id)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("设备已归档。")
        if equipment.status in (Equipment.Status.FAULTED, Equipment.Status.SUSPECTED_FAULT):
            raise StateConflict("故障或疑似故障设备须通过故障流程处理。")
        _require_no_active_fault(equipment)
        _require_no_open_fault_reports(equipment)
        _require_no_active_usage(equipment)
        equipment.status = Equipment.Status.ARCHIVED
        equipment.booking_open = False
        equipment.save(update_fields=("status", "booking_open"))
        return equipment.pk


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
    """Invalidate a disabled BUSINESS user's pending safety-policy requests in the caller's transaction.

    Covers every pending EquipmentPolicyRequest kind, including policy-change requests
    added later, so a disabled account cannot retain any pending policy authority.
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
        ).order_by("lab_id", "pk"))
        ids = [row.pk for row in requests]
        if ids:
            EquipmentPolicyRequest.objects.filter(pk__in=ids).update(status=EquipmentPolicyRequest.Status.INVALIDATED)
        return ids


def _invalidate(request):
    request.status = EquipmentPolicyRequest.Status.INVALIDATED
    request.save(update_fields=["status"])
    return request


def _created_during_membership(request, membership, now) -> bool:
    if request.created_at < membership.joined_at or request.created_at > now:
        return False
    return membership.ended_at is None or request.created_at <= membership.ended_at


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
    # Only a request created during the requester's current leader membership can
    # be reviewed. A row left PENDING across exit/rejoin is an authority-loss row.
    try:
        membership = require_lab_leader(request.requested_by_id, ctx.lab_id)
    except (AccessDenied, ResourceNotFound):
        return _invalidate(request)
    if not _created_during_membership(request, membership, ctx.now):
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
