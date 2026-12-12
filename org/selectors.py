from django.db.models import QuerySet

from accounts.models import User
from org.models import Lab, LabMembership


def _active_lab_memberships(lab_id: int) -> QuerySet[LabMembership]:
    return LabMembership.objects.filter(lab_id=lab_id, status=LabMembership.Status.ACTIVE)


def _effective_lab_memberships(lab_id: int) -> QuerySet[LabMembership]:
    return _active_lab_memberships(lab_id).filter(
        lab__status=Lab.Status.ACTIVE,
        user__account_type=User.AccountType.BUSINESS,
        user__is_active=True,
    )


def _effective_lab_leaders(lab_id: int) -> QuerySet[LabMembership]:
    return _effective_lab_memberships(lab_id).filter(role=LabMembership.Role.LEADER)


def get_formal_leader_count(lab_id: int) -> int:
    """统计指定实验室的 ACTIVE/LEADER 成员记录，实验室缺失时返回 0。

    包含禁用账号、异常 ADMIN 及归档实验室的符合条件记录。登录锁定不影响结果。
    计数仅供内部业务判断。依赖该计数的关键写操作须在公共事务及必要行锁内
    重新查询并完成授权重验。
    """
    return _active_lab_memberships(lab_id).filter(role=LabMembership.Role.LEADER).count()


def get_effective_leader_count(lab_id: int) -> int:
    """统计 ACTIVE 实验室内启用的 BUSINESS 账号的 ACTIVE/LEADER 记录。

    实验室缺失或归档时返回 0。禁用账号及异常 ADMIN 不计入，登录锁定不影响结果。
    计数仅供内部业务判断。依赖该计数的关键写操作须在公共事务及必要行锁内
    重新查询并完成授权重验。
    """
    return _effective_lab_leaders(lab_id).count()


def get_effective_leader_user_ids(lab_id: int) -> list[int]:
    """返回当前有效当地负责人的 User 主键，升序求值为列表。

    筛选口径与有效负责人数一致；缺失、归档或无有效负责人返回空列表。
    仅供内部业务查询，不代表调用者已认证或取得对象权限。通知 workflow
    须在公共事务内按序锁定必要 User，锁后重查接收人并完成授权及业务校验。
    本查询不缓存、不写入、不取行锁；数据库异常原样传播。
    """
    return list(
        _effective_lab_leaders(lab_id).order_by("user_id").values_list("user_id", flat=True)
    )
