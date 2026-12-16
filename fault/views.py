from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render

from common.exceptions import ResourceNotFound, StateConflict
from common.page_responses import business_read_page, protected_page
from equipment.models import Equipment
from equipment.selectors import get_equipment_in_lab
from org.models import LabMembership
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import get_lab_overview
from workflows import fault as workflow

from .forms import FaultReportForm
from .models import FaultReport
from .selectors import get_open_fault


def _member_scope(*, user_id, lab_id):
    membership = require_lab_member(user_id, lab_id)
    return {
        "lab": get_lab_overview(user_id=user_id, lab_id=lab_id),
        "membership": membership,
        "role": membership.role,
        "leader": membership.role == LabMembership.Role.LEADER,
    }


def _local_reports(lab_id):
    return FaultReport.objects.filter(
        equipment__lab_id=lab_id,
        equipment__category__lab_id=lab_id,
        reporter__lab_id=lab_id,
    ).select_related("equipment")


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
    if result.created:
        messages.success(request, "故障报告已提交，设备已暂停预约。")
        return redirect("fault:detail", lab_id=lab_id, fault_id=result.report.pk)
    messages.info(request, "该设备已有未关闭的故障报告。")
    return redirect("fault:device_status", lab_id=lab_id, equipment_id=equipment.pk)


@business_read_page("fault/my_reports.html")
def my_reports(request, *, user_id, lab_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = _local_reports(lab_id).filter(reporter=scope["membership"]).order_by("-reported_at", "-pk")
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {**scope, "page_obj": page}


@business_read_page("fault/my_reports.html")
def lab_history(request, *, user_id, lab_id):
    require_lab_leader(user_id, lab_id)
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = _local_reports(lab_id).order_by("-reported_at", "-pk")
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {**scope, "page_obj": page, "manage": True}


@business_read_page("fault/detail.html")
def detail(request, *, user_id, lab_id, fault_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = _local_reports(lab_id)
    if not scope["leader"]:
        rows = rows.filter(reporter=scope["membership"])
    item = rows.filter(pk=fault_id).first() if 0 < fault_id < 2**63 else None
    if item is None:
        raise ResourceNotFound()
    return {**scope, "item": item}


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
