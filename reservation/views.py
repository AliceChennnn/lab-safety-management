from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.db.transaction import TransactionManagementError
from django.shortcuts import redirect, render
from django.utils import timezone

from common.exceptions import InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict
from common.page_responses import business_read_page, protected_page
from equipment.forms import StrictForm
from equipment.models import Equipment
from equipment.selectors import booking_open_for_display, get_equipment_in_lab
from leave.selectors import cancelling_leave_id
from org.permissions import require_lab_leader, require_lab_member
from qualification.selectors import QualificationIntervalNotCovered, qualification_application_action
from usage.services import QualificationBlockedForStart, UsageStartBlocked, require_normal_usage_start
from workflows import reservation as workflow

from .models import Reservation
from .page_forms import CancellationForm, IntervalForm, ReviewForm
from .recommendations import recommend_for_reservation_conflict
from .selectors import (
    _reservations_in_lab, current_reservation_detail, has_reservation_conflict, rebookable_equipment, visible_reservations,
)
from .validation import START_GRACE_PERIOD, validate_reservation_interval


def _mine(user_id, lab_id):
    member = require_lab_member(user_id, lab_id)
    return member, visible_reservations(_reservations_in_lab(lab_id).filter(membership_id=member.pk))


def _managed(user_id, lab_id):
    leader = require_lab_leader(user_id, lab_id)
    return leader, visible_reservations(_reservations_in_lab(lab_id))


def _list(request, rows, *, lab=None, manage=False, history=False):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"lab": lab, "page_obj": page, "manage": manage, "history": history}


def _conflict_alternatives(*, user_id, lab_id, equipment_id, form, now):
    try:
        with transaction.atomic():
            devices = recommend_for_reservation_conflict(
                user_id=user_id, lab_id=lab_id, equipment_id=equipment_id, now=now, **form.cleaned_data,
            )
    except InvalidInput:
        # A previously valid interval can elapse before the post-conflict read.
        return {}
    except TransactionManagementError:
        raise
    except (DatabaseError, ServiceUnavailable):
        # A failure of the optional lookup does not change the known submission outcome.
        return {"alternatives_unavailable": True}
    return {"alternatives": devices}


@business_read_page("reservation/availability.html")
def availability(request, *, user_id, lab_id, equipment_id):
    member = require_lab_member(user_id, lab_id)
    equipment = get_equipment_in_lab(lab_id, equipment_id)
    form = IntervalForm(request.GET or None)
    result, conflict, recommendations = None, False, {}
    open_for_booking = booking_open_for_display(lab_id=lab_id, equipment_id=equipment.pk)
    if open_for_booking and form.is_bound and form.is_valid():
        start_at, end_at = form.cleaned_data["start_at"], form.cleaned_data["end_at"]
        now = timezone.now()
        try:
            validate_reservation_interval(start_at=start_at, end_at=end_at, now=now)
        except InvalidInput as error:
            form.add_error(None, error.safe_message)
        else:
            conflict = has_reservation_conflict(
                equipment_id=equipment.pk, start_at=start_at, end_at=end_at, now=now,
            )
            if conflict:
                result = "该时段已有预约占用。"
                recommendations = _conflict_alternatives(
                    user_id=user_id, lab_id=lab_id, equipment_id=equipment.pk,
                    form=form, now=now,
                )
            else:
                result = "该时段无预约占用。提交时将重新校验。"
    return {"lab": member.lab, "equipment": equipment, "form": form, "result": result,
            "open_for_booking": open_for_booking, "slot_conflict": conflict, **recommendations}


def _equipment_scope(*, user_id, lab_id, equipment_id):
    member = require_lab_member(user_id, lab_id)
    return {"lab": member.lab, "equipment": get_equipment_in_lab(lab_id, equipment_id)}


