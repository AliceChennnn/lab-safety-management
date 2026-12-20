"""Home page projections. Evaluate all queries inside the authenticated read session."""
from datetime import timedelta

from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from accounts.models import User
from accounts.permissions import require_platform_admin
from audit import selectors as audit
from audit.access import record_query_access
from equipment.models import Equipment, EquipmentPolicyRequest
from equipment.selectors import booking_open_equipment_in_lab, list_equipment_in_lab, list_policy_requests_in_lab
from fault.models import FaultReport
from fault.selectors import local_fault_reports
from leave.models import LeaveRequest
from leave.selectors import pending_leaves, pending_reviews
from notice.announcement_queries import recent_announcements
from notice.reminder_sources import REMINDER_RULES
from notice.selectors import list_my_notifications
from org import selectors as org
from org.models import Lab, LabMembership, LabRequestStatus
from org.permissions import require_lab_leader
from qualification.models import QualificationRequest
from qualification.selectors import current_qualification_rows, list_qualification_requests_in_lab
from reservation.models import Reservation
from reservation.selectors import visible_reservations
from usage.selectors import confirmed_actual_occupation_count_in_lab, lab_usage_monitor_rows, my_current_usage_rows


def _reservations(memberships, now):
    rows = Reservation.objects.filter(
        membership_id__in=memberships, equipment__lab_id=F("membership__lab_id"),
        equipment__category__lab_id=F("membership__lab_id"), usagerecord__isnull=True,
        status__in=(Reservation.Status.PENDING, Reservation.Status.APPROVED),
    )
    return visible_reservations(rows, now=now)


def _qualification_requests(rows, now):
    return rows.filter(
        Q(requested_expires_at__isnull=True) | Q(requested_expires_at__gt=now),
        status=QualificationRequest.Status.PENDING, category__requires_qualification=True,
        expected_training_version=F("category__training_version"),
    )


def _submitted(user_id, memberships, pending_bookings, now):
    grants = QualificationRequest.objects.filter(
        requested_by_id=user_id, beneficiary_membership_id__in=memberships,
        category__lab_id=F("beneficiary_membership__lab_id"),
    )
    managed = org.list_my_labs(user_id=user_id).filter(role=LabMembership.Role.LEADER)
    return {
        "creation": org.list_my_creation_requests(user_id=user_id).filter(status=LabRequestStatus.PENDING).count(),
        "join": org.list_my_join_requests(user_id=user_id).filter(
            status=LabRequestStatus.PENDING, lab__status=Lab.Status.ACTIVE,
        ).count(),
        "qualification": _qualification_requests(grants, now).count(),
        "reservation": pending_bookings,
        "policy": EquipmentPolicyRequest.objects.filter(
            lab_id__in=managed.values("lab_id"), requested_by_id=user_id,
            status=EquipmentPolicyRequest.Status.PENDING,
        ).count(),
        "leave": pending_leaves(LeaveRequest.objects.filter(membership_id__in=memberships), now=now).count(),
    }


def _reviews(leader, now, join_count):
    lab_id, user_id = leader.lab_id, leader.user_id
    members = org._effective_lab_memberships(lab_id)
    grants = list_qualification_requests_in_lab(lab_id=lab_id).filter(
        beneficiary_membership_id__in=members.values("pk"),
    ).exclude(requested_by_id=user_id).exclude(beneficiary_membership_id=leader.pk)
    bookings = _reservations(members.exclude(user_id=user_id).values("pk"), now)
    policies = list_policy_requests_in_lab(lab_id=lab_id).filter(
        requested_by_id__in=org._effective_lab_leaders(lab_id).values("user_id"),
        status=EquipmentPolicyRequest.Status.PENDING,
    ).exclude(requested_by_id=user_id)
    leaves = LeaveRequest.objects.filter(membership__lab_id=lab_id)
    return [
        ("加入审批", "org:join_review_list", join_count),
        ("资格审批", "qualification:request_list", _qualification_requests(grants, now).count()),
        ("预约管理", "reservation:manage_list", bookings.filter(visible_status=Reservation.Status.PENDING).count()),
        ("设备策略审批", "equipment:request_list", policies.count()),
        ("请假审批", "leave:reviews", pending_reviews(leaves, user_id=user_id, now=now).count()),
    ]


