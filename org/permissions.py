from enum import Enum, auto

from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound
from org.models import Lab, LabMembership
from org.selectors import (
    _effective_lab_memberships,
    get_effective_leader_count,
    get_formal_leader_count,
)


def require_active_lab(lab_id: int) -> Lab:
    """读取 ACTIVE 实验室，缺失或归档时抛出 ResourceNotFound。

    调用者须先确认适用范围。关键写操作须在公共事务及必要行锁内
    重验当前 Session 和账号，再重新读取实验室并校验角色及对象权限。
    """
    try:
        return Lab.objects.get(pk=lab_id, status=Lab.Status.ACTIVE)
    except Lab.DoesNotExist:
        raise ResourceNotFound() from None


def require_lab_member(user_id: int, lab_id: int) -> LabMembership:
    """读取启用的 BUSINESS 账号在 ACTIVE 实验室内的 ACTIVE 成员关系。

    范围不匹配时统一抛出 ResourceNotFound，包括 ADMIN 异常成员记录。
    关键写操作须在公共事务及必要行锁内重验当前 Session 和账号后再调用。
    """
    try:
        return _effective_lab_memberships(lab_id).get(user_id=user_id)
    except LabMembership.DoesNotExist:
        raise ResourceNotFound() from None


def require_lab_leader(user_id: int, lab_id: int) -> LabMembership:
    """校验指定实验室的当前成员关系及当地 LEADER 角色。

    当地有效成员缺少 LEADER 角色时抛出 AccessDenied。关键写操作须在
    公共事务及必要行锁内重验当前 Session 和账号后再调用。
    """
    membership = require_lab_member(user_id, lab_id)
    if membership.role != LabMembership.Role.LEADER:
        raise AccessDenied()
    return membership


class ReviewAction(Enum):
    """负责人执行人工审批或向他人授权。"""

    RESERVATION = auto()
    LEAVE = auto()
    QUALIFICATION_GRANT = auto()
    QUALIFICATION_APPLICATION = auto()
    QUALIFICATION_REGRANT = auto()
    POLICY_CHANGE = auto()
    CREATE_NO_QUALIFICATION_CATEGORY = auto()
    ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY = auto()


class SoleLeaderAction(Enum):
    """新提交或直接执行时允许检查本人例外的操作。"""

    SUBMIT_MANUAL_RESERVATION = auto()
    SUBMIT_LEAVE = auto()
    GRANT_QUALIFICATION = auto()
    REGRANT_QUALIFICATION = auto()
    CHANGE_POLICY = auto()
    CREATE_NO_QUALIFICATION_CATEGORY = auto()
    ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY = auto()


_REQUESTER_ACTIONS = frozenset({
    ReviewAction.POLICY_CHANGE,
    ReviewAction.CREATE_NO_QUALIFICATION_CATEGORY,
    ReviewAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
    SoleLeaderAction.CHANGE_POLICY,
    SoleLeaderAction.CREATE_NO_QUALIFICATION_CATEGORY,
    SoleLeaderAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
})


def _validate_approval_ids(lab_id, actor_id, action, beneficiary_membership_id, requester_user_id):
    if action in _REQUESTER_ACTIONS:
        subject_id, unused_id = requester_user_id, beneficiary_membership_id
    else:
        subject_id, unused_id = beneficiary_membership_id, requester_user_id
    if unused_id is not None:
        raise InvalidInput()
    for value in (lab_id, actor_id, subject_id):
        if type(value) is not int or not 0 < value < 2**63:
            raise InvalidInput()


def _approval_subject_user_id(lab_id, beneficiary_membership_id, requester_user_id):
    if requester_user_id is not None:
        # 策略申请人失权后，即使审批人仍有权也不能批准。
        return require_lab_leader(requester_user_id, lab_id).user_id
    try:
        return _effective_lab_memberships(lab_id).values_list("user_id", flat=True).get(
            pk=beneficiary_membership_id
        )
    except LabMembership.DoesNotExist:
        raise ResourceNotFound() from None


def require_cross_approval(
    *,
    lab_id: int,
    reviewer_user_id: int,
    beneficiary_membership_id: int | None = None,
    requester_user_id: int | None = None,
    action: ReviewAction,
) -> None:
    """人工授权须由另一有效负责人执行，含对他人的资格授予或重授。

    workflow 在公共锁、必要账号及 Session 等行锁内重验身份，并按真实业务
    对象确定 lab、主体及 action。待审对象始终走人工路径。
    """
    if not isinstance(action, ReviewAction):
        raise InvalidInput()
    _validate_approval_ids(
        lab_id, reviewer_user_id, action, beneficiary_membership_id, requester_user_id
    )
    reviewer = require_lab_leader(reviewer_user_id, lab_id)
    subject_id = _approval_subject_user_id(lab_id, beneficiary_membership_id, requester_user_id)
    if reviewer.user_id == subject_id:
        raise AccessDenied()


def is_sole_leader_exception_applicable(
    *,
    lab_id: int,
    actor_user_id: int,
    beneficiary_membership_id: int | None = None,
    requester_user_id: int | None = None,
    action: SoleLeaderAction,
) -> bool:
    """新提交或直接执行时，判断当前本人业务是否满足单负责人例外。

    锁、认证和主体绑定前置条件同 require_cross_approval。调用者另验业务
    条件并原子写入审计。范围、参数及数据库错误向上传播。
    """
    if not isinstance(action, SoleLeaderAction):
        raise InvalidInput()
    _validate_approval_ids(
        lab_id, actor_user_id, action, beneficiary_membership_id, requester_user_id
    )
    actor = require_lab_member(actor_user_id, lab_id)
    subject_id = _approval_subject_user_id(lab_id, beneficiary_membership_id, requester_user_id)
    return (
        actor.role == LabMembership.Role.LEADER
        and actor.user_id == subject_id
        and get_formal_leader_count(lab_id) == 1
        and get_effective_leader_count(lab_id) == 1
    )