@protected_page(
    "reservation/create.html", methods=("GET", "HEAD", "POST"), post_scope=_equipment_scope,
    result_list="reservation:mine", result_params=("lab_id",), result_label="查询我的预约",
)
def create(request, *, lab_id, equipment_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        return {**_equipment_scope(user_id=user_id, lab_id=lab_id, equipment_id=equipment_id),
                "form": IntervalForm(request.GET or None)}
    form = IntervalForm(request.POST)
    if not form.is_valid():
        return render(request, "reservation/create.html", {**scope, "form": form}, status=400)
    try:
        result = workflow.submit_reservation(
            request_ctx=request_ctx, lab_id=lab_id, equipment_id=equipment_id, **form.cleaned_data,
        )
    except ResourceConflict as error:
        recommendations = _conflict_alternatives(
            user_id=request_ctx.actor_id, lab_id=lab_id, equipment_id=equipment_id, form=form, now=timezone.now(),
        )
        return render(request, "reservation/create.html", {
            **scope, "form": form, "slot_conflict": error.safe_message, **recommendations,
        }, status=409)
    except QualificationIntervalNotCovered as error:
        form.add_error(None, error.safe_message)
        return render(request, "reservation/create.html", {
            **scope, "form": form, "qualification_action": qualification_application_action(
                user_id=request_ctx.actor_id, lab_id=lab_id, category_id=error.category_id,
            ),
        }, status=409)
    except InvalidInput as error:
        form.add_error(None, error.safe_message)
        return render(request, "reservation/create.html", {**scope, "form": form}, status=400)
    return redirect("reservation:my_detail", lab_id=lab_id, reservation_id=result.pk)


@business_read_page("reservation/list.html")
def mine(request, *, user_id, lab_id):
    member, rows = _mine(user_id, lab_id)
    return _list(request, rows.order_by("-start_at", "-pk"), lab=member.lab)


@business_read_page("reservation/list.html")
def manage_list(request, *, user_id, lab_id):
    leader, rows = _managed(user_id, lab_id)
    return _list(request, rows.select_related("membership__user").order_by("-start_at", "-pk"),
                 lab=leader.lab, manage=True)


@business_read_page("reservation/list.html")
def my_history(request, *, user_id):
    rows = visible_reservations(Reservation.objects.filter(membership__user_id=user_id)).values(
        "lab_name_snapshot", "equipment_name_snapshot", "start_at", "end_at", "visible_status",
    )
    return _list(request, rows.order_by("-start_at", "-pk"), history=True)


@business_read_page("reservation/detail.html")
def my_detail(request, *, user_id, lab_id, reservation_id):
    member = require_lab_member(user_id, lab_id)
    now = timezone.now()
    item = current_reservation_detail(member, reservation_id, now=now)
    guidance = _start_guidance(item, user_id=user_id, now=now)
    if guidance.get("can_find_slot"):
        guidance["rebook_open"] = rebookable_equipment(
            user_id=user_id, lab_id=lab_id, membership_id=member.pk,
        ).filter(pk=item.equipment_id).exists()
    if item.status == Reservation.Status.CANCELLED and item.cancel_reason == "LEAVE_APPROVED":
        guidance["cancelling_leave_id"] = cancelling_leave_id(
            reservation_id=item.pk, membership_id=member.pk, user_id=user_id, lab_id=lab_id,
        )
    return {"lab": member.lab, "item": item, **guidance}


def _start_guidance(item, *, user_id, now):
    """Present the next action using the same time as the visible status projection."""
    status = item.visible_status
    if status == Reservation.Status.PENDING:
        return {"start_message": "预约待审核。请在预约开始前关注审批结果。"}
    if status == Reservation.Status.EXPIRED:
        guidance = {"start_message": "预约已过期，无法开始使用。", "can_find_slot": True}
        if item.status == Reservation.Status.APPROVED or item.reviewed_at is not None:
            guidance["start_deadline"] = item.start_at + START_GRACE_PERIOD
        return guidance
    if status in (Reservation.Status.CANCELLED, Reservation.Status.REJECTED):
        return {"can_find_slot": True}
    if status != Reservation.Status.APPROVED:
        return {}

    guidance = {"start_deadline": item.start_at + START_GRACE_PERIOD}
    equipment_faulted = item.equipment.status in (Equipment.Status.SUSPECTED_FAULT, Equipment.Status.FAULTED)
    if now < item.start_at:
        return {**guidance, "equipment_faulted": equipment_faulted,
                "start_message": "尚未到预约开始时间。请到时刷新本页。"}
    try:
        require_normal_usage_start(reservation=item, now=now)
    except UsageStartBlocked as error:
        guidance.update(start_message=error.safe_message, start_suggestion=error.suggestion,
                        equipment_faulted=equipment_faulted, can_find_slot=True)
        if isinstance(error, QualificationBlockedForStart):
            guidance["qualification_action"] = qualification_application_action(
                user_id=user_id, lab_id=item.equipment.lab_id, category_id=error.category_id,
            )
        return guidance
    except ServiceUnavailable:
        return {**guidance, "start_message": "暂时无法核实设备使用条件。",
                "start_suggestion": "请联系负责人，切勿直接操作设备。", "can_find_slot": True}
    except StateConflict as error:
        return {**guidance, "start_message": error.safe_message,
                "start_suggestion": "请刷新本页核实状态，必要时联系负责人。", "can_find_slot": True}
    return {**guidance, "can_start": True}


def _review_scope(*, user_id, lab_id, reservation_id):
    leader = require_lab_leader(user_id, lab_id)
    item = current_reservation_detail(leader, reservation_id, manage=True)
    other_owner = item.membership_id != leader.pk
    return {"lab": leader.lab, "item": item, "manage": True,
            "can_review": other_owner and item.visible_status == Reservation.Status.PENDING,
            "needs_cancellation_reason": other_owner}



@business_read_page("reservation/detail.html")
def manage_detail(request, *, user_id, lab_id, reservation_id):
    return {**_review_scope(user_id=user_id, lab_id=lab_id, reservation_id=reservation_id),
            "form": ReviewForm(), "cancellation_form": CancellationForm()}


_review_post = protected_page(
    methods=("POST",), post_scope=_review_scope, result_list="reservation:manage_detail",
    result_params=("lab_id", "reservation_id"), result_label="查询预约状态",
)


def _require_no_action_fields(request):
    if not StrictForm(request.POST).is_valid():
        raise InvalidInput()


@_review_post
def approve(request, *, request_ctx, lab_id, reservation_id, scope):
    _require_no_action_fields(request)
    workflow.approve_reservation(request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id)
    return redirect("reservation:manage_detail", lab_id=lab_id, reservation_id=reservation_id)


@_review_post
def reject(request, *, request_ctx, lab_id, reservation_id, scope):
    form = ReviewForm(request.POST)
    if not form.is_valid():
        return render(request, "reservation/detail.html", {**scope, "form": form, "cancellation_form": CancellationForm()}, status=400)
    workflow.reject_reservation(
        request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id, reason=form.cleaned_data["reason"],
    )
    return redirect("reservation:manage_detail", lab_id=lab_id, reservation_id=reservation_id)


@_review_post
def manage_cancel(request, *, request_ctx, lab_id, reservation_id, scope):
    reason = ""
    if scope["needs_cancellation_reason"]:
        form = CancellationForm(request.POST)
        if not form.is_valid():
            return render(request, "reservation/detail.html", {
                **scope, "form": ReviewForm(), "cancellation_form": form,
            }, status=400)
        reason = form.cleaned_data["reason"]
    else:
        _require_no_action_fields(request)
    workflow.cancel_reservation(
        request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id, reason=reason,
    )
    return redirect("reservation:manage_detail", lab_id=lab_id, reservation_id=reservation_id)


def _mine_scope(*, user_id, lab_id, reservation_id):
    member = require_lab_member(user_id, lab_id)
    return {"lab": member.lab, "item": current_reservation_detail(member, reservation_id)}


@protected_page(
    methods=("POST",), post_scope=_mine_scope, result_list="reservation:my_detail",
    result_params=("lab_id", "reservation_id"), result_label="查询预约状态",
)
def cancel(request, *, request_ctx, lab_id, reservation_id, scope):
    _require_no_action_fields(request)
    workflow.cancel_reservation(request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id)
    return redirect("reservation:my_detail", lab_id=lab_id, reservation_id=reservation_id)
