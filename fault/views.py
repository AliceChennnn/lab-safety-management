from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse

from common.exceptions import ResourceNotFound, StateConflict
from common.page_responses import business_read_page, protected_page
from common.safety_results import render_safety_result
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from equipment.services import EquipmentOccupationConflict
from org.models import LabMembership
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import get_lab_overview
from usage.selectors import InconsistentUsageMarker, equipment_occupation_for_viewer
from workflows import fault as workflow
from workflows.fault_lifecycle import Decision, apply_fault_decision

from .forms import FaultDecisionForm, FaultReportForm
from .models import FaultReport
from .presentation import DUPLICATE_REPORT_MESSAGE, FAULT_ESCALATION_HINT, first_report_facts
from .selectors import current_fault_detail, get_open_fault, local_fault_reports


def _member_scope(*, user_id, lab_id):
    membership = require_lab_member(user_id, lab_id)
    return {
        "lab": get_lab_overview(user_id=user_id, lab_id=lab_id),
        "membership": membership,
        "role": membership.role,
        "leader": membership.role == LabMembership.Role.LEADER,
    }


def _selected_equipment(request, lab_id):
    value = request.GET.get("equipment_id")
    if value is None:
        return None
    try:
        equipment_id = int(value)
    except ValueError:
        raise ResourceNotFound() from None
    if not 0 < equipment_id < 2**63:
        raise ResourceNotFound()
    equipment = get_equipment_in_lab(lab_id, equipment_id)
    if equipment.status == Equipment.Status.ARCHIVED:
        raise StateConflict("已归档的设备不能报告故障。")
    return equipment


