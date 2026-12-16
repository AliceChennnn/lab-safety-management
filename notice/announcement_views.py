"""Protected announcement pages. Only manual announcements have POST routes."""
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse

from accounts.middleware import request_context
from accounts.models import User
from common.exceptions import AccessDenied, AuthRequired
from common.page_responses import _deny, protected_page
from common.enums import ActorRole
from org.models import LabMembership
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import get_lab_overview

from . import announcement_queries as queries
from .announcement_actions import apply_manual_form
from .announcement_forms import EditAnnouncementForm, PublishAnnouncementForm, WithdrawAnnouncementForm
from .models import Announcement


def _navigation(account, lab_id, manage):
    scope = {} if lab_id is None else {"lab_id": lab_id}
    lab = None
    can_manage = account.account_type == User.AccountType.ADMIN
    if lab_id is not None:
        membership = require_lab_member(account.pk, lab_id)
        can_manage = membership.role == LabMembership.Role.LEADER
        lab = get_lab_overview(user_id=account.pk, lab_id=lab_id)
    return {
        "lab": lab, "manage": manage,
        "list_url": reverse("announcements:list", kwargs=scope),
        "manage_url": reverse("announcements:manage", kwargs=scope) if can_manage else None,
    }


@protected_page("notice/announcement_list.html", platform=None)
def listing(request, *, account, lab_id=None, manage=False):
    page = queries.announcement_page(
        ctx=request_context(request), lab_id=lab_id, manage=manage, number=request.GET.get("page"),
    )
    data = _navigation(account, lab_id, manage)
    link = "announcements:manage_detail" if manage else "announcements:detail"
    for row in page:
        args = [row["id"]] if lab_id is None else [lab_id, row["id"]]
        row["url"] = reverse(link, args=args)
    if manage:
        data["publish_form"] = PublishAnnouncementForm()
        data["publish_url"] = reverse("announcements:publish", args=[] if lab_id is None else [lab_id])
    return {**data, "page_obj": page}


@protected_page("notice/announcement_detail.html", platform=None)
def detail(request, *, account, announcement_id, lab_id=None, manage=False):
    query = queries.get_manageable_announcement if manage else queries.get_announcement
    row = query(ctx=request_context(request), lab_id=lab_id, announcement_id=announcement_id)
    data = _navigation(account, lab_id, manage)
    if manage and row["status"] == Announcement.Status.PUBLISHED:
        data["edit_form"] = EditAnnouncementForm(announcement=row)
        data["withdraw_form"] = WithdrawAnnouncementForm()
        args = [announcement_id] if lab_id is None else [lab_id, announcement_id]
        data["edit_url"] = reverse("announcements:edit", args=args)
        data["withdraw_url"] = reverse("announcements:withdraw", args=args)
    return {**data, "row": row}


def _leader_scope(*, user_id, lab_id, **kwargs):
    return require_lab_leader(user_id, lab_id)


def manual_action(operation, *, platform):
    success = {"publish": "公告已发布。", "edit": "公告已更新。", "withdraw": "公告已撤回。"}[operation]

    @protected_page(
        methods=("POST",), platform=platform, post_scope=None if platform else _leader_scope,
        result_list="announcements:manage", result_params=() if platform else ("lab_id",),
        result_label="返回公告管理",
    )
    def post(request, *, request_ctx, lab_id=None, announcement_id=None, scope=None):
        try:
            row = apply_manual_form(
                request_ctx=request_ctx, lab_id=lab_id, announcement_id=announcement_id,
                operation=operation, data=request.POST, files=request.FILES,
            )
        except AuthRequired as error:
            _deny(request, error)
            raise
        except AccessDenied as error:
            role = ActorRole.PLATFORM_ADMIN if platform else ActorRole.BUSINESS_USER
            _deny(request, error, request_ctx.actor_id, role)
            raise
        messages.success(request, success)
        args = [row.pk] if lab_id is None else [lab_id, row.pk]
        return redirect("announcements:manage_detail", *args)

    return post
