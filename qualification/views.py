"""M2.B12 qualification pages.

Views only parse forms, authorize page visibility and call the B11 workflows.
Transactions, locking, cross-approval, audit, notices and session renewal are
owned by ``workflows.qualification``; no write rule is duplicated here.
"""
from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone

from common.exceptions import InvalidInput, StateConflict
from common.page_responses import ObjectAccessDenied, business_read_page, protected_page
from equipment.forms import StrictForm
from org.permissions import require_lab_leader, require_lab_member
from org.selectors import get_lab_overview
from qualification import selectors
from qualification.forms import (
    QualificationGrantForm, QualificationRegrantForm, QualificationRejectForm,
    QualificationRequestForm,
)
from qualification.models import Qualification, QualificationRequest
from qualification.services import ExistingQualificationRecord, PendingQualificationRequest
from equipment.models import EquipmentCategory
from workflows import qualification as workflow
from workflows import qualification_regrant as regrant_workflow


def _member_scope(*, user_id, lab_id):
    lab = get_lab_overview(user_id=user_id, lab_id=lab_id)
    if not lab["is_member"]:
        # Do not reveal the lab or object to accounts outside the membership.
        raise ObjectAccessDenied()
    member = require_lab_member(user_id, lab_id)
    return {
        "lab": lab, "role": member.role, "leader": member.role == "LEADER",
        "membership_id": member.pk,
    }


def _leader_scope(*, user_id, lab_id, request_id=None, qualification_id=None):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    require_lab_leader(user_id, lab_id)
    if request_id is not None:
        scope["item"] = selectors.get_qualification_request_in_lab(
            lab_id=lab_id, request_id=request_id,
        )
    if qualification_id is not None:
        scope["qualification"] = selectors.get_lab_qualification(
            lab_id=lab_id, qualification_id=qualification_id,
        )
    return scope


def _page(request, rows):
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    page.object_list = list(page.object_list)
    return page


