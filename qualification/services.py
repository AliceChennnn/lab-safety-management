from dataclasses import dataclass
from datetime import date, datetime

from django.utils import timezone

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_savepoint
from equipment.models import EquipmentCategory
from org.models import LabMembership
from org.permissions import (
    ReviewAction,
    SoleLeaderAction,
    is_sole_leader_exception_applicable,
    require_cross_approval,
    require_lab_member,
)
from org.selectors import _effective_lab_memberships

from .models import Qualification, QualificationRequest
from .selectors import _as_utc, _validate_id


def _actor(ctx: OperationContext, *, leader: bool = False) -> LabMembership:
    if not isinstance(ctx, OperationContext):
        raise InvalidInput()
    if ctx.scope is not Scope.LAB or ctx.actor_role not in (ActorRole.MEMBER, ActorRole.LEADER):
        raise AccessDenied()
    member = require_lab_member(ctx.actor_id, ctx.lab_id)
    if ctx.actor_role.value != member.role or (leader and member.role != LabMembership.Role.LEADER):
        raise AccessDenied()
    return member


def _category(category_id: int, lab_id: int) -> EquipmentCategory:
    _validate_id(category_id)
    try:
        category = EquipmentCategory.objects.get(pk=category_id, lab_id=lab_id)
    except EquipmentCategory.DoesNotExist:
        raise ResourceNotFound() from None
    if not category.requires_qualification:
        raise StateConflict("当前类别无需资格。")
    return category


