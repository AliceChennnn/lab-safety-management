from django.core.paginator import Paginator
from django.db.models import Case, CharField, F, Value, When
from django.shortcuts import redirect, render
from django.utils import timezone

from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from common.page_responses import business_read_page, protected_page
from equipment.forms import StrictForm
from equipment.selectors import get_equipment_in_lab, require_booking_open
from org.permissions import require_lab_leader, require_lab_member
from workflows import reservation as workflow

from .models import Reservation
from .page_forms import CancellationForm, IntervalForm, ReviewForm
from .selectors import _reservations_in_lab, has_reservation_conflict
from .validation import START_GRACE_PERIOD, validate_reservation_interval


def _visible(rows):
    now = timezone.now()
    return rows.annotate(visible_status=Case(
        When(status=Reservation.Status.PENDING, start_at__lte=now, then=Value(Reservation.Status.EXPIRED)),
        When(status=Reservation.Status.APPROVED, start_at__lte=now - START_GRACE_PERIOD,
             then=Value(Reservation.Status.EXPIRED)),
        default=F("status"), output_field=CharField(),
    ))


def _mine(user_id, lab_id):
    member = require_lab_member(user_id, lab_id)
    return member, _visible(_reservations_in_lab(lab_id).filter(membership_id=member.pk))


def _managed(user_id, lab_id):
    leader = require_lab_leader(user_id, lab_id)
    return leader, _visible(_reservations_in_lab(lab_id))


def _item(rows, reservation_id):
    if not 0 < reservation_id < 2**63:
        raise ResourceNotFound()
    item = rows.select_related("equipment", "membership__user", "usagerecord").filter(pk=reservation_id).first()
    if item is None:
        raise ResourceNotFound()
    return item


def _list(request, rows, *, lab=None, manage=False, history=False):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"lab": lab, "page_obj": page, "manage": manage, "history": history}


@business_read_page("reservation/availability.html")
def availability(request, *, user_id, lab_id, equipment_id):
    member = require_lab_member(user_id, lab_id)
    equipment = get_equipment_in_lab(lab_id, equipment_id)
    form = IntervalForm(request.GET or None)
    result = None
    if form.is_bound and form.is_valid():
        start_at, end_at = form.cleaned_data["start_at"], form.cleaned_data["end_at"]
        now = timezone.now()
        try:
            validate_reservation_interval(start_at=start_at, end_at=end_at, now=now)
            require_booking_open(equipment.pk)
        except (InvalidInput, StateConflict) as error:
            form.add_error(None, error.safe_message)
        else:
            result = "该时段已有预约占用。" if has_reservation_conflict(
                equipment_id=equipment.pk, start_at=start_at, end_at=end_at, now=now,
            ) else "该时段无预约占用。提交时将重新校验。"
    return {"lab": member.lab, "equipment": equipment, "form": form, "result": result}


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
                "form": IntervalForm()}
    form = IntervalForm(request.POST)
    if not form.is_valid():
        return render(request, "reservation/create.html", {**scope, "form": form}, status=400)
    result = workflow.submit_reservation(
        request_ctx=request_ctx, lab_id=lab_id, equipment_id=equipment_id, **form.cleaned_data,
    )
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
    rows = _visible(Reservation.objects.filter(membership__user_id=user_id)).values(
        "lab_name_snapshot", "equipment_name_snapshot", "start_at", "end_at", "visible_status",
    )
    return _list(request, rows.order_by("-start_at", "-pk"), history=True)


@business_read_page("reservation/detail.html")
def my_detail(request, *, user_id, lab_id, reservation_id):
    member, rows = _mine(user_id, lab_id)
    return {"lab": member.lab, "item": _item(rows, reservation_id)}


def _review_scope(*, user_id, lab_id, reservation_id):
    leader, rows = _managed(user_id, lab_id)
    item = _item(rows, reservation_id)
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
    member, rows = _mine(user_id, lab_id)
    return {"lab": member.lab, "item": _item(rows, reservation_id)}


@protected_page(
    methods=("POST",), post_scope=_mine_scope, result_list="reservation:my_detail",
    result_params=("lab_id", "reservation_id"), result_label="查询预约状态",
)
def cancel(request, *, request_ctx, lab_id, reservation_id, scope):
    _require_no_action_fields(request)
    workflow.cancel_reservation(request_ctx=request_ctx, lab_id=lab_id, reservation_id=reservation_id)
    return redirect("reservation:my_detail", lab_id=lab_id, reservation_id=reservation_id)
