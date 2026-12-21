from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render

from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from common.page_responses import ObjectAccessDenied, business_read_page, protected_page
from org import selectors
from org.forms import LabCreationRequestForm, LabDescriptionForm, ReviewRejectionForm
from org.models import LabRequestStatus
from org.permissions import require_lab_leader, require_lab_member
from workflows import org as workflow


def _page(request, rows):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return {"page_obj": page}


@business_read_page("org/my_labs.html")
def my_labs(request, *, user_id):
    return _page(request, selectors.list_my_labs(user_id=user_id))


@business_read_page("org/lab_discovery.html")
def lab_discovery(request, *, user_id):
    return _page(request, selectors.list_discoverable_labs(user_id=user_id))


@business_read_page("org/lab_overview.html")
def lab_overview(request, *, user_id, lab_id):
    lab = selectors.get_lab_overview(user_id=user_id, lab_id=lab_id)
    pending = None if lab["is_member"] else selectors.pending_join_id(user_id=user_id, lab_id=lab_id)
    return {"lab": lab, "pending_join_id": pending}


def _member_lab(user_id, lab_id):
    lab = selectors.get_lab_overview(user_id=user_id, lab_id=lab_id)
    if not lab["is_member"]:
        raise ObjectAccessDenied()
    return lab


@business_read_page("org/lab_home.html")
def lab_home(request, *, user_id, lab_id):
    lab = _member_lab(user_id, lab_id)
    membership = require_lab_member(user_id, lab_id)
    data = {"lab": lab, "role": membership.role}
    if membership.role == "LEADER":
        data.update(review_lab=lab, pending_count=selectors.pending_join_count(lab_id=lab_id))
    return data


@business_read_page("org/request_list.html")
def my_creation_requests(request, *, user_id):
    return _page(request, selectors.list_my_creation_requests(user_id=user_id))


@business_read_page("org/request_detail.html")
def my_creation_request_detail(request, *, user_id, request_id):
    return {"item": selectors.get_my_creation_request(user_id=user_id, request_id=request_id)}


@protected_page("org/creation_form.html", methods=("GET", "HEAD", "POST"),
                result_list="org:my_creation_requests")
def creation_request_create(request, *, user_id=None, request_ctx=None):
    if request.method != "POST":
        return {"form": LabCreationRequestForm()}
    form = LabCreationRequestForm(request.POST)
    if not form.is_valid():
        return render(request, "org/creation_form.html", {"form": form}, status=400)
    result = workflow.submit_lab_creation_request(request_ctx=request_ctx, **form.cleaned_data)
    return redirect("org:my_creation_request_detail", request_id=result.pk)


@protected_page("org/request_list.html", platform=True)
def creation_review_list(request, *, user_id):
    return {**_page(request, selectors.list_creation_reviews()), "pending_count": selectors.pending_creation_count()}


@protected_page("org/request_detail.html", platform=True)
def creation_review_detail(request, *, user_id, request_id):
    return {"item": selectors.get_creation_review(request_id=request_id), "form": ReviewRejectionForm(),
            "pending_count": selectors.pending_creation_count()}


@protected_page(platform=True, methods=("POST",), result_list="org:creation_review_list")
def creation_review_approve(request, *, request_ctx, request_id):
    if not 0 < request_id < 2**63:
        raise ResourceNotFound()
    workflow.approve_lab_creation_request(request_ctx=request_ctx, request_id=request_id)
    return redirect("org:creation_review_detail", request_id=request_id)


def _require_pending_for_form_errors(item):
    if item["status"] != LabRequestStatus.PENDING:
        raise StateConflict("申请状态已变更，本次驳回操作未执行。请查询当前申请状态。")


@protected_page(platform=True, methods=("POST",), result_list="org:creation_review_list")
def creation_review_reject(request, *, request_ctx, request_id):
    if not 0 < request_id < 2**63:
        raise ResourceNotFound()
    form = ReviewRejectionForm(request.POST)
    if not form.is_valid():
        item = selectors.get_creation_review(request_id=request_id)
        _require_pending_for_form_errors(item)
        return render(request, "org/request_detail.html",
                      {"item": item, "platform": True, "form": form,
                       "pending_count": selectors.pending_creation_count()}, status=400)
    workflow.reject_lab_creation_request(request_ctx=request_ctx, request_id=request_id, **form.cleaned_data)
    return redirect("org:creation_review_detail", request_id=request_id)