@business_read_page("qualification/mine.html")
def mine(request, *, user_id, lab_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    rows = selectors.list_current_qualifications(
        user_id=user_id, lab_id=lab_id, now=timezone.now(),
    )
    pending = selectors.own_pending_requests(lab_id=lab_id, membership_id=scope["membership_id"])
    return {**scope, "page_obj": _page(request, rows), "pending_requests": list(pending)}


@business_read_page("qualification/my_detail.html")
def my_detail(request, *, user_id, lab_id, qualification_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    item = selectors.get_own_current_qualification_detail(
        user_id=user_id, lab_id=lab_id, qualification_id=qualification_id, now=timezone.now(),
    )
    return {**scope, "item": item}


@protected_page("qualification/history.html")
def my_history(request, *, user_id):
    # BR-ORG-10: account-wide own limited history; no current-lab internal access.
    rows = selectors.list_own_qualification_history(user_id=user_id)
    return {"page_obj": _page(request, rows)}


def _application_page(scope, lab_id, categories, *, selected=None, data=None):
    member_id = scope["membership_id"]
    pending = list(selectors.own_pending_requests(lab_id=lab_id, membership_id=member_id))
    historical = set(Qualification.objects.filter(
        membership_id=member_id, category__lab_id=lab_id,
    ).values_list("category_id", flat=True))
    unavailable = historical | {row["category_id"] for row in pending}
    choices = [row for row in categories if row["id"] not in unavailable]
    selected_unavailable = any(str(pk) == selected for pk in unavailable)
    form = None
    if data is not None or (choices and not selected_unavailable):
        form = QualificationRequestForm(data, categories=choices, initial={"category_id": selected})
    return {
        **scope, "form": form, "pending_requests": pending, "show_history": bool(historical),
        "has_categories": bool(choices), "other_categories": selected_unavailable and bool(choices),
    }


@protected_page(
    "qualification/request_form.html", methods=("GET", "HEAD", "POST"), post_scope=_member_scope,
    result_list="qualification:mine", result_params=("lab_id",), result_label="返回我的资格",
)
def request_create(request, *, lab_id, user_id=None, request_ctx=None, scope=None):
    categories = selectors.list_grant_categories(lab_id=lab_id)
    if request.method != "POST":
        scope = _member_scope(user_id=user_id, lab_id=lab_id)
        return _application_page(scope, lab_id, categories, selected=request.GET.get("category"))
    form = QualificationRequestForm(request.POST, categories=categories)
    if not form.is_valid():
        context = _application_page(scope, lab_id, categories, data=request.POST)
        return render(request, "qualification/request_form.html", context, status=400)
    try:
        row = workflow.submit_qualification_request(
            request_ctx=request_ctx, lab_id=lab_id, **form.cleaned_data,
        )
    except PendingQualificationRequest as error:
        messages.info(request, "这个类别已有待审申请，请在这里查看进度。")
        return redirect("qualification:request_detail", lab_id=lab_id, request_id=error.request_id)
    except ExistingQualificationRecord:
        messages.info(request, "这个类别已有资格记录。如需重新授予或延长，请联系本实验室负责人。")
        return redirect("qualification:mine", lab_id=lab_id)
    return redirect("qualification:request_detail", lab_id=lab_id, request_id=row.pk)


@business_read_page("qualification/request_list.html")
def request_list(request, *, user_id, lab_id):
    scope = _leader_scope(user_id=user_id, lab_id=lab_id)
    rows = selectors.list_qualification_requests_in_lab(lab_id=lab_id)
    return {**scope, "page_obj": _page(request, rows)}


def _detail_context(scope, item, actor_id):
    is_leader = scope["leader"]
    # The beneficiary membership, not the account id, identifies the applicant
    # relationship; an exit/rejoin creates a new membership and does not inherit
    # access to requests filed under the ended one.
    is_applicant = item["beneficiary_membership__user_id"] == actor_id
    return {
        **scope, "item": item, "is_leader": is_leader, "is_applicant": is_applicant,
        "actor_id": actor_id, "form": QualificationRejectForm(),
    }


@business_read_page("qualification/request_detail.html")
def request_detail(request, *, user_id, lab_id, request_id):
    scope = _member_scope(user_id=user_id, lab_id=lab_id)
    item = selectors.get_qualification_request_in_lab(lab_id=lab_id, request_id=request_id)
    if not scope["leader"] and item["beneficiary_membership_id"] != scope["membership_id"]:
        # A current non-leader may only open a request bound to their current
        # membership. This also denies old requests after exit and rejoin.
        # Current leaders retain lab-wide read access to pending and processed
        # requests for their approval duty; demotion/exit removes it via scope.
        raise ObjectAccessDenied()
    return _detail_context(scope, item, user_id)


_review_post = protected_page(
    methods=("POST",), post_scope=_leader_scope,
    result_list="qualification:request_detail", result_params=("lab_id", "request_id"),
    result_label="查询申请状态",
)


@_review_post
def request_approve(request, *, request_ctx, lab_id, request_id, scope):
    if not StrictForm(request.POST).is_valid():
        raise InvalidInput()
    workflow.approve_qualification_request(
        request_ctx=request_ctx, lab_id=lab_id, request_id=request_id,
    )
    return redirect("qualification:request_detail", lab_id=lab_id, request_id=request_id)


@_review_post
def request_reject(request, *, request_ctx, lab_id, request_id, scope):
    form = QualificationRejectForm(request.POST)
    if not form.is_valid():
        if scope["item"]["status"] != QualificationRequest.Status.PENDING:
            raise StateConflict("申请状态已变更，请查询当前结果。")
        context = _detail_context(scope, scope["item"], request_ctx.actor_id)
        return render(request, "qualification/request_detail.html",
                      {**context, "form": form}, status=400)
    workflow.reject_qualification_request(
        request_ctx=request_ctx, lab_id=lab_id, request_id=request_id,
        review_reason=form.cleaned_data["review_reason"],
    )
    return redirect("qualification:request_detail", lab_id=lab_id, request_id=request_id)


@protected_page(
    "qualification/grant_form.html", methods=("GET", "HEAD", "POST"), post_scope=_leader_scope,
    result_list="qualification:request_list", result_params=("lab_id",),
    result_label="返回资格审批列表",
)
def grant(request, *, lab_id, user_id=None, request_ctx=None, scope=None):
    members = selectors.list_grant_members(lab_id=lab_id)
    categories = selectors.list_grant_categories(lab_id=lab_id)
    if request.method != "POST":
        scope = _leader_scope(user_id=user_id, lab_id=lab_id)
        form = QualificationGrantForm(members=members, categories=categories)
        return {**scope, "form": form}
    form = QualificationGrantForm(request.POST, members=members, categories=categories)
    if not form.is_valid():
        return render(request, "qualification/grant_form.html",
                      {**scope, "form": form}, status=400)
    qualification = workflow.grant_qualification(
        request_ctx=request_ctx, lab_id=lab_id, **form.cleaned_data,
    )
    messages.success(request, f"资格 #{qualification.pk} 已授予。")
    return redirect("qualification:request_list", lab_id=lab_id)


@business_read_page("qualification/leader_list.html")
def leader_list(request, *, user_id, lab_id):
    scope = _leader_scope(user_id=user_id, lab_id=lab_id)
    now = timezone.now()
    return {
        **scope,
        "current": selectors.list_lab_current_qualifications(lab_id=lab_id, now=now),
        "history": selectors.list_lab_qualification_history(lab_id=lab_id),
    }


@business_read_page("qualification/leader_detail.html")
def leader_detail(request, *, user_id, lab_id, qualification_id):
    scope = _leader_scope(user_id=user_id, lab_id=lab_id, qualification_id=qualification_id)
    return {**scope, "qualification": scope["qualification"]}


_revoke_post = protected_page(
    methods=("POST",), post_scope=_leader_scope,
    result_list="qualification:leader_detail",
    result_params=("lab_id", "qualification_id"), result_label="查看资格详情",
)


@_revoke_post
def revoke(request, *, request_ctx, lab_id, qualification_id, scope):
    if not StrictForm(request.POST).is_valid():
        raise InvalidInput()
    regrant_workflow.revoke_qualification(
        request_ctx=request_ctx, lab_id=lab_id, qualification_id=qualification_id,
    )
    messages.success(request, f"资格 #{qualification_id} 已撤销。")
    return redirect("qualification:leader_detail", lab_id=lab_id, qualification_id=qualification_id)


@protected_page(
    "qualification/regrant_form.html", methods=("GET", "HEAD", "POST"),
    post_scope=_leader_scope,
    result_list="qualification:leader_detail",
    result_params=("lab_id", "qualification_id"), result_label="查看资格详情",
)
def regrant(request, *, lab_id, user_id=None, request_ctx=None, scope=None, qualification_id):
    target = selectors.get_lab_qualification(lab_id=lab_id, qualification_id=qualification_id)
    if request.method != "POST":
        scope = _leader_scope(user_id=user_id, lab_id=lab_id, qualification_id=qualification_id)
        now = timezone.now()
        current_id = Qualification.objects.filter(
            membership_id=target.membership_id, category_id=target.category_id, status="ACTIVE", active_marker=1,
            valid_from__lte=now,
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).values_list("pk", flat=True).first()
        version = EquipmentCategory.objects.values_list("training_version", flat=True).get(pk=target.category_id, lab_id=lab_id)
        token = signing.dumps([target.membership_id, target.category_id, current_id, version], salt="qualification.regrant")
        return {**scope, "qualification": target, "form": QualificationRegrantForm(initial={"expected_state": token})}
    form = QualificationRegrantForm(request.POST)
    if not form.is_valid():
        return render(request, "qualification/regrant_form.html",
                      {**scope, "qualification": target, "form": form}, status=400)
    try:
        expected_member, expected_category, expected_current, expected_version = signing.loads(
            form.cleaned_data["expected_state"], salt="qualification.regrant",
        )
    except (signing.BadSignature, TypeError, ValueError):
        raise InvalidInput() from None
    if (expected_member, expected_category) != (target.membership_id, target.category_id):
        raise InvalidInput()
    result = regrant_workflow.regrant_qualification(
        request_ctx=request_ctx, lab_id=lab_id,
        beneficiary_membership_id=target.membership_id, category_id=target.category_id,
        trainer=form.cleaned_data["trainer"], training_date=form.cleaned_data["training_date"],
        training_evidence=form.cleaned_data["training_evidence"],
        expires_at=form.cleaned_data.get("expires_at"),
        expected_current_id=expected_current, expected_training_version=expected_version,
    )
    messages.success(request, f"资格 #{result.qualification.pk} 已重新授予，历史记录已保留。")
    return redirect("qualification:leader_detail", lab_id=lab_id,
                    qualification_id=result.qualification.pk)
