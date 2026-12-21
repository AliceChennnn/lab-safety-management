"""Authenticated B02 equipment policy requests and versioned policy effects."""
from dataclasses import dataclass

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from org.models import LabMembership
from org.permissions import (
    ReviewAction, SoleLeaderAction, is_sole_leader_exception_applicable,
    require_cross_approval, require_lab_leader,
)
from qualification.lifecycle import invalidate_category_qualifications

from .models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from .policy_fields import FIELD_FOR_KIND
from .selectors import get_equipment_in_lab
from .services import _leader_context, _text


@dataclass(frozen=True, slots=True)
class PolicyChangeResult:
    request: EquipmentPolicyRequest | None
    direct: bool
    changed: bool
    kind: str
    target_type: str
    target_id: int
    qualification_ids: frozenset[int]
    qualification_request_ids: frozenset[int]
    before: dict
    after: dict


_CATEGORY_KINDS = (
    EquipmentPolicyRequest.Kind.CHANGE_APPROVAL_MODE,
    EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION,
    EquipmentPolicyRequest.Kind.CHANGE_TRAINING,
)
_EQUIPMENT_KINDS = (
    EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY,
    EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_MODEL,
)
_ALL_KINDS = _CATEGORY_KINDS + _EQUIPMENT_KINDS


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _validated_value(kind, value):
    if kind is EquipmentPolicyRequest.Kind.CHANGE_APPROVAL_MODE:
        if value not in EquipmentCategory.ApprovalMode.values:
            raise InvalidInput()
        return value
    if kind is EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION:
        if type(value) is not bool:
            raise InvalidInput()
        return value
    if kind is EquipmentPolicyRequest.Kind.CHANGE_TRAINING:
        return _text(value, 2000, required=True)
    if kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY:
        if not _valid_id(value):
            raise InvalidInput()
        return value
    if kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_MODEL:
        return _text(value, 100)
    raise InvalidInput()


def _field_for(kind):
    return FIELD_FOR_KIND.get(kind)


def _locked_target(ctx, kind, target_id):
    if kind in _CATEGORY_KINDS:
        category = EquipmentCategory.objects.select_for_update().filter(
            pk=target_id, lab_id=ctx.lab_id,
        ).first()
        if category is None:
            raise ResourceNotFound()
        return category
    equipment = Equipment.objects.select_for_update().filter(
        pk=target_id, lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
    ).select_related("category").first()
    if equipment is None:
        raise ResourceNotFound()
    if equipment.status == Equipment.Status.ARCHIVED:
        raise StateConflict("已归档设备不能变更安全策略。")
    return equipment


def _apply_category(ctx, category, kind, value, *, reason):
    field = _field_for(kind)
    old = getattr(category, field)
    if old == value:
        raise StateConflict("策略值未发生变化。")
    before = {"policy_version": category.policy_version, field: old}
    training_changed = kind is EquipmentPolicyRequest.Kind.CHANGE_TRAINING
    if training_changed:
        before["training_version"] = category.training_version
    setattr(category, field, value)
    category.policy_version += 1
    category.last_policy_change_reason = reason
    if training_changed:
        category.training_version += 1
    category.save()
    invalidate = training_changed or (
        kind is EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION and value is False
    )
    changed_q, changed_r = frozenset(), frozenset()
    if invalidate:
        changes = invalidate_category_qualifications(ctx=ctx, category_id=category.pk)
        changed_q, changed_r = changes.invalidated_ids, changes.request_ids
    after = {"policy_version": category.policy_version, field: value}
    if training_changed:
        after["training_version"] = category.training_version
    return before, after, changed_q, changed_r


