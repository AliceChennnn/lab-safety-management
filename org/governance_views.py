"""治理页面仅向协调层提交路径中的对象标识和明确确认。"""
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect

from accounts.middleware import request_context
from common.exceptions import InvalidInput
from common.page_responses import protected_page
from workflows import governance

from . import governance_queries as queries
from .models import LabMembership
from .permissions import require_active_lab
from .selectors import active_labs_with_leader_counts

TEMPLATE = "org/governance.html"


def _page(request, rows):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return page


@protected_page(TEMPLATE, platform=True)
def labs(request, *, user_id):
    selected = request.GET.get("leaders", "all")
    rows = active_labs_with_leader_counts()
    if selected == "staffed":
        rows = rows.filter(effective_leader_count__gt=0)
    elif selected == "unstaffed":
        rows = rows.filter(effective_leader_count=0)
    else:
        selected = "all"
    rows = rows.order_by("pk").values("id", "name", "effective_leader_count")
    return {"heading": "实验室治理", "mode": "labs", "leader_filter": selected,
            "page_obj": _page(request, rows)}


@protected_page(TEMPLATE, platform=True)
def leaders(request, *, user_id, lab_id):
    rows = queries.list_leader_targets(ctx=request_context(request), lab_id=lab_id)
    return {"heading": "负责人任免与解散", "mode": "leaders", "lab": require_active_lab(lab_id),
            "page_obj": _page(request, rows)}


@protected_page(TEMPLATE, not_found_denial=True)
def members(request, *, user_id, lab_id):
    ctx = request_context(request)
    mine = queries.get_my_current_membership(ctx=ctx, lab_id=lab_id)
    lab = require_active_lab(lab_id)
    data = {"heading": "成员关系", "mode": "members", "lab": lab, "mine": mine}
    if mine["role"] == LabMembership.Role.LEADER:
        rows = queries.list_current_members(ctx=ctx, lab_id=lab_id)
        data.update(review_lab=lab, page_obj=_page(request, rows))
    return data


@protected_page(TEMPLATE)
def history(request, *, user_id):
    rows = queries.list_my_membership_history(ctx=request_context(request))
    return {"heading": "我的历史成员关系", "mode": "history", "page_obj": _page(request, rows)}


def _confirm(request):
    if (request.FILES or set(request.POST) - {"csrfmiddlewaretoken", "confirm"}
            or request.POST.getlist("confirm") != ["on"]):
        raise InvalidInput()


def _membership_action(operation, message, *, platform=False, leaving=False):
    destination = "org:leaders" if platform else "org:members"
    if leaving:
        destination = "org:membership_history"

    @protected_page(platform=platform, methods=("POST",), result_list=destination,
                    result_params=() if leaving else ("lab_id",), result_label="查看成员关系")
    def submit(request, *, request_ctx, lab_id, membership_id):
        _confirm(request)
        operation(request_ctx=request_ctx, lab_id=lab_id, membership_id=membership_id)
        messages.success(request, message)
        return redirect(destination, **({} if leaving else {"lab_id": lab_id}))

    return submit


appoint = _membership_action(governance.appoint_lab_leader, "已任命负责人。", platform=True)
dismiss = _membership_action(governance.dismiss_lab_leader, "已免职，保留普通成员身份。", platform=True)
remove = _membership_action(governance.remove_lab_member, "已移除成员。")
leave = _membership_action(governance.exit_lab, "已退出实验室。", leaving=True)


@protected_page(platform=True, methods=("POST",), result_list="org:governance_labs", result_label="查看实验室列表")
def dissolve(request, *, request_ctx, lab_id):
    _confirm(request)
    governance.dissolve_lab(request_ctx=request_ctx, lab_id=lab_id, confirmed=True)
    messages.success(request, "实验室已解散并归档。")
    return redirect("org:governance_labs")