def _management(user_id, lab_id, now):
    leader = require_lab_leader(user_id, lab_id)
    join_count = org.pending_join_count(lab_id=lab_id)
    reviews = _reviews(leader, now, join_count)
    monitor = lab_usage_monitor_rows(lab_id=lab_id, now=now)
    usage = monitor.aggregate(
        attention=Count("pk", distinct=True, filter=Q(needs_attention=True)),
        overdue=Count("pk", distinct=True, filter=Q(is_overdue=True)),
    )
    usage["occupied"] = confirmed_actual_occupation_count_in_lab(lab_id=lab_id)
    devices = list_equipment_in_lab(lab_id=lab_id).aggregate(
        **{status.value: Count("pk", filter=Q(status=status)) for status in Equipment.Status},
    )
    try:
        with transaction.atomic():
            devices["bookable"] = booking_open_equipment_in_lab(lab_id=lab_id).count()
    except DatabaseError:
        devices["bookable"] = None
    return {
        "reviews": reviews, "join_count": join_count, "pending": sum(count for _, _, count in reviews),
        "usage": usage, "devices": devices,
        "faults": local_fault_reports(lab_id).filter(status__in=FaultReport.OPEN_STATUSES).count(),
    }


def business_home(request, ctx, user_id):
    now = timezone.now()
    labs = org.list_my_labs(user_id=user_id)
    memberships = labs.order_by().values("pk")
    reservations = _reservations(memberships, now)
    upcoming = Q(
        visible_status__in=(Reservation.Status.PENDING, Reservation.Status.APPROVED),
        start_at__lt=now + timedelta(days=14),
    )
    recent = reservations.filter(upcoming).order_by("start_at", "pk").values(
        "id", "membership__lab_id", "membership__lab__name", "equipment__name",
        "start_at", "end_at", "visible_status",
    )
    home_labs = list(labs)
    current = org.selected_lab(home_labs, request.GET.getlist("lab_id"))
    if request.GET.get("recent") == "1":
        page = Paginator(recent, 20).get_page(request.GET.get("page"))
        page.object_list = list(page.object_list)
        return {"recent_page": page, "current": current, "home_labs": home_labs}

    counts = reservations.aggregate(
        recent=Count("pk", filter=upcoming),
        pending=Count("pk", filter=Q(visible_status=Reservation.Status.PENDING)),
    )
    submitted = _submitted(user_id, memberships, counts["pending"], now)
    deadline = now + REMINDER_RULES["QUALIFICATION_EXPIRING_WEEK"].lead_time
    qualifications = current_qualification_rows(now=now).filter(membership_id__in=memberships)
    reminders = list_my_notifications(user_id=user_id, unread_only=True).filter(event_type__in=REMINDER_RULES)
    usage = my_current_usage_rows(user_id=user_id, now=now)
    data = {
        "current": current, "home_labs": home_labs,
        "recent_count": counts["recent"], "recent": list(recent[:5]),
        "submitted": submitted, "waiting": sum(submitted.values()),
        "grants": qualifications.aggregate(total=Count("pk"), expiring=Count("pk", filter=Q(expires_at__lte=deadline))),
        "usage": usage.aggregate(total=Count("pk"), attention=Count("pk", filter=Q(needs_attention=True))),
        "reminders": list(reminders[:3]),
    }
    if current:
        lab_id = current["lab_id"]
        data["announcements"] = recent_announcements(ctx=ctx, lab_id=lab_id)
        if current["role"] == LabMembership.Role.LEADER:
            data["management"] = _management(user_id, lab_id, now)
            data["pending_count"] = data["management"]["join_count"]
    return data


def platform_home(ctx):
    admin = require_platform_admin(ctx)
    labs = org.active_lab_counts()
    enabled = User.objects.filter(account_type=User.AccountType.BUSINESS, is_active=True).count()
    rows, _ = audit.list_platform_audit_logs(audit.normalize_filters())
    labels = dict(audit.result_choices())
    events = [
        (row["occurred_at"], row["action"], labels.get(row["result"], row["result"]))
        for row in rows[:5]
    ]
    record_query_access(
        request_ctx=ctx, actor_id=admin.pk, platform=True, lab_id=None, returned_count=len(events),
    )
    return {"labs": labs, "enabled": enabled, "events": events}