def _apply_equipment(ctx, equipment, kind, value, *, reason):
    if kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY:
        target_category = EquipmentCategory.objects.select_for_update().filter(
            pk=value, lab_id=ctx.lab_id,
        ).first()
        if target_category is None:
            raise ResourceNotFound()
        if target_category.pk == equipment.category_id:
            raise StateConflict("设备已属于目标类别。")
        field, before_value = "category_id", equipment.category_id
        equipment.category = target_category
    else:
        if equipment.model == value:
            raise StateConflict("策略值未发生变化。")
        field, before_value = "model", equipment.model
        equipment.model = value
    before = {"policy_version": equipment.policy_version, field: before_value}
    equipment.policy_version += 1
    equipment.last_policy_change_reason = reason
    equipment.save()
    return before, {"policy_version": equipment.policy_version, field: value}


def _make_request(ctx, *, kind, target_id, value, reason):
    target = _locked_target(ctx, kind, target_id)
    value = _validated_value(kind, value)
    reason = _text(reason, 500, required=True)
    field = _field_for(kind)
    if getattr(target, field) == value:
        raise StateConflict("策略值未发生变化。")
    snapshot = {"target_name": target.name, "previous_value": getattr(target, field)}
    if kind in _CATEGORY_KINDS:
        target_type = EquipmentPolicyRequest.Target.CATEGORY
        extra = {
            "expected_policy_version": target.policy_version,
            "expected_training_version": target.training_version,
        }
    else:
        target_type = EquipmentPolicyRequest.Target.EQUIPMENT
        snapshot["asset_code"] = target.asset_code
        extra = {"expected_policy_version": target.policy_version}
        if kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY:
            new_category = EquipmentCategory.objects.filter(pk=value, lab_id=ctx.lab_id).first()
            if new_category is None:
                raise ResourceNotFound()
            extra["expected_target_category_version"] = new_category.policy_version
            snapshot["previous_category_name"] = target.category.name
            snapshot["proposed_category_name"] = new_category.name
        else:
            extra["expected_training_version"] = None
    if (kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_MODEL
            and EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_MODEL not in _ALL_KINDS):
        raise InvalidInput()
    return EquipmentPolicyRequest.objects.create(
        lab_id=ctx.lab_id, requested_by_id=ctx.actor_id, request_type=kind,
        target_type=target_type, target_id=target.pk, proposed_changes={field: value},
        comparison_snapshot=snapshot, reason=reason, created_at=ctx.now, **extra,
    )


def submit_policy_change(*, ctx: OperationContext, kind: str, target_id: int, value, reason: str) -> PolicyChangeResult:
    """Submit a policy change; sole valid leader applies directly with complete checks."""
    with business_savepoint():
        _leader_context(ctx)
        if not _valid_id(target_id) or kind not in EquipmentPolicyRequest.Kind.values:
            raise InvalidInput()
        kind = EquipmentPolicyRequest.Kind(kind)
        if kind not in _ALL_KINDS:
            raise InvalidInput()
        reason = _text(reason, 500, required=True)
        value = _validated_value(kind, value)
        target = _locked_target(ctx, kind, target_id)
        if is_sole_leader_exception_applicable(
            lab_id=ctx.lab_id, actor_user_id=ctx.actor_id,
            requester_user_id=ctx.actor_id, action=SoleLeaderAction.CHANGE_POLICY,
        ):
            if kind in _CATEGORY_KINDS:
                before, after, q_ids, r_ids = _apply_category(ctx, target, kind, value, reason=reason)
                return PolicyChangeResult(None, True, True, kind, "CATEGORY", target.pk, q_ids, r_ids, before, after)
            before, after = _apply_equipment(ctx, target, kind, value, reason=reason)
            return PolicyChangeResult(None, True, True, kind, "EQUIPMENT", target.pk, frozenset(), frozenset(), before, after)
        request = _make_request(ctx, kind=kind, target_id=target_id, value=value, reason=reason)
        return PolicyChangeResult(
            request, False, False, kind, request.target_type, request.target_id,
            frozenset(), frozenset(), {"policy_version": request.expected_policy_version}, {},
        )


def _created_during_membership(request, membership, now):
    if request.created_at < membership.joined_at or request.created_at > now:
        return False
    return membership.ended_at is None or request.created_at <= membership.ended_at


