from django.contrib import messages
from django.core.paginator import Paginator
from django import forms
from django.conf import settings
from django.contrib.auth.forms import UsernameField
from django.db import Error
from django.db.transaction import TransactionManagementError
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from audit.services import Action, Result, record_denial
from common.context import DeniedAuditContext
from common.enums import ActorRole, Scope
from common.exceptions import AuthRequired, BusinessError, InvalidInput, ServiceUnavailable, StateConflict
from common.page_responses import protected_page, read_session
from common.safety_results import render_safety_result
from common.workbench import business_home, platform_home
from org.selectors import pending_creation_count

from .forms import BusinessRegistrationForm
from .middleware import request_context, request_metadata
from .models import User
from .permissions import require_authenticated
from .services import authenticate_login, change_password, logout_current, refresh_session, register_business
from workflows import accounts as account_workflow


class LoginForm(forms.Form):
    username = UsernameField(label="用户名", max_length=150)
    password = forms.CharField(label="密码", strip=False, max_length=128, widget=forms.PasswordInput)


class PasswordChangeForm(forms.Form):
    old_password = forms.CharField(label="原密码", strip=False, max_length=128, widget=forms.PasswordInput)
    new_password = forms.CharField(label="新密码", strip=False, max_length=128, widget=forms.PasswordInput)
    confirmation = forms.CharField(label="确认新密码", strip=False, max_length=128, widget=forms.PasswordInput)

    def clean_confirmation(self):
        confirmation = self.cleaned_data["confirmation"]
        if "new_password" in self.cleaned_data and self.cleaned_data["new_password"] != confirmation:
            raise forms.ValidationError("两次新密码不一致。")
        return confirmation


def _form(request, title, form=None, *, error=None, error_code=None, status=200):
    context = {"title": title, "form": form, "error": error, "error_code": error_code}
    return render(request, "accounts/form.html", context, status=status)


def _unavailable(request, error):
    if isinstance(error, TransactionManagementError):
        return _form(request, "内部错误", error_code="TRANSACTION_MANAGEMENT_ERROR",
                     error="系统内部错误，请联系管理员。", status=500)
    if isinstance(error, Error):
        error = ServiceUnavailable()
    message = error.safe_message
    if isinstance(error, ServiceUnavailable):
        message = "本次操作未提交。" + message
    return _form(request, "操作提示", error_code=error.code, error=message, status=503)


def _require_login(request):
    metadata = request_metadata(request)
    ctx = DeniedAuditContext(None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, timezone.now(),
                             metadata.request_id, metadata.source_ip)
    record_denial(ctx=ctx, action=Action.PROTECTED_ACCESS, result=Result.DENIED,
                  reason_code="AUTH_REQUIRED")
    return redirect("accounts:login")


def _return_to_login(request):
    entry = "accounts:platform_login" if request.user.account_type == User.AccountType.ADMIN else "accounts:login"
    return redirect(entry)


@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("password1", "password2")
@sensitive_variables("form")
def register_view(request):
    form = BusinessRegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            register_business(username=form.cleaned_data["username"], password=form.cleaned_data["password1"],
                              request_ctx=request_metadata(request))
        except StateConflict as error:
            return _form(request, "注册业务账号", form, error=error.safe_message, status=409)
        except InvalidInput as error:
            return _form(request, "注册业务账号", form, error=error.safe_message, status=400)
        except (BusinessError, Error) as error:
            return _unavailable(request, error)
        return redirect("accounts:login")
    return _form(request, "注册业务账号", form, status=400 if request.method == "POST" else 200)


@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("password")
@sensitive_variables("form", "result")
def login_view(request, *, expected_type=User.AccountType.BUSINESS):
    title = "平台管理员登录" if expected_type == User.AccountType.ADMIN else "业务账号登录"
    form = LoginForm(request.POST if request.method == "POST" else None)
    if request.method == "GET":
        return _form(request, title, form)
    valid = form.is_valid()
    try:
        result = authenticate_login(
            username=form.cleaned_data["username"] if valid else "",
            password=form.cleaned_data["password"] if valid else "",
            expected_type=expected_type,
            request_ctx=request_metadata(request),
        )
    except (BusinessError, Error) as error:
        return _unavailable(request, error)
    if result.session_key is None:
        return _form(request, title, LoginForm(), error="无法登录，请检查账号或密码。", status=400)
    rotate_token(request)
    response = redirect("accounts:home")
    response.set_cookie(
        settings.SESSION_COOKIE_NAME, result.session_key, httponly=True, samesite="Lax",
        secure=settings.SESSION_COOKIE_SECURE or request.is_secure(), path=settings.SESSION_COOKIE_PATH,
        domain=settings.SESSION_COOKIE_DOMAIN,
    )
    return response


