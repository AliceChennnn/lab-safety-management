from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render

from common.exceptions import ResourceNotFound
from common.page_responses import business_read_page, protected_page
from fault.services import FaultReportResult
from org.permissions import require_lab_leader, require_lab_member
from reservation.selectors import _reservations_in_lab
from workflows import usage as workflow

from .models import UsageRecord
from .page_forms import FinishForm, StartForm


def _rows(member, *, manage=False, include_confirmed_result=False):
    reservations = _reservations_in_lab(member.lab_id)
    if not manage:
        reservations = reservations.filter(membership_id=member.pk)
    rows = UsageRecord.objects.filter(reservation__in=reservations)
    if manage:
        active = Q(activeusage__isnull=False, ended_at__isnull=True)
        if include_confirmed_result:
            active |= Q(ended_at__isnull=False) & (
                Q(ended_by_id=member.user_id, end_method=UsageRecord.EndMethod.LEADER)
                | Q(reservation__membership_id=member.pk)
            )
        rows = rows.filter(active)
    return rows.select_related("reservation__membership__user")


def _list(request, rows, *, lab=None, manage=False, history=False):
    page = Paginator(rows.order_by("-started_at", "-pk"), 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"lab": lab, "page_obj": page, "manage": manage, "history": history}


@business_read_page("usage/list.html")
def mine(request, *, user_id, lab_id):
    member = require_lab_member(user_id, lab_id)
    return _list(request, _rows(member), lab=member.lab)


@business_read_page("usage/list.html")
def manage_list(request, *, user_id, lab_id):
    leader = require_lab_leader(user_id, lab_id)
    return _list(request, _rows(leader, manage=True), lab=leader.lab, manage=True)


@business_read_page("usage/list.html")
def my_history(request, *, user_id):
    rows = UsageRecord.objects.filter(reservation__membership__user_id=user_id).values(
        "reservation__lab_name_snapshot", "reservation__equipment_name_snapshot", "started_at", "ended_at",
    )
    return _list(request, rows, history=True)


def _detail(*, user_id, lab_id, usage_id, manage):
    member = require_lab_leader(user_id, lab_id) if manage else require_lab_member(user_id, lab_id)
    if not 0 < usage_id < 2**63:
        raise ResourceNotFound()
    item = _rows(member, manage=manage, include_confirmed_result=manage).filter(pk=usage_id).first()
    if item is None:
        raise ResourceNotFound()
    return {"lab": member.lab, "item": item, "manage": manage,
            "delegated": item.reservation.membership_id != member.pk}


def _my_scope(**kwargs):
    return _detail(**kwargs, manage=False)


def _manage_scope(**kwargs):
    return _detail(**kwargs, manage=True)


@business_read_page("usage/detail.html")
def my_detail(request, *, user_id, lab_id, usage_id):
    scope = _my_scope(user_id=user_id, lab_id=lab_id, usage_id=usage_id)
    return {**scope, "form": FinishForm()}


@business_read_page("usage/detail.html")
def manage_detail(request, *, user_id, lab_id, usage_id):
    scope = _manage_scope(user_id=user_id, lab_id=lab_id, usage_id=usage_id)
    return {**scope, "form": FinishForm(delegated=scope["delegated"])}


def _start_scope(*, user_id, lab_id, reservation_id):
    member = require_lab_member(user_id, lab_id)
    if not 0 < reservation_id < 2**63:
        raise ResourceNotFound()
    reservation = _reservations_in_lab(lab_id).filter(pk=reservation_id, membership_id=member.pk).first()
    if reservation is None:
        raise ResourceNotFound()
    return {"lab": member.lab, "reservation": reservation}


@protected_page(
    "usage/start.html", methods=("GET", "HEAD", "POST"), post_scope=_start_scope,
    result_list="reservation:my_detail", result_params=("lab_id", "reservation_id"),
    result_label="查询预约及使用状态",
    result_hint="如发现设备故障，请停止操作并联系现场负责人。",
)
def start(request, *, lab_id, reservation_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        return {**_start_scope(user_id=user_id, lab_id=lab_id, reservation_id=reservation_id), "form": StartForm()}
    form = StartForm(request.POST)
    if not form.is_valid():
        return render(request, "usage/start.html", {**scope, "form": form}, status=400)
    result = workflow.start_usage(
        request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id,
        fault_description=form.cleaned_data["fault_description"] if form.cleaned_data["fault_found"] else None,
    )
    if isinstance(result, FaultReportResult):
        if result.created:
            messages.success(request, "故障已记录并停止预约开放。请停止操作并联系实验室负责人。")
        else:
            messages.info(request, "设备已有开放故障。请停止操作并联系实验室负责人。")
        return redirect("reservation:my_detail", lab_id=lab_id, reservation_id=reservation_id)
    return redirect("usage:my_detail", lab_id=lab_id, usage_id=result.pk)


def _finish_page(request, request_ctx, lab_id, usage_id, scope):
    form = FinishForm(request.POST, delegated=scope["delegated"])
    if not form.is_valid():
        return render(request, "usage/detail.html", {**scope, "form": form}, status=400)
    kwargs = dict(form.cleaned_data)
    kwargs["fault_description"] = kwargs["fault_description"] or None
    workflow.finish_usage(request_ctx=request_ctx, lab_id=lab_id, usage_id=usage_id, **kwargs)
    messages.success(request, "使用结束已登记。")
    if scope["manage"]:
        return redirect("usage:manage_detail", lab_id=lab_id, usage_id=usage_id)
    return redirect("usage:my_detail", lab_id=lab_id, usage_id=usage_id)


@protected_page(
    methods=("POST",), post_scope=_my_scope, result_list="usage:my_detail",
    result_params=("lab_id", "usage_id"), result_label="查询使用状态",
)
def finish(request, *, request_ctx, lab_id, usage_id, scope):
    return _finish_page(request, request_ctx, lab_id, usage_id, scope)


@protected_page(
    methods=("POST",), post_scope=_manage_scope, result_list="usage:manage_detail",
    result_params=("lab_id", "usage_id"), result_label="查询使用状态",
)
def manage_finish(request, *, request_ctx, lab_id, usage_id, scope):
    return _finish_page(request, request_ctx, lab_id, usage_id, scope)
