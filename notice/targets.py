"""仅在本人通知详情内生成导航，目标页面仍独立授权。"""

from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.exceptions import AccessDenied, ResourceNotFound
from equipment.selectors import get_policy_request_in_lab
from leave import selectors as leaves
from org import selectors
from org.permissions import require_lab_leader, require_lab_member
from qualification.selectors import get_own_current_qualification_detail, get_qualification_request_in_lab

from .events import EVENTS
from .selectors import _inbox


def resolve_notification_target(*, account, notification_id):
    binding = _inbox(account.pk).filter(pk=notification_id).values(
        "event_type", "target_type", "target_id", "lab_id",
    ).first()
    if not binding:
        return None
    event = binding["event_type"]
    target = binding["target_id"]
    lab_id = binding["lab_id"]
    if (event not in EVENTS or EVENTS[event].target_type != binding["target_type"]
            or not target or not 0 < target < 2**63):
        return None

    try:
        if account.account_type == User.AccountType.ADMIN:
            if event != "LAB_CREATION_SUBMITTED":
                return None
            selectors.get_creation_review(request_id=target)
            return reverse("org:creation_review_detail", args=[target])
        if account.account_type != User.AccountType.BUSINESS:
            return None
        if event in ("LAB_CREATION_APPROVED", "LAB_CREATION_REJECTED"):
            selectors.get_my_creation_request(user_id=account.pk, request_id=target)
            return reverse("org:my_creation_request_detail", args=[target])
        if event in ("LAB_JOIN_APPROVED", "LAB_JOIN_REJECTED"):
            selectors.get_my_join_request(user_id=account.pk, request_id=target)
            return reverse("org:my_join_request_detail", args=[target])
        if lab_id and event in (
            "QUALIFICATION_SUBMITTED", "QUALIFICATION_APPROVED", "QUALIFICATION_REJECTED",
        ):
            if event == "QUALIFICATION_SUBMITTED":
                require_lab_leader(account.pk, lab_id)
                get_qualification_request_in_lab(lab_id=lab_id, request_id=target)
            else:
                # 负责人可查全室申请，但结果通知只认申请时的本人关系。
                member = require_lab_member(account.pk, lab_id)
                item = get_qualification_request_in_lab(lab_id=lab_id, request_id=target)
                if (item["beneficiary_membership_id"] != member.pk
                        or item["requested_by_id"] != account.pk
                        or item["beneficiary_membership__user_id"] != account.pk):
                    return None
            return reverse("qualification:request_detail", kwargs={"lab_id": lab_id, "request_id": target})
        if lab_id and event == "QUALIFICATION_GRANTED":
            get_own_current_qualification_detail(
                user_id=account.pk, lab_id=lab_id, qualification_id=target, now=timezone.now(),
            )
            return reverse("qualification:my_detail", kwargs={"lab_id": lab_id, "qualification_id": target})
        if lab_id and event in (
            "EQUIPMENT_POLICY_SUBMITTED", "EQUIPMENT_POLICY_APPROVED",
            "EQUIPMENT_POLICY_REJECTED", "EQUIPMENT_POLICY_INVALIDATED",
        ):
            require_lab_leader(account.pk, lab_id)
            item = get_policy_request_in_lab(lab_id=lab_id, request_id=target)
            is_applicant = item["requested_by_id"] == account.pk
            if event == "EQUIPMENT_POLICY_SUBMITTED":
                if is_applicant:
                    return None
            elif not is_applicant:
                return None
            return reverse("equipment:request_detail", kwargs={"lab_id": lab_id, "request_id": target})
        if lab_id and binding["target_type"] == "LEAVE_REQUEST":
            if event in ("LEAVE_SUBMITTED", "LEAVE_ENDED_EARLY"):
                item = leaves.current_detail(
                    user_id=account.pk, lab_id=lab_id, leave_id=target, review=True,
                )
                if item["membership__user_id"] == account.pk:
                    return None
                return reverse("leave:review_detail", args=[lab_id, target])
            leaves.history_detail(user_id=account.pk, lab_id=lab_id, leave_id=target)
            return reverse("leave:history_detail", args=[target])
        if event == "LAB_JOIN_SUBMITTED" and lab_id:
            require_lab_leader(account.pk, lab_id)
            selectors.get_join_review(lab_id=lab_id, request_id=target)
            return reverse("org:join_review_detail", args=[lab_id, target])
    except (ResourceNotFound, AccessDenied):
        return None
    return None