@never_cache
@require_http_methods(["GET", "HEAD"])
def home(request):
    try:
        ctx = request_context(request)
        with read_session(request, ctx, require_authenticated) as user:
            data = {"account": user}
            if user.account_type == User.AccountType.ADMIN:
                data["pending_count"] = pending_creation_count()
                data.update(platform_home(ctx))
            elif user.account_type == User.AccountType.BUSINESS:
                data.update(business_home(request, ctx, user.pk))
    except AuthRequired:
        if request_metadata(request).previous_session_key is not None:
            return _require_login(request)
        return redirect("accounts:login")
    except (BusinessError, Error) as error:
        return _unavailable(request, error)
    return render(request, "accounts/home.html", data)


@never_cache
@require_POST
def logout_view(request):
    try:
        logout_current(request_context(request))
    except AuthRequired:
        return _require_login(request)
    except (BusinessError, Error) as error:
        return _unavailable(request, error)
    return _return_to_login(request)


@never_cache
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("old_password", "new_password", "confirmation")
@sensitive_variables("form", "ctx")
def password_view(request):
    form = PasswordChangeForm(request.POST if request.method == "POST" else None)
    try:
        ctx = request_context(request)
        if request.method == "GET":
            refresh_session(ctx)
        elif form.is_valid():
            change_password(ctx, old_password=form.cleaned_data["old_password"],
                            new_password=form.cleaned_data["new_password"])
            return _return_to_login(request)
    except AuthRequired:
        return _require_login(request)
    except InvalidInput as error:
        return _form(request, "修改密码", form, error=error.safe_message, status=400)
    except (BusinessError, Error) as error:
        return _unavailable(request, error)
    return _form(request, "修改密码", form, status=400 if request.method == "POST" else 200)


@protected_page("accounts/platform_list.html", platform=True)
def platform_accounts(request, *, user_id):
    query = request.GET.get("q", "").strip()[:150]
    rows = User.objects.all().order_by("username", "pk")
    if query:
        rows = rows.filter(username__icontains=query)
    page_obj = Paginator(rows, 20).get_page(request.GET.get("page", 1))
    return {"page_obj": page_obj, "query": query, "current_user_id": user_id}


def _account_target_id(user_id):
    if not 0 < user_id < 2**63:
        raise InvalidInput()
    return user_id


@protected_page(platform=True, methods=("POST",), result_list="accounts:platform_accounts",
                result_label="返回账号管理", result_hint="请核对该账号的当前状态及操作审计。")
def platform_account_disable(request, *, request_ctx, user_id):
    user_id = _account_target_id(user_id)
    result = account_workflow.disable_account_with_result(request_ctx=request_ctx, target_user_id=user_id)
    account = result.account
    title = f"账号 {account.get_username()} 已禁用"
    list_url = reverse("accounts:platform_accounts")
    if request.GET.get("show_result") == "1":
        facts = ["停用前签发的所有会话已失效。恢复账号后需要重新登录。"]
        if account.account_type == User.AccountType.BUSINESS:
            facts.extend([
                f"因本次停用取消的未开始预约：{result.cancelled_reservations} 条。",
                f"因本次停用取消的待审请假：{result.cancelled_pending_leaves} 条。已批准请假按原有效期处理。",
                f"因本次停用失效的待审设备策略申请：{result.invalidated_policy_requests} 条。",
                f"本次新增账号停用异常：{result.new_usage_anomalies} 条。",
                f"停用提交时仍保留的实际占用：{result.retained_occupations} 条。"
                + ("这些使用的继续授权已终止，须在现场安全停止后登记结束。" if result.retained_occupations else ""),
            ])
        facts.append("账号停用成功审计已记录，账号停用通知已写入该账号的站内收件箱。")
        return render_safety_result(
            request, title=title, facts=facts, return_url=list_url, return_label="返回账号管理", platform=True,
        )
    messages.success(request, f"{title}。")
    return redirect(list_url)


@protected_page(platform=True, methods=("POST",), result_list="accounts:platform_accounts")
def platform_account_restore(request, *, request_ctx, user_id):
    user_id = _account_target_id(user_id)
    target = account_workflow.restore_account(request_ctx=request_ctx, target_user_id=user_id)
    messages.success(request, f"账号 {target.get_username()} 已恢复。")
    return redirect(reverse("accounts:platform_accounts"))
