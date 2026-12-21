"""按接收人当前的对象权限生成通知摘要和链接，目标页独立授权。"""

from collections import defaultdict

from django.db.models import DateTimeField, Exists, F, Value
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.exceptions import AccessDenied, ResourceNotFound
from equipment.selectors import get_policy_request_in_lab
from fault.selectors import local_fault_reports
from leave import selectors as leaves
from org import selectors
from org.permissions import require_lab_leader, require_lab_member
from qualification.selectors import get_own_current_qualification_detail, get_qualification_request_in_lab
from reservation.selectors import _reservations_in_lab
from usage.selectors import current_usage_rows

from .events import EVENTS
from .selectors import _inbox


_RESERVATION_EVENTS = {
    "MANUAL_RESERVATION_SUBMITTED", "MANUAL_RESERVATION_APPROVED", "MANUAL_RESERVATION_REJECTED",
    "RESERVATION_CANCELLED", "RESERVATION_CANCELLED_BY_FAULT", "RESERVATION_EXPIRED", "RESERVATION_STARTING_SOON",
}
_USAGE_EVENTS = {"USAGE_ANOMALY_USER", "USAGE_ANOMALY_LEADER", "USAGE_ENDING_SOON"}
_FAULT_EVENTS = {"FAULT_SUSPECTED", "FAULT_DISMISSED"}
_C_LEADER_EVENTS = {"MANUAL_RESERVATION_SUBMITTED", "USAGE_ANOMALY_LEADER", "FAULT_SUSPECTED"}


_DEVICE_EVENTS = _RESERVATION_EVENTS | _USAGE_EVENTS | _FAULT_EVENTS
_LABELS = {
    "RESERVATION": "查看预约", "USAGE_RECORD": "查看使用记录", "FAULT_REPORT": "查看故障报告",
    "LAB_CREATION_REQUEST": "查看创建申请", "LAB_JOIN_REQUEST": "查看加入申请",
    "QUALIFICATION_REQUEST": "查看资格申请", "QUALIFICATION": "查看资格",
    "EQUIPMENT_POLICY_REQUEST": "查看策略申请", "LEAVE_REQUEST": "查看请假申请",
}


def _device_rows(member, kind, manage, target_ids):
    """Select only the fields disclosable in the real destination's object scope."""
    device = "equipment__"
    start = end = Value(None, output_field=DateTimeField())
    if kind == "RESERVATION":
        rows = _reservations_in_lab(member.lab_id)
        rows = rows.exclude(membership__user_id=member.user_id) if manage else rows.filter(membership=member)
        start, end = F("start_at"), F("end_at")
        route = "reservation:manage_detail" if manage else "reservation:my_detail"
    elif kind == "USAGE_RECORD":
        rows = current_usage_rows(member, manage=manage, include_confirmed_result=manage)
        if manage:
            rows = rows.exclude(reservation__membership__user_id=member.user_id)
        device = "reservation__equipment__"
        route = "usage:manage_detail" if manage else "usage:my_detail"
    else:
        rows = local_fault_reports(member.lab_id)
        if not manage:
            rows = rows.filter(reporter=member)
        route = "fault:detail"

    # Recheck the same membership and role in the query that reads the device.
    viewer = selectors._effective_lab_memberships(member.lab_id).filter(pk=member.pk, user_id=member.user_id)
    if manage:
        viewer = viewer.filter(role="LEADER")
    return rows.filter(Exists(viewer), pk__in=target_ids).order_by().values(
        "pk", lab_scope=Value(member.lab_id), target_kind=Value(kind), manager_view=Value(manage),
        route=Value(route), device_name=F(device + "name"), asset_code=F(device + "asset_code"),
        start=start, end=end,
    )


def _device_projections(account, bindings):
    if account.account_type != User.AccountType.BUSINESS or not bindings:
        return {}
    members = {member.lab_id: member for member in selectors._effective_memberships().filter(
        user_id=account.pk, lab_id__in={row["lab_id"] for row in bindings},
    )}
    groups = defaultdict(lambda: defaultdict(list))
    for row in bindings:
        member = members.get(row["lab_id"])
        event, kind = row["event_type"], row["target_type"]
        if not member or member.joined_at > row["created_at"] or event not in _DEVICE_EVENTS:
            continue
        manage = event in _C_LEADER_EVENTS
        if EVENTS[event].target_type != kind or not row["target_id"] or (manage and member.role != "LEADER"):
            continue
        groups[member.lab_id, kind, manage][row["target_id"]].append(row["id"])
    queries = [
        _device_rows(members[lab_id], kind, manage, list(ids))
        for (lab_id, kind, manage), ids in groups.items()
    ]
    if not queries:
        return {}
    result = {}
    for row in queries[0].union(*queries[1:], all=True):
        url = reverse(row["route"], args=[row["lab_scope"], row["pk"]])
        group = groups[row["lab_scope"], row["target_kind"], row["manager_view"]]
        for notification_id in group[row["pk"]]:
            result[notification_id] = {
                "url": url, "label": _LABELS[row["target_kind"]], "name": row["device_name"],
                "asset_code": row["asset_code"], "start": row["start"], "end": row["end"],
            }
    return result


_BINDING_FIELDS = ("id", "event_type", "target_type", "target_id", "lab_id", "created_at")


def inbox_device_targets(*, account, notification_ids):
    bindings = list(_inbox(account.pk).filter(
        pk__in=notification_ids, event_type__in=_DEVICE_EVENTS,
    ).values(*_BINDING_FIELDS))
    return _device_projections(account, bindings)


def notification_target(*, account, notification_id):
    binding = _inbox(account.pk).filter(pk=notification_id).values(*_BINDING_FIELDS).first()
    if not binding:
        return {}
    event, kind, target = binding["event_type"], binding["target_type"], binding["target_id"]
    if event not in EVENTS or EVENTS[event].target_type != kind or not target or not 0 < target < 2**63:
        return {}
    if event in _DEVICE_EVENTS:
        return _device_projections(account, [binding]).get(notification_id, {})
    url = _other_target(account, binding)
    return {"url": url, "label": _LABELS[kind]} if url else {}


def resolve_notification_target(*, account, notification_id):
    return notification_target(account=account, notification_id=notification_id).get("url")


def _other_target(account, binding):
    event, target, lab_id = binding["event_type"], binding["target_id"], binding["lab_id"]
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
        if event in ("LAB_JOIN_APPROVED", "LAB_JOIN_REJECTED", "LAB_JOIN_INVALIDATED"):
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
        if lab_id and event in ("QUALIFICATION_GRANTED", "QUALIFICATION_EXPIRING_WEEK", "QUALIFICATION_EXPIRING_DAY"):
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
