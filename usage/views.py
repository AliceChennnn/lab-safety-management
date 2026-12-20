from math import ceil

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from common.exceptions import ResourceNotFound, ServiceUnavailable, StateConflict
from common.page_responses import business_read_page, protected_page
from common.safety_results import render_safety_result
from equipment.models import Equipment
from fault.presentation import DUPLICATE_REPORT_MESSAGE, FAULT_ESCALATION_HINT, first_report_facts
from fault.services import FaultReportResult
from org.permissions import require_lab_leader, require_lab_member
from qualification.selectors import qualification_application_action
from reservation.models import Reservation
from reservation.selectors import _reservations_in_lab
from reservation.validation import START_GRACE_PERIOD
from workflows import usage as workflow

from .models import UsageAnomaly, UsageRecord
from .page_forms import FinishForm, StartForm
from .selectors import current_usage_detail, current_usage_rows, lab_usage_monitor_rows, my_current_usage_rows
from .services import FAULT_CONDITION, QualificationBlockedForStart, UsageStartBlocked, require_normal_usage_start


def _list(request, rows, *, lab=None, history=False):
    page = Paginator(rows.order_by("-started_at", "-pk"), 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"lab": lab, "page_obj": page, "history": history}


@business_read_page("usage/list.html")
def mine(request, *, user_id, lab_id):
    member = require_lab_member(user_id, lab_id)
    return _list(request, current_usage_rows(member), lab=member.lab)


_ANOMALY_LABELS = {
    UsageAnomaly.Type.OVERDUE: "使用超时",
    UsageAnomaly.Type.QUALIFICATION_LOST: "资格失效",
    UsageAnomaly.Type.ACCOUNT_DISABLED: "账号已停用",
    UsageAnomaly.Type.EQUIPMENT_FAULT: "设备故障",
    UsageAnomaly.Type.POLICY_CHANGED: "设备策略变更",
    UsageAnomaly.Type.MEMBERSHIP_LOST: "成员关系已终止",
}


def _monitor_page(request, rows, now):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    for item in page.object_list:
        seconds = (item.reservation.end_at - now).total_seconds()
        item.remaining_minutes = max(0, ceil(seconds / 60))
        item.anomaly_labels = [_ANOMALY_LABELS[event.anomaly_type] for event in item.anomalies]
    return page


@business_read_page("usage/current.html")
def current(request, *, user_id):
    now = timezone.now()
    rows = my_current_usage_rows(user_id=user_id, now=now)
    return {"page_obj": _monitor_page(request, rows, now)}


@business_read_page("usage/current.html")
def manage_list(request, *, user_id, lab_id):
    leader = require_lab_leader(user_id, lab_id)
    now = timezone.now()
    rows = lab_usage_monitor_rows(lab_id=leader.lab_id, now=now)
    return {"page_obj": _monitor_page(request, rows, now), "lab": leader.lab, "manage": True}


@business_read_page("usage/list.html")
def my_history(request, *, user_id):
    rows = UsageRecord.objects.filter(reservation__membership__user_id=user_id).values(
        "reservation__lab_name_snapshot", "reservation__equipment_name_snapshot", "started_at", "ended_at",
    )
    return _list(request, rows, history=True)


def _detail(*, user_id, lab_id, usage_id, manage):
    member = require_lab_leader(user_id, lab_id) if manage else require_lab_member(user_id, lab_id)
    item = current_usage_detail(member, usage_id, manage=manage)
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
    reservation = _reservations_in_lab(lab_id).select_related("equipment").filter(
        pk=reservation_id, membership_id=member.pk,
    ).first()
    if reservation is None:
        raise ResourceNotFound()
    return {"lab": member.lab, "reservation": reservation, "membership": member}


