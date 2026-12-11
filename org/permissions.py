from common.exceptions import AccessDenied, ResourceNotFound
from org.models import Lab, LabMembership
from org.selectors import _effective_lab_memberships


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