@protected_page(
    "fault/report.html", methods=("GET", "HEAD", "POST"), post_scope=_member_scope,
    result_list="fault:my_reports", result_params=("lab_id",), result_label="查询我的故障报告",
    result_hint="请停止操作并联系现场负责人，按实验室安全流程处理设备。",
)
def report(request, *, lab_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        scope = _member_scope(user_id=user_id, lab_id=lab_id)
        equipment = _selected_equipment(request, lab_id)
        initial = {"equipment_id": equipment.pk} if equipment is not None else {}
        return {**scope, "form": FaultReportForm(lab_id=lab_id, initial=initial)}

    form = FaultReportForm(request.POST, lab_id=lab_id)
    if not form.is_valid():
        return render(request, "fault/report.html", {**scope, "form": form}, status=400)
    equipment = form.cleaned_data["equipment_id"]
    result = workflow.report_fault(
        request_ctx=request_ctx, lab_id=lab_id, equipment_id=equipment.pk,
        description=form.cleaned_data["description"],
        occurrence_stage=form.cleaned_data["occurrence_stage"],
    )
    if request.GET.get("show_result") == "1":
        return render_safety_result(
            request, title="故障首报已登记" if result.created else "已有故障报告",
            facts=first_report_facts(result),
            return_url=(reverse("fault:detail", args=(lab_id, result.report.pk)) if result.created else
                        reverse("fault:device_status", args=(lab_id, equipment.pk))),
            return_label="查看我的故障报告" if result.created else "查看设备故障状态",
        )
    if result.created:
        messages.success(request, "故障报告已提交，设备已暂停预约。")
        return redirect("fault:detail", lab_id=lab_id, fault_id=result.report.pk)
    messages.warning(request, DUPLICATE_REPORT_MESSAGE + FAULT_ESCALATION_HINT)
    return redirect("fault:device_status", lab_id=lab_id, equipment_id=equipment.pk)


@business_read_page("fault/my_reports.html")
def my_reports(request, *, user_id, lab_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = local_fault_reports(lab_id).filter(reporter=scope["membership"]).order_by("-reported_at", "-pk")
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {**scope, "page_obj": page}


@business_read_page("fault/my_reports.html")
def lab_history(request, *, user_id, lab_id):
    require_lab_leader(user_id, lab_id)
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = local_fault_reports(lab_id).order_by("-reported_at", "-pk")
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {**scope, "page_obj": page, "manage": True}


@business_read_page("fault/detail.html")
def detail(request, *, user_id, lab_id, fault_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    item = current_fault_detail(scope["membership"], fault_id, manage=scope["leader"])
    return _detail_context(scope, item)


def _decisions(item):
    if item.status == FaultReport.Status.REPORTED:
        return (Decision.CONFIRM, Decision.DISMISS)
    if item.status == FaultReport.Status.CONFIRMED:
        return (Decision.REPAIR, Decision.REPAIR_AND_REOPEN, Decision.SCRAP)
    if (item.status not in (FaultReport.Status.DISMISSED, FaultReport.Status.RESOLVED)
            or item.equipment.status != Equipment.Status.AVAILABLE
            or item.equipment.booking_open or hasattr(item, "booking_recovery")):
        return ()
    latest = local_fault_reports(item.equipment.lab_id).filter(equipment_id=item.equipment_id).order_by(
        "-reported_at", "-pk",
    ).values_list("pk", flat=True).first()
    return (Decision.REOPEN,) if latest == item.pk else ()


def _detail_context(scope, item, *, form=None):
    data = {**scope, "item": item}
    if scope["leader"] and (choices := _decisions(item)):
        occupation = equipment_occupation_for_viewer(
            user_id=scope["membership"].user_id, lab_id=item.equipment.lab_id, equipment_id=item.equipment_id,
        )
        data["occupation"] = occupation
        if occupation["state"] != "free":
            choices = tuple(choice for choice in choices if choice not in (
                Decision.REPAIR_AND_REOPEN, Decision.REOPEN, Decision.SCRAP,
            ))
        if choices:
            if form is not None:
                # Keep the entered note and field errors. Fresh choices govern the next submission.
                field = form.fields["decision"]
                field.choices = [(value, label) for value, label in field.choices if not value or value in choices]
            data["form"] = form if form is not None else FaultDecisionForm(decisions=choices)
    return data


def _leader_scope(*, user_id, lab_id, fault_id):
    member = require_lab_leader(user_id, lab_id)
    item = current_fault_detail(member, fault_id, manage=True)
    return {**_member_scope(user_id=user_id, lab_id=lab_id), "item": item}


@protected_page(methods=("POST",), post_scope=_leader_scope, result_list="fault:detail",
                result_params=("lab_id", "fault_id"), result_label="查询故障处理结果")
def handle(request, *, request_ctx, lab_id, fault_id, scope):
    allowed = _decisions(scope["item"])
    submitted = request.POST.get("decision")
    if submitted in Decision and submitted not in allowed:
        # A stale form is still an authorized attempt. The locked workflow
        # verifies the transition and records an independent business refusal.
        allowed = (Decision(submitted),)
    form = FaultDecisionForm(request.POST, decisions=allowed)
    if not form.is_valid():
        return render(request, "fault/detail.html", _detail_context(scope, scope["item"], form=form), status=400)
    decision = form.cleaned_data["decision"]
    try:
        confirmation = apply_fault_decision(request_ctx=request_ctx, lab_id=lab_id, fault_id=fault_id,
                                           decision=decision, note=form.cleaned_data.get("note", ""))
    except EquipmentOccupationConflict as error:
        current = _leader_scope(user_id=request_ctx.actor_id, lab_id=lab_id, fault_id=fault_id)
        context = _detail_context(current, current["item"], form=form)
        context["decision_error"] = error.safe_message
        return render(request, "fault/detail.html", context, status=409)
    except InconsistentUsageMarker:
        require_lab_leader(request_ctx.actor_id, lab_id)
        return render(request, "components/operation_result.html", {
            "result_heading": "本次操作未提交", "message": "设备占用标记与使用记录不一致，暂无法确认实际占用。",
            "result_url": reverse("usage:manage_list", args=(lab_id,)), "result_label": "核对实验室使用记录",
        }, status=503)
    if confirmation is not None:
        cancelled_count = len(confirmation.cancelled_ids)
        if request.GET.get("show_result") == "1":
            facts = [
                f"{confirmation.equipment_name}已从疑似故障转为确认故障，预约保持关闭。",
                f"本次取消了 {cancelled_count} 条未执行预约，已写入 {confirmation.cancellation_notices} 条预约取消站内通知。",
                f"故障确认已记入审计。实验室系统公告 #{confirmation.announcement_id} 已发布。",
                ("确认时设备仍有实际占用，请在现场安全停止后登记结束。"
                 if confirmation.occupied else "确认时未登记实际占用。"),
            ]
            return render_safety_result(request, title="故障已确认", facts=facts,
                                        return_url=reverse("fault:detail", args=(lab_id, fault_id)),
                                        return_label="查看故障详情")
        message = f"已确认故障，取消了 {cancelled_count} 条未执行预约。"
    else:
        message = {
            Decision.DISMISS: "已关闭误报，设备仍暂停预约。",
            Decision.REPAIR: "已记录维修完成，设备仍暂停预约。",
            Decision.REPAIR_AND_REOPEN: "已记录维修完成并恢复预约。",
            Decision.REOPEN: "设备已恢复预约。",
            Decision.SCRAP: "设备已报废归档。",
        }[decision]
    messages.success(request, message)
    return redirect("fault:detail", lab_id=lab_id, fault_id=fault_id)


@business_read_page("fault/device_status.html")
def device_status(request, *, user_id, lab_id, equipment_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    equipment = get_equipment_in_lab(lab_id, equipment_id)
    opened = get_open_fault(equipment.pk)
    return {
        **scope,
        "equipment": equipment,
        "has_open_fault": opened is not None,
        "open_fault_id": opened.pk if opened is not None and scope["leader"] else None,
    }