def _start_form_context(scope, form, *, blocked=None):
    context = {**scope, "form": form}
    reservation = scope["reservation"]
    if reservation.equipment.status == Equipment.Status.ARCHIVED:
        return {**context, "equipment_archived": True}
    if reservation.status == Reservation.Status.APPROVED:
        context["start_deadline"] = reservation.start_at + START_GRACE_PERIOD
    if blocked is None:
        try:
            require_normal_usage_start(reservation=reservation, now=timezone.now())
        except (StateConflict, ServiceUnavailable) as error:
            blocked = error
    if blocked is not None:
        # This is only a display-time restriction. POST still validates all start conditions under lock.
        field = form.fields["fault_found"]
        field.choices = [choice for choice in field.choices if choice[0] == "on"]
        context["start_blocked"] = blocked.safe_message
        if isinstance(blocked, UsageStartBlocked):
            context["start_suggestion"] = blocked.suggestion
        if isinstance(blocked, QualificationBlockedForStart):
            context["qualification_action"] = qualification_application_action(
                user_id=scope["membership"].user_id, lab_id=scope["lab"].pk, category_id=blocked.category_id,
            )
    return context


@protected_page(
    "usage/start.html", methods=("GET", "HEAD", "POST"), post_scope=_start_scope,
    result_list="reservation:my_detail", result_params=("lab_id", "reservation_id"),
    result_label="查询预约及使用状态",
    result_hint="如发现设备故障，请停止操作并联系现场负责人。",
)
def start(request, *, lab_id, reservation_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        scope = _start_scope(user_id=user_id, lab_id=lab_id, reservation_id=reservation_id)
        return _start_form_context(scope, StartForm())
    form = StartForm(request.POST)
    if not form.is_valid():
        return render(request, "usage/start.html", _start_form_context(scope, form), status=400)
    try:
        result = workflow.start_usage(
            request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id,
            fault_description=form.cleaned_data["fault_description"] if form.cleaned_data["fault_found"] else None,
        )
    except QualificationBlockedForStart as error:
        return render(request, "usage/start.html", _start_form_context(scope, form, blocked=error), status=409)
    if isinstance(result, FaultReportResult):
        if request.GET.get("show_result") == "1":
            return render_safety_result(
                request, title="故障首报已登记" if result.created else "已有故障报告",
                facts=[*first_report_facts(result), "本次检查未开始使用设备，请按现场规程处理。"],
                return_url=reverse("reservation:my_detail", args=(lab_id, reservation_id)), return_label="查看我的预约",
            )
        if result.created:
            messages.success(request, "故障已记录并停止预约开放。请停止操作并联系实验室负责人。")
        else:
            messages.warning(request, DUPLICATE_REPORT_MESSAGE + FAULT_ESCALATION_HINT)
        return redirect("reservation:my_detail", lab_id=lab_id, reservation_id=reservation_id)
    return redirect("usage:my_detail", lab_id=lab_id, usage_id=result.pk)


def _finish_page(request, request_ctx, lab_id, usage_id, scope):
    form = FinishForm(request.POST, delegated=scope["delegated"])
    if not form.is_valid():
        return render(request, "usage/detail.html", {**scope, "form": form}, status=400)
    kwargs = dict(form.cleaned_data)
    kwargs["fault_description"] = kwargs["fault_description"] or None
    if kwargs["condition"] == FAULT_CONDITION:
        outcome = workflow.finish_usage_with_result(request_ctx=request_ctx, lab_id=lab_id, usage_id=usage_id, **kwargs)
        if request.GET.get("show_result") == "1":
            detail = "usage:manage_detail" if scope["manage"] else "usage:my_detail"
            return render_safety_result(
                request, title="已结束使用并登记故障" if outcome.fault.created else "已结束使用，设备已有故障报告",
                facts=first_report_facts(outcome.fault, usage_finished=True),
                return_url=reverse(detail, args=(lab_id, outcome.usage.pk)), return_label="查看使用记录",
            )
        if not outcome.fault.created:
            messages.warning(request, DUPLICATE_REPORT_MESSAGE + FAULT_ESCALATION_HINT)
    else:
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
