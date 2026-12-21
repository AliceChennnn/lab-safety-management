from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from accounts.middleware import request_context
from common.exceptions import InvalidInput
from common.page_responses import protected_page
from equipment.forms import StrictForm
from org.permissions import require_lab_member
from org.selectors import get_lab_overview
from workflows import leave

from . import selectors
from .forms import LeaveForm, RejectForm
from .services import InvalidLeaveTime, OverlappingLeave

_LABELS = {
    "PENDING": "待审批", "APPROVED": "已批准", "REJECTED": "已驳回", "WITHDRAWN": "已撤回",
    "CANCELLED": "已取消", "EXPIRED": "已过期", "COMPLETED": "已结束", "TERMINATED": "已终止",
}


def _label(row, now):
    status = row["status"]
    if status == "PENDING" and row["start_at"] <= now:
        return "已到开始时间，待同步过期"
    if status == "APPROVED" and row.get("effective_end_at", row["end_at"]) <= now:
        return "已到截止时间，待同步结束"
    return _LABELS[status]


@protected_page("leave/list.html")
def history(request, *, user_id):
    rows = selectors.list_my_leave_history(ctx=request_context(request))
    now = timezone.now()
    for row in rows:
        row["label"] = _label(row, now)
    return {"rows": rows, "history": True, "title": "我的请假历史"}


@protected_page("leave/detail.html")
def history_detail(request, *, user_id, leave_id):
    row = selectors.history_detail(user_id=user_id, leave_id=leave_id)
    return {"row": row, "history": True, "label": _label(row, timezone.now()),
            "impact": selectors.approval_impact(row, user_id=user_id)}


@protected_page("leave/list.html")
def current(request, *, user_id, lab_id, review=False):
    now = timezone.now()
    rows = selectors.list_current_leaves(user_id=user_id, lab_id=lab_id, review=review, now=now)
    for row in rows:
        row["label"] = _label(row, now)
    return {"rows": rows, "review": review, "lab": get_lab_overview(user_id=user_id, lab_id=lab_id),
            "title": "请假审批" if review else "我的请假"}


@protected_page("leave/detail.html")
def detail(request, *, user_id, lab_id, leave_id, review=False):
    row = selectors.current_detail(user_id=user_id, lab_id=lab_id, leave_id=leave_id, review=review)
    now = timezone.now()
    pending = row["status"] == "PENDING" and row["start_at"] > now
    approved = row["status"] == "APPROVED" and row["effective_end_at"] > now
    return {
        "lab": get_lab_overview(user_id=user_id, lab_id=lab_id),
        "review": review, "row": row, "label": _label(row, now), "form": RejectForm(),
        "impact": selectors.approval_impact(row, user_id=user_id, review=review),
        "decide": review and pending and row["membership__user_id"] != user_id,
        "withdraw": not review and pending,
        "cancel": not review and approved and row["start_at"] > now,
        "early": not review and approved and row["start_at"] <= now,
    }


def _form(request, cls):
    if request.FILES or any(len(request.POST.getlist(key)) != 1 for key in request.POST):
        raise InvalidInput()
    return cls(request.POST)


@protected_page("leave/new.html", methods=("GET", "HEAD", "POST"),
                result_list="leave:mine", result_params=("lab_id",))
def new(request, *, lab_id, user_id=None, request_ctx=None):
    actor = request_ctx.actor_id if request_ctx else user_id
    require_lab_member(actor, lab_id)
    lab = get_lab_overview(user_id=actor, lab_id=lab_id)
    if request.method != "POST":
        return {"lab": lab, "form": LeaveForm()}
    form = _form(request, LeaveForm)
    status = 400
    if form.is_valid():
        try:
            row = leave.submit_leave(request_ctx=request_ctx, lab_id=lab_id, **form.cleaned_data)
        except InvalidLeaveTime as error:
            form.add_error(error.field, error.safe_message)
        except OverlappingLeave:
            form.add_error("start_at", "这段时间与本人待审批或已批准的请假重叠，请调整时段。")
            status = 409
        else:
            message = (f"请假已免审批通过，本次实际取消 {row.cancelled_reservation_count} 笔预约。"
                       if row.status == "APPROVED" else "请假申请已提交。")
            messages.success(request, message)
            return redirect("leave:detail", lab_id, row.pk)
    return render(request, "leave/new.html", {"lab": lab, "form": form}, status=status)


def _action(operation, message, *, review=False, form_class=StrictForm):
    destination = "leave:review_detail" if review else "leave:detail"

    @protected_page(methods=("POST",), result_list=destination, result_params=("lab_id", "leave_id"))
    def post(request, *, request_ctx, lab_id, leave_id):
        form = _form(request, form_class)
        if not form.is_valid():
            raise InvalidInput()
        row = operation(request_ctx=request_ctx, lab_id=lab_id, leave_id=leave_id, **form.cleaned_data)
        messages.success(request, message.format(count=row.cancelled_reservation_count))
        return redirect(destination, lab_id, leave_id)

    return post


approve = _action(leave.approve_leave, "请假已批准，本次实际取消 {count} 笔预约。", review=True)
reject = _action(leave.reject_leave, "请假已驳回。", review=True, form_class=RejectForm)
withdraw = _action(leave.withdraw_leave, "申请已撤回。")
cancel = _action(leave.cancel_future_leave, "请假已取消，原预约不会恢复。")
early = _action(leave.end_leave_early, "请假已提前结束，原预约不会恢复。")
