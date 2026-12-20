"""受保护页面入口。写操作的事务、续期和审计由 workflow 自行负责。"""

import logging
from contextlib import contextmanager
from functools import wraps

from django.core.exceptions import SuspiciousOperation
from django.db import Error
from django.db.transaction import TransactionManagementError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.middleware import request_context, request_metadata
from accounts.models import User
from accounts.permissions import lock_session, require_authenticated, require_business_account, require_platform_admin
from accounts.services import refresh_locked_session
from audit.services import Action, Result, record_denial
from common.context import DeniedAuditContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, PostCommitError,
    InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict,
)
from common.transactions import observed_outer_transaction
from notice import selectors as notifications

logger = logging.getLogger(__name__)


class ObjectAccessDenied(AccessDenied):
    """已在允许查询的范围内确认对象存在，但无权访问内部信息。"""


def _deny(request, error, actor_id=None, role=ActorRole.ANONYMOUS):
    metadata = request_metadata(request)
    ctx = DeniedAuditContext(
        actor_id, role, Scope.PLATFORM, None, timezone.now(),
        metadata.request_id, metadata.source_ip,
    )
    record_denial(ctx=ctx, action=Action.PROTECTED_ACCESS, result=Result.DENIED,
                  reason_code=error.code)


def _foreground(request):
    """兼容未发送 Fetch Metadata 的普通浏览器，后台请求须携带可识别标记。"""
    headers = request.headers
    return (
        request.method == "GET"
        and headers.get("Sec-Fetch-Mode", "navigate") == "navigate"
        and headers.get("Sec-Fetch-Dest", "document") == "document"
        and not headers.get("X-Requested-With")
        and not headers.get("HX-Request")
        and not headers.get("Purpose")
        and not headers.get("Sec-Purpose")
    )


@contextmanager
def read_session(request, ctx, authorize):
    """前台 GET 锁内验证身份并读取页面数据，成功后续期一次。"""
    if not _foreground(request):
        yield authorize(ctx)
        request.unread_count = notifications.get_unread_count(ctx.actor_id)
        return

    # 仅更新认证活动时间，按 AUTH 顺序锁定，等待后再判定身份和对象范围。
    with observed_outer_transaction(request_id=ctx.request_id):
        if not User.objects.select_for_update().filter(pk=ctx.actor_id).exists():
            raise AuthRequired()
        lock_session(ctx)
        yield authorize(ctx)
        request.unread_count = notifications.get_unread_count(ctx.actor_id)
        refresh_locked_session(ctx, now=timezone.now())


def _verified_role(account, platform):
    admin = (account.account_type == User.AccountType.ADMIN
             if account is not None else platform is False)
    return ActorRole.PLATFORM_ADMIN if admin else ActorRole.BUSINESS_USER


def protected_page(template=None, *, platform=False, methods=("GET", "HEAD"),
                   result_list=None, result_params=(), post_scope=None, result_label="查询申请状态",
                   result_hint=None, not_found_denial=False):
    """GET 在授权查询后续期。POST 仅前置校验身份，写入及拒绝审计交给 workflow。"""
    login = "accounts:platform_login" if platform else "accounts:login"

    def decorate(load):
        @never_cache
        @require_http_methods(methods)
        @wraps(load)
        def page(request, **kwargs):
            def failure(status, message, *, heading=None):
                result_url = None
                if result_list and status in (409, 500, 503) and delegated:
                    result_url = reverse(result_list, kwargs={key: kwargs[key] for key in result_params})
                return render(request, "components/operation_result.html", {
                    "message": message, "result_url": result_url, "result_label": result_label,
                    "result_heading": heading if show_result else None, "platform": platform,
                    "result_hint": result_hint if delegated and status in (500, 503) else None,
                }, status=status)

            def technical_failure(error, status, message):
                heading = "暂时无法核实结果"
                if (show_result and delegated
                        and getattr(error, "rolled_back_request_id", None) == ctx.request_id):
                    heading = "本次操作未提交"
                    message = "本次业务更改已回滚，请先核对当前状态。"
                return failure(status, message, heading=heading)

            show_result = request.method == "POST" and request.GET.get("show_result") == "1"
            account = None
            delegated = False
            try:
                ctx = request_context(request)
                authorize = require_platform_admin if platform else require_business_account
                # None 表示两类账号共享的个人页面。
                if platform is None:
                    authorize = require_authenticated
                if request.method == "POST":
                    account = authorize(ctx)
                    # 仅就地显示表单时查询，重定向和异常页不查询。
                    request.unread_count = SimpleLazyObject(lambda: notifications.get_unread_count(account.pk))
                    if post_scope:
                        kwargs["scope"] = post_scope(user_id=account.pk, **kwargs)
                    delegated = True
                    return load(request, request_ctx=ctx, **kwargs)
                with read_session(request, ctx, authorize) as account:
                    identity = {"account": account} if platform is None else {"user_id": account.pk}
                    data = load(request, **identity, **kwargs)
                admin = account.account_type == User.AccountType.ADMIN if platform is None else platform
                return render(request, template, {**data, "platform": admin})
            except AuthRequired as error:
                if not delegated:
                    _deny(request, error)
                return redirect(login)
            except AccessDenied as error:
                if not delegated:
                    # 类型检查拒绝时，AUTH 已验证当前账号属于另一类型。
                    _deny(request, error, ctx.actor_id, _verified_role(account, platform))
                if isinstance(error, ObjectAccessDenied):
                    return failure(404, ResourceNotFound().safe_message)
                return failure(403, error.safe_message)
            except ResourceNotFound as error:
                if not_found_denial and not delegated and account is not None:
                    _deny(request, AccessDenied(), account.pk, _verified_role(account, platform))
                return failure(404, error.safe_message)
            except (InvalidInput, SuspiciousOperation):
                return failure(400, InvalidInput().safe_message)
            except (StateConflict, ResourceConflict) as error:
                return failure(409, error.safe_message, heading="当前状态不允许这项操作")
            except TransactionManagementError as error:
                return technical_failure(error, 500, "系统内部错误，请联系管理员。")
            except CommitOutcomeUnknown as error:
                return failure(503, error.safe_message, heading="提交结果待核实")
            except PostCommitError as error:
                return failure(503, error.safe_message, heading="事务已提交，请核对结果")
            except ServiceUnavailable as error:
                return failure(503, error.safe_message, heading="本次操作未提交")
            except Error as error:
                return technical_failure(error, 503, "服务暂时不可用，请先查询当前状态。")
            except Exception as error:
                logger.error("PAGE_ERROR request_id=%s type=%s",
                             request_metadata(request).request_id, type(error).__name__)
                return technical_failure(error, 500, "系统内部错误，请联系管理员。")

        return page
    return decorate


def business_read_page(template, *, not_found_denial=False):
    return protected_page(template, not_found_denial=not_found_denial)