def _invalidate(request):
    request.status = EquipmentPolicyRequest.Status.INVALIDATED
    request.save(update_fields=("status",))
    return PolicyChangeResult(
        request, False, False, request.request_type, request.target_type, request.target_id,
        frozenset(), frozenset(), {}, {},
    )


def review_policy_change(
    *, ctx: OperationContext, request_id: int, rejection_reason: str | None = None,
) -> PolicyChangeResult:
    """Cross-approve or reject a policy request after current authority/version recheck."""
    with business_savepoint():
        _leader_context(ctx)
        if not _valid_id(request_id):
            raise InvalidInput()
        request = EquipmentPolicyRequest.objects.select_for_update().filter(
            pk=request_id, lab_id=ctx.lab_id,
        ).first()
        if request is None:
            raise ResourceNotFound()
        if request.status != EquipmentPolicyRequest.Status.PENDING:
            raise StateConflict()
        kind = EquipmentPolicyRequest.Kind(request.request_type)
        if kind not in _ALL_KINDS:
            raise InvalidInput()
        try:
            membership = require_lab_leader(request.requested_by_id, ctx.lab_id)
        except (AccessDenied, ResourceNotFound):
            return _invalidate(request)
        if not _created_during_membership(request, membership, ctx.now):
            return _invalidate(request)
        require_cross_approval(
            lab_id=ctx.lab_id, reviewer_user_id=ctx.actor_id,
            requester_user_id=request.requested_by_id, action=ReviewAction.POLICY_CHANGE,
        )
        if kind in _CATEGORY_KINDS:
            target = EquipmentCategory.objects.select_for_update().filter(
                pk=request.target_id, lab_id=ctx.lab_id,
            ).first()
            if (target is None or target.policy_version != request.expected_policy_version
                    or target.training_version != request.expected_training_version):
                return _invalidate(request)
        else:
            target = Equipment.objects.select_for_update().filter(
                pk=request.target_id, lab_id=ctx.lab_id,
            ).select_related("category").first()
            if target is None or target.status == Equipment.Status.ARCHIVED:
                return _invalidate(request)
            if target.policy_version != request.expected_policy_version:
                return _invalidate(request)
            if kind is EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY:
                new_category = EquipmentCategory.objects.filter(
                    pk=request.proposed_changes.get("category_id"), lab_id=ctx.lab_id,
                ).first()
                if (new_category is None
                        or new_category.policy_version != request.expected_target_category_version):
                    return _invalidate(request)
        if rejection_reason is not None:
            request.status = EquipmentPolicyRequest.Status.REJECTED
            request.review_reason = _text(rejection_reason, 500, required=True)
            request.reviewed_by_id = ctx.actor_id
            request.reviewed_at = ctx.now
            request.save(update_fields=("status", "review_reason", "reviewed_by", "reviewed_at"))
            return PolicyChangeResult(
                request, False, False, kind, request.target_type, request.target_id,
                frozenset(), frozenset(), {"policy_version": request.expected_policy_version}, {},
            )
        field = _field_for(kind)
        value = request.proposed_changes.get(field)
        value = _validated_value(kind, value)
        if kind in _CATEGORY_KINDS:
            before, after, q_ids, r_ids = _apply_category(ctx, target, kind, value, reason=request.reason)
        else:
            before, after = _apply_equipment(ctx, target, kind, value, reason=request.reason)
            q_ids, r_ids = frozenset(), frozenset()
        request.status = EquipmentPolicyRequest.Status.APPROVED
        request.review_reason = ""
        request.reviewed_by_id = ctx.actor_id
        request.reviewed_at = ctx.now
        request.save(update_fields=("status", "review_reason", "reviewed_by", "reviewed_at"))
        return PolicyChangeResult(
            request, False, True, kind, request.target_type, request.target_id,
            q_ids, r_ids, before, after,
        )
