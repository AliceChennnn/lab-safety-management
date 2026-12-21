from django.db.models import Count, Exists, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from accounts.models import User
from common.exceptions import ResourceNotFound
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership


def pending_creation_count() -> int:
    """仅供已验证 ADMIN 的页面使用。"""
    return LabCreationRequest.objects.filter(status=LabCreationRequest.Status.PENDING).count()


def pending_join_count(*, lab_id: int) -> int:
    """仅供已验证目标实验室当前负责人身份的页面使用。"""
    return LabJoinRequest.objects.filter(lab_id=lab_id, status=LabJoinRequest.Status.PENDING).count()


def pending_join_id(*, user_id: int, lab_id: int) -> int | None:
    return (
        LabJoinRequest.objects.filter(applicant_id=user_id, lab_id=lab_id, status=LabJoinRequest.Status.PENDING)
        .order_by("-pk").values_list("pk", flat=True).first()
    )


def _join_rows(**scope):
    return (
        LabJoinRequest.objects.filter(**scope).order_by("-created_at", "-pk")
        .values("id", "lab__name", "applicant__username", "created_at", "status")
    )


def list_my_join_requests(*, user_id: int) -> QuerySet:
    return _join_rows(applicant_id=user_id)


def list_join_reviews(*, lab_id: int) -> QuerySet:
    """仅供已校验目标实验室当前负责人身份的页面调用。"""
    return _join_rows(lab_id=lab_id)


def _join_detail(rows, request_id):
    if not 0 < request_id < 2**63:
        raise ResourceNotFound()
    try:
        return rows.values(
            "id", "lab__name", "applicant__username", "created_at", "status", "reviewed_at", "review_reason",
        ).get(pk=request_id)
    except LabJoinRequest.DoesNotExist:
        raise ResourceNotFound() from None


def get_my_join_request(*, user_id: int, request_id: int) -> dict:
    return _join_detail(list_my_join_requests(user_id=user_id), request_id)


def get_join_review(*, lab_id: int, request_id: int) -> dict:
    return _join_detail(list_join_reviews(lab_id=lab_id), request_id)


def list_my_creation_requests(*, user_id: int) -> QuerySet:
    return (
        LabCreationRequest.objects.filter(applicant_id=user_id)
        .order_by("-created_at", "-pk")
        .values("id", "proposed_name", "status", "created_at")
    )


def list_creation_reviews() -> QuerySet:
    """仅供通过 require_platform_admin 的入口使用，含终态记录。"""
    return (
        LabCreationRequest.objects.order_by("-created_at", "-pk")
        .values("id", "proposed_name", "status", "created_at", "applicant__username")
    )


def _creation_detail(rows, request_id):
    if not 0 < request_id < 2**63:
        raise ResourceNotFound()
    try:
        return rows.values(
            "id", "proposed_name", "proposed_description", "applicant__username",
            "status", "created_at", "reviewed_at", "review_reason",
        ).get(pk=request_id)
    except LabCreationRequest.DoesNotExist:
        raise ResourceNotFound() from None


def get_my_creation_request(*, user_id: int, request_id: int) -> dict:
    return _creation_detail(list_my_creation_requests(user_id=user_id), request_id)


def get_creation_review(*, request_id: int) -> dict:
    return _creation_detail(list_creation_reviews(), request_id)


def _active_lab_memberships(lab_id: int) -> QuerySet[LabMembership]:
    return LabMembership.objects.filter(lab_id=lab_id, status=LabMembership.Status.ACTIVE)


def _effective_memberships() -> QuerySet[LabMembership]:
    return LabMembership.objects.filter(
        status=LabMembership.Status.ACTIVE,
        lab__status=Lab.Status.ACTIVE,
        user__account_type=User.AccountType.BUSINESS,
        user__is_active=True,
    )


def _effective_lab_memberships(lab_id: int) -> QuerySet[LabMembership]:
    return _effective_memberships().filter(lab_id=lab_id)


def list_my_labs(*, user_id: int) -> QuerySet:
    """仅供已验证的 BUSINESS 页面查询本人当前关系。"""
    return (
        _effective_memberships().filter(user_id=user_id)
        .order_by("lab__name", "lab_id")
        .values("lab_id", "lab__name", "role", "joined_at")
    )


def selected_lab(labs, selected):
    """Only a single canonical ID from the current user's effective labs is selectable."""
    return next((lab for lab in labs if selected == [str(lab["lab_id"])]), None)


def active_labs_with_leader_counts():
    """Platform governance only. One row per active lab, including those without leaders."""
    leaders = (
        _effective_lab_leaders(OuterRef("pk")).order_by()
        .values("lab_id").annotate(total=Count("pk")).values("total")
    )
    return Lab.objects.filter(status=Lab.Status.ACTIVE).annotate(
        effective_leader_count=Coalesce(Subquery(leaders), 0),
    )


def active_lab_counts():
    """Platform governance only. Share the list's effective leader count."""
    return active_labs_with_leader_counts().aggregate(
        running=Count("pk"), unstaffed=Count("pk", filter=Q(effective_leader_count=0)),
    )


def list_discoverable_labs(*, user_id: int) -> QuerySet:
    """调用方先验证 BUSINESS。仅投影公开字段和本人入口标志。"""
    mine = _effective_memberships().filter(user_id=user_id, lab_id=OuterRef("pk"))
    return (
        Lab.objects.filter(status=Lab.Status.ACTIVE)
        .annotate(is_member=Exists(mine))
        .order_by("name", "pk")
        .values("id", "name", "description", "is_member")
    )


def get_lab_overview(*, user_id: int, lab_id: int) -> dict:
    if not 0 < lab_id < 2**63:
        raise ResourceNotFound()
    try:
        return list_discoverable_labs(user_id=user_id).get(pk=lab_id)
    except Lab.DoesNotExist:
        raise ResourceNotFound() from None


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