@business_read_page("org/request_list.html")
def my_join_requests(request, *, user_id):
    return {"joining": True, **_page(request, selectors.list_my_join_requests(user_id=user_id))}


@business_read_page("org/request_detail.html")
def my_join_request_detail(request, *, user_id, request_id):
    return {"joining": True, "item": selectors.get_my_join_request(user_id=user_id, request_id=request_id)}


@protected_page(methods=("POST",), result_list="org:my_join_requests")
def join_request_create(request, *, request_ctx, lab_id):
    if not 0 < lab_id < 2**63:
        raise ResourceNotFound()
    result = workflow.submit_lab_join_request(request_ctx=request_ctx, lab_id=lab_id)
    return redirect("org:my_join_request_detail", request_id=result.pk)


def _leader_lab(user_id, lab_id):
    lab = _member_lab(user_id, lab_id)
    require_lab_leader(user_id, lab_id)
    return lab


@protected_page("org/lab_description_form.html", methods=("GET", "HEAD", "POST"),
                post_scope=_leader_lab, not_found_denial=True,
                result_list="org:lab_home", result_params=("lab_id",), result_label="查看实验室首页")
def edit_lab_description(request, *, lab_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        lab = _leader_lab(user_id, lab_id)
        return {"lab": lab, "form": LabDescriptionForm(initial={"description": lab["description"]})}
    if (request.FILES or set(request.POST) - {"csrfmiddlewaretoken", "description"}
            or len(request.POST.getlist("description")) != 1):
        raise InvalidInput()
    form = LabDescriptionForm(request.POST)
    if not form.is_valid():
        return render(request, "org/lab_description_form.html", {"lab": scope, "form": form}, status=400)
    workflow.edit_lab_description(request_ctx=request_ctx, lab_id=lab_id, **form.cleaned_data)
    messages.success(request, "实验室简介已保存。")
    return redirect("org:lab_home", lab_id=lab_id)


def _join_review_scope(*, user_id, lab_id, request_id):
    lab = _leader_lab(user_id, lab_id)
    item = selectors.get_join_review(lab_id=lab_id, request_id=request_id)
    return {"joining": True, "review_lab": lab, "item": item}


@business_read_page("org/request_list.html")
def join_review_list(request, *, user_id, lab_id):
    lab = _leader_lab(user_id, lab_id)
    return {"joining": True, "review_lab": lab, "pending_count": selectors.pending_join_count(lab_id=lab_id),
            **_page(request, selectors.list_join_reviews(lab_id=lab_id))}


@business_read_page("org/request_detail.html")
def join_review_detail(request, *, user_id, lab_id, request_id):
    scope = _join_review_scope(user_id=user_id, lab_id=lab_id, request_id=request_id)
    return {**scope, "form": ReviewRejectionForm(), "pending_count": selectors.pending_join_count(lab_id=lab_id)}


_join_review_post = protected_page(
    methods=("POST",), result_list="org:join_review_list", result_params=("lab_id",),
    post_scope=_join_review_scope,
)


@_join_review_post
def join_review_approve(request, *, request_ctx, lab_id, request_id, scope):
    workflow.approve_lab_join_request(request_ctx=request_ctx, lab_id=lab_id, request_id=request_id)
    return redirect("org:join_review_detail", lab_id=lab_id, request_id=request_id)


@_join_review_post
def join_review_reject(request, *, request_ctx, lab_id, request_id, scope):
    form = ReviewRejectionForm(request.POST)
    if not form.is_valid():
        _require_pending_for_form_errors(scope["item"])
        return render(request, "org/request_detail.html", {
            **scope, "form": form, "pending_count": selectors.pending_join_count(lab_id=lab_id),
        }, status=400)
    workflow.reject_lab_join_request(
        request_ctx=request_ctx, lab_id=lab_id, request_id=request_id, **form.cleaned_data,
    )
    return redirect("org:join_review_detail", lab_id=lab_id, request_id=request_id)