def _training(*, trainer, training_date, training_evidence, expires_at, now):
    values = []
    for value, limit in ((trainer, 100), (training_evidence, 500)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise InvalidInput()
        values.append(value.strip())
    if type(training_date) is not date or training_date > timezone.localdate(now):
        raise InvalidInput("请填写已完成培训的日期。")
    if expires_at is not None:
        expires_at = _as_utc(expires_at)
        if expires_at <= now:
            raise InvalidInput("临时资格截止时间须晚于当前时间。")
    return dict(
        trainer=values[0], training_date=training_date, training_evidence=values[1],
        expires_at=expires_at,
    )


class ExistingQualificationRecord(StateConflict):
    def __init__(self):
        super().__init__("该成员已有资格记录，请使用重新授予流程。")


def _require_first_grant(membership_id: int, category_id: int) -> None:
    if Qualification.objects.filter(membership_id=membership_id, category_id=category_id).exists():
        raise ExistingQualificationRecord()


def _create_grant(*, member, category, training, ctx):
    _require_first_grant(member.pk, category.pk)
    return Qualification.objects.create(
        membership=member, category=category, granted_by_id=ctx.actor_id,
        granted_at=ctx.now, valid_from=ctx.now, training_version=category.training_version,
        category_name_snapshot=category.name, lab_name_snapshot=member.lab.name,
        **training,
    )


class PendingQualificationRequest(StateConflict):
    def __init__(self, request_id: int):
        super().__init__("已有同类别待审资格申请。")
        self.request_id = request_id


def submit_qualification_request(
    *, ctx: OperationContext, category_id: int, trainer: str, training_date: date,
    training_evidence: str, requested_expires_at: datetime | None = None,
) -> QualificationRequest:
    """Submit for the authenticated member inside the caller's authorized transaction."""
    with business_savepoint():
        member = _actor(ctx)
        category = _category(category_id, ctx.lab_id)
        _require_first_grant(member.pk, category.pk)
        training = _training(
            trainer=trainer, training_date=training_date, training_evidence=training_evidence,
            expires_at=requested_expires_at, now=ctx.now,
        )
        pending_id = QualificationRequest.objects.filter(
            beneficiary_membership=member, category=category, status=QualificationRequest.Status.PENDING,
        ).values_list("pk", flat=True).first()
        if pending_id is not None:
            raise PendingQualificationRequest(pending_id)
        expires_at = training.pop("expires_at")
        return QualificationRequest.objects.create(
            requested_by_id=ctx.actor_id, beneficiary_membership=member, category=category,
            requested_expires_at=expires_at, expected_training_version=category.training_version,
            created_at=ctx.now, **training,
        )


def _pending_request(ctx: OperationContext, request_id: int) -> QualificationRequest:
    _actor(ctx, leader=True)
    _validate_id(request_id)
    try:
        request = QualificationRequest.objects.select_related("beneficiary_membership__lab", "category").get(
            pk=request_id, beneficiary_membership__lab_id=ctx.lab_id, category__lab_id=ctx.lab_id,
        )
    except QualificationRequest.DoesNotExist:
        raise ResourceNotFound() from None
    if (
        request.status != QualificationRequest.Status.PENDING
        or request.granted_qualification_id is not None or request.reviewed_by_id is not None
        or request.reviewed_at is not None or request.review_reason
    ):
        raise StateConflict()
    require_cross_approval(
        lab_id=ctx.lab_id, reviewer_user_id=ctx.actor_id,
        beneficiary_membership_id=request.beneficiary_membership_id,
        action=ReviewAction.QUALIFICATION_APPLICATION,
    )
    return request


def approve_qualification_request(*, ctx: OperationContext, request_id: int) -> QualificationRequest:
    """Approve the stored beneficiary and training, preserving the manual no-self-approval rule."""
    with business_savepoint():
        request = _pending_request(ctx, request_id)
        category = _category(request.category_id, ctx.lab_id)
        if request.expected_training_version != category.training_version:
            raise StateConflict("培训要求已变化，请重新申请。")
        try:
            training = _training(
                trainer=request.trainer, training_date=request.training_date,
                training_evidence=request.training_evidence,
                expires_at=request.requested_expires_at, now=ctx.now,
            )
        except InvalidInput:
            raise StateConflict("申请中的培训确认或期限已不适用。") from None
        grant = _create_grant(
            member=request.beneficiary_membership, category=category, training=training, ctx=ctx,
        )
        request.status = QualificationRequest.Status.APPROVED
        request.granted_qualification = grant
        request.reviewed_by_id = ctx.actor_id
        request.reviewed_at = ctx.now
        request.save(update_fields=("status", "granted_qualification", "reviewed_by", "reviewed_at"))
        return request


def reject_qualification_request(
    *, ctx: OperationContext, request_id: int, review_reason: str,
) -> QualificationRequest:
    with business_savepoint():
        request = _pending_request(ctx, request_id)
        if not isinstance(review_reason, str) or not review_reason.strip() or len(review_reason) > 500:
            raise InvalidInput()
        request.status = QualificationRequest.Status.REJECTED
        request.reviewed_by_id = ctx.actor_id
        request.reviewed_at = ctx.now
        request.review_reason = review_reason.strip()
        request.save(update_fields=("status", "reviewed_by", "reviewed_at", "review_reason"))
        return request


def grant_qualification(
    *, ctx: OperationContext, beneficiary_membership_id: int, category_id: int,
    trainer: str, training_date: date, training_evidence: str, expires_at: datetime | None = None,
) -> Qualification:
    """Grant for another effective member, or use the sole effective/formal leader exception."""
    with business_savepoint():
        _actor(ctx, leader=True)
        _validate_id(beneficiary_membership_id)
        try:
            member = _effective_lab_memberships(ctx.lab_id).select_related("lab").get(pk=beneficiary_membership_id)
        except LabMembership.DoesNotExist:
            raise ResourceNotFound() from None
        if not is_sole_leader_exception_applicable(
            lab_id=ctx.lab_id, actor_user_id=ctx.actor_id,
            beneficiary_membership_id=member.pk, action=SoleLeaderAction.GRANT_QUALIFICATION,
        ):
            require_cross_approval(
                lab_id=ctx.lab_id, reviewer_user_id=ctx.actor_id,
                beneficiary_membership_id=member.pk, action=ReviewAction.QUALIFICATION_GRANT,
            )
        category = _category(category_id, ctx.lab_id)
        training = _training(
            trainer=trainer, training_date=training_date, training_evidence=training_evidence,
            expires_at=expires_at, now=ctx.now,
        )
        return _create_grant(member=member, category=category, training=training, ctx=ctx)


@dataclass(frozen=True, slots=True)
class QualificationRegrantResult:
    """New qualified record and any prior ACTIVE record superseded in this call."""

    qualification: Qualification
    superseded_id: int | None


def regrant_qualification(
    *, ctx: OperationContext, beneficiary_membership_id: int, category_id: int,
    trainer: str, training_date: date, training_evidence: str, expires_at: datetime | None = None,
) -> QualificationRegrantResult:
    """Re-grant for the current effective membership using current training rules.

    This is the single renewal path (BR-QUAL-03/15/16): a new ACTIVE qualification
    row is always created, preserving all historical rows. A still-valid current
    ACTIVE row for the same membership/category is marked SUPERSEDED in the same
    savepoint so the current-active unique constraint remains satisfied; terminal
    history is never revived. The caller must materialize due EXPIRED facts and
    write the success/notice links; this service does not touch RES/USAGE.
    """
    with business_savepoint():
        _actor(ctx, leader=True)
        _validate_id(beneficiary_membership_id)
        try:
            member = _effective_lab_memberships(ctx.lab_id).select_related("lab").get(
                pk=beneficiary_membership_id,
            )
        except LabMembership.DoesNotExist:
            raise ResourceNotFound() from None
        if not is_sole_leader_exception_applicable(
            lab_id=ctx.lab_id, actor_user_id=ctx.actor_id,
            beneficiary_membership_id=member.pk, action=SoleLeaderAction.GRANT_QUALIFICATION,
        ):
            require_cross_approval(
                lab_id=ctx.lab_id, reviewer_user_id=ctx.actor_id,
                beneficiary_membership_id=member.pk, action=ReviewAction.QUALIFICATION_GRANT,
            )
        category = _category(category_id, ctx.lab_id)
        training = _training(
            trainer=trainer, training_date=training_date, training_evidence=training_evidence,
            expires_at=expires_at, now=ctx.now,
        )
        current = (
            Qualification.objects.select_for_update(of=("self",))
            .filter(
                membership_id=member.pk,
                category_id=category.pk,
                status=Qualification.Status.ACTIVE,
                active_marker=1,
            )
            .first()
        )
        superseded_id = None
        if current is not None:
            if current.expires_at is not None and current.expires_at <= ctx.now:
                raise StateConflict("原资格已到期，请先处理自然到期事实。")
            current.status = Qualification.Status.SUPERSEDED
            current.active_marker = None
            current.invalidated_at = ctx.now
            current.invalidated_reason = Qualification.Status.SUPERSEDED
            current.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
            superseded_id = current.pk
        qualification = Qualification.objects.create(
            membership=member, category=category, granted_by_id=ctx.actor_id,
            granted_at=ctx.now, valid_from=ctx.now, training_version=category.training_version,
            category_name_snapshot=category.name, lab_name_snapshot=member.lab.name,
            **training,
        )
        return QualificationRegrantResult(qualification=qualification, superseded_id=superseded_id)
