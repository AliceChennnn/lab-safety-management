from django.core.paginator import Paginator
from django.shortcuts import redirect, render

from common.exceptions import InvalidInput, StateConflict
from common.page_responses import ObjectAccessDenied, business_read_page, protected_page
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import get_lab_overview
from workflows import equipment as workflow

from . import selectors
from .forms import CategoryCreateForm, CategoryEditForm, EquipmentCreateForm, EquipmentEditForm, RejectionForm, StrictForm
from .models import EquipmentPolicyRequest


def _member(user_id, lab_id):
    lab = get_lab_overview(user_id=user_id, lab_id=lab_id)
    if not lab["is_member"]:
        raise ObjectAccessDenied()
    member = require_lab_member(user_id, lab_id)
    return {"lab": lab, "role": member.role, "leader": member.role == "LEADER"}


def _leader_scope(*, user_id, lab_id, category_id=None, equipment_id=None, request_id=None):
    scope = _member(user_id, lab_id)
    require_lab_leader(user_id, lab_id)
    if category_id is not None:
        scope["category"] = selectors.get_category_in_lab(lab_id=lab_id, category_id=category_id)
    if equipment_id is not None:
        scope["item"] = selectors.get_equipment_details(lab_id=lab_id, equipment_id=equipment_id)
    if request_id is not None:
        scope["item"] = selectors.get_policy_request_in_lab(lab_id=lab_id, request_id=request_id)
    return scope


def _page(request, rows):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return page


@business_read_page("equipment/categories.html")
def category_list(request, *, user_id, lab_id):
    scope = _member(user_id, lab_id)
    return {**scope, "page_obj": _page(request, selectors.list_categories_in_lab(lab_id=lab_id))}


@business_read_page("equipment/category_detail.html")
def category_detail(request, *, user_id, lab_id, category_id):
    scope = _member(user_id, lab_id)
    category = selectors.get_category_in_lab(lab_id=lab_id, category_id=category_id)
    return {**scope, "category": category,
            "page_obj": _page(request, selectors.list_equipment_in_lab(lab_id=lab_id, category_id=category_id))}


@business_read_page("equipment/equipment_list.html")
def equipment_list(request, *, user_id, lab_id):
    scope = _member(user_id, lab_id)
    return {**scope, "page_obj": _page(request, selectors.list_equipment_in_lab(lab_id=lab_id))}


@business_read_page("equipment/equipment_detail.html")
def equipment_detail(request, *, user_id, lab_id, equipment_id):
    return {**_member(user_id, lab_id),
            "item": selectors.get_equipment_details(lab_id=lab_id, equipment_id=equipment_id)}


def _form_result(request, scope, form, title):
    return render(request, "equipment/form.html", {**scope, "form": form, "title": title}, status=400)


def _outcome(result, lab_id, direct_name, direct_parameter):
    if isinstance(result, EquipmentPolicyRequest):
        return redirect("equipment:request_detail", lab_id=lab_id, request_id=result.pk)
    return redirect(direct_name, lab_id=lab_id, **{direct_parameter: result.pk})


@protected_page("equipment/form.html", methods=("GET", "HEAD", "POST"), post_scope=_leader_scope,
                result_list="equipment:category_list", result_params=("lab_id",), result_label="查询类别")
def category_create(request, *, lab_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        return {**_leader_scope(user_id=user_id, lab_id=lab_id), "form": CategoryCreateForm(), "title": "新增设备类别"}
    form = CategoryCreateForm(request.POST)
    if not form.is_valid():
        return _form_result(request, scope, form, "新增设备类别")
    result = workflow.create_category(request_ctx=request_ctx, lab_id=lab_id, **form.cleaned_data)
    return _outcome(result, lab_id, "equipment:category_detail", "category_id")


@protected_page("equipment/form.html", methods=("GET", "HEAD", "POST"), post_scope=_leader_scope,
                result_list="equipment:category_detail", result_params=("lab_id", "category_id"), result_label="查询类别")
def category_edit(request, *, lab_id, category_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        scope = _leader_scope(user_id=user_id, lab_id=lab_id, category_id=category_id)
        return {**scope, "form": CategoryEditForm(initial=scope["category"]), "title": "编辑类别信息"}
    form = CategoryEditForm(request.POST)
    if not form.is_valid():
        return _form_result(request, scope, form, "编辑类别信息")
    workflow.edit_category_details(request_ctx=request_ctx, lab_id=lab_id, category_id=category_id, **form.cleaned_data)
    return redirect("equipment:category_detail", lab_id=lab_id, category_id=category_id)


@protected_page("equipment/form.html", methods=("GET", "HEAD", "POST"), post_scope=_leader_scope,
                result_list="equipment:category_detail", result_params=("lab_id", "category_id"), result_label="查询类别")
def equipment_create(request, *, lab_id, category_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        scope = _leader_scope(user_id=user_id, lab_id=lab_id, category_id=category_id)
        return {**scope, "form": EquipmentCreateForm(), "title": "新增设备"}
    form = EquipmentCreateForm(request.POST)
    if not form.is_valid():
        return _form_result(request, scope, form, "新增设备")
    result = workflow.add_equipment(request_ctx=request_ctx, lab_id=lab_id, category_id=category_id, **form.cleaned_data)
    return _outcome(result, lab_id, "equipment:equipment_detail", "equipment_id")


@protected_page("equipment/form.html", methods=("GET", "HEAD", "POST"), post_scope=_leader_scope,
                result_list="equipment:equipment_detail", result_params=("lab_id", "equipment_id"), result_label="查询设备")
def equipment_edit(request, *, lab_id, equipment_id, user_id=None, request_ctx=None, scope=None):
    if request.method != "POST":
        scope = _leader_scope(user_id=user_id, lab_id=lab_id, equipment_id=equipment_id)
        return {**scope, "form": EquipmentEditForm(initial=scope["item"]), "title": "编辑设备信息"}
    form = EquipmentEditForm(request.POST)
    if not form.is_valid():
        return _form_result(request, scope, form, "编辑设备信息")
    workflow.edit_equipment_details(request_ctx=request_ctx, lab_id=lab_id, equipment_id=equipment_id, **form.cleaned_data)
    return redirect("equipment:equipment_detail", lab_id=lab_id, equipment_id=equipment_id)


@business_read_page("equipment/requests.html")
def request_list(request, *, user_id, lab_id):
    scope = _leader_scope(user_id=user_id, lab_id=lab_id)
    return {**scope, "page_obj": _page(request, selectors.list_policy_requests_in_lab(lab_id=lab_id))}


@business_read_page("equipment/request_detail.html")
def request_detail(request, *, user_id, lab_id, request_id):
    return {**_leader_scope(user_id=user_id, lab_id=lab_id, request_id=request_id),
            "form": RejectionForm(), "actor_id": user_id}


_review_post = protected_page(methods=("POST",), post_scope=_leader_scope,
                              result_list="equipment:request_detail", result_params=("lab_id", "request_id"),
                              result_label="查询申请状态")


@_review_post
def request_approve(request, *, request_ctx, lab_id, request_id, scope):
    if not StrictForm(request.POST).is_valid():
        raise InvalidInput()
    workflow.approve_creation_request(request_ctx=request_ctx, lab_id=lab_id, request_id=request_id)
    return redirect("equipment:request_detail", lab_id=lab_id, request_id=request_id)


@_review_post
def request_reject(request, *, request_ctx, lab_id, request_id, scope):
    form = RejectionForm(request.POST)
    if not form.is_valid():
        if scope["item"]["status"] != EquipmentPolicyRequest.Status.PENDING:
            raise StateConflict("申请状态已变更，请查询当前结果。")
        return render(request, "equipment/request_detail.html", {**scope, "form": form, "actor_id": request_ctx.actor_id}, status=400)
    workflow.reject_creation_request(request_ctx=request_ctx, lab_id=lab_id, request_id=request_id, **form.cleaned_data)
    return redirect("equipment:request_detail", lab_id=lab_id, request_id=request_id)
