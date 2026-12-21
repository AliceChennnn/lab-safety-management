"""Integration with the actual login, read transaction, navigation and business lists."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import OperationalError, connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from audit.services import Action
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from fault.models import FaultReport
from leave.models import LeaveRequest
from notice.models import Announcement, Notification
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.selectors import get_effective_leader_count, get_formal_leader_count
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation
from reservation.validation import START_GRACE_PERIOD
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord


class WorkbenchMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, LabMembership, Reservation, UsageRecord, AuditLog)
        self.user, self.client = self.login("board")
        self.peer = User.objects.create_user(username="peer")
        self.a = Lab.objects.create(name="甲", created_by=self.user)
        self.b = Lab.objects.create(name="乙", created_by=self.peer)
        self.leader = LabMembership.objects.create(user=self.user, lab=self.a, role="LEADER")
        self.member = LabMembership.objects.create(user=self.user, lab=self.b)
        self.other = LabMembership.objects.create(user=self.peer, lab=self.a, role="LEADER")
        self.device = self.equipment(self.a, "仪器甲")
        self.remote = self.equipment(self.b, "仪器乙")
        self.now = timezone.now()

    def login(self, name, admin=False):
        password = uuid4().hex
        user = User.objects.create_user(username=name, password=password,
                                        account_type="ADMIN" if admin else "BUSINESS")
        client = Client()
        response = client.post("/platform/login/" if admin else "/login/",
                               {"username": name, "password": password})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return user, client

    def equipment(self, lab, name, **kwargs):
        category = EquipmentCategory.objects.create(lab=lab, name=name)
        return Equipment.objects.create(lab=lab, category=category, asset_code=name, name=name, **kwargs)

    def book(self, member, device, delta, status="PENDING"):
        start = self.now + delta
        end = start + timedelta(minutes=30)
        return Reservation.objects.create(
            membership=member, equipment=device, start_at=start, end_at=end, effective_end_at=end,
            status=status, approval_method="MANUAL", lab_name_snapshot=member.lab.name,
            equipment_name_snapshot=device.name,
        )

    def home(self, lab=None, **params):
        if lab:
            params["lab_id"] = lab.pk
        response = self.client.get("/", params)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response

    def test_recent_global_grace_deadlines_limit_and_more(self):
        grace = self.book(self.leader, self.device, -START_GRACE_PERIOD + timedelta(seconds=1), "APPROVED")
        expected = [grace.pk]
        for n in range(1, 6):
            expected.append(self.book(self.member, self.remote, timedelta(hours=n)).pk)
        horizon = timedelta(days=14)
        expected.append(self.book(self.member, self.remote, horizon - timedelta(seconds=1)).pk)
        for delta, status in ((-START_GRACE_PERIOD, "APPROVED"), (timedelta(), "PENDING"),
                              (horizon, "APPROVED"), (horizon + timedelta(seconds=1), "PENDING")):
            self.book(self.leader, self.device, delta, status)
        for status in ("REJECTED", "CANCELLED", "EXPIRED", "IN_USE", "COMPLETED"):
            self.book(self.leader, self.device, timedelta(minutes=2), status)
        self.book(self.other, self.device, timedelta(minutes=1))
        self.book(self.leader, self.remote, timedelta(minutes=1))
        snapshot = list(Reservation.objects.order_by("pk").values_list("status", flat=True))
        with patch("common.workbench.timezone.now", return_value=self.now):
            for lab in (self.a, self.b, None):
                page = self.home(lab)
                self.assertEqual(page.context["recent_count"], 7)
                self.assertEqual([r["id"] for r in page.context["recent"]], expected[:5])
                self.assertEqual(page.context["submitted"]["reservation"], 7)
                self.assertContains(page, reverse("reservation:my_detail", args=[self.b.pk, expected[1]]))
                more = self.home(lab, recent=1)
                self.assertEqual([r["id"] for r in more.context["recent_page"]], expected)
        self.assertEqual(snapshot, list(Reservation.objects.order_by("pk").values_list("status", flat=True)))

    def test_each_queue_excludes_own_and_expired_requests(self):
        outsider = User.objects.create_user(username="outside")
        join = LabJoinRequest.objects.create(applicant=outsider, lab=self.a)
        LabJoinRequest.objects.create(applicant=outsider, lab=self.a, status="INVALIDATED")
        LabCreationRequest.objects.create(applicant=self.user, proposed_name="创建中")
        for subject in (self.leader, self.other):
            booking = self.book(subject, self.device, timedelta(hours=1))
            self.book(subject, self.device, timedelta(minutes=-1))
            policy = EquipmentPolicyRequest.objects.create(
                lab=self.a, requested_by=subject.user, target_type="CATEGORY", proposed_changes={},
                request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            )
            for expires in (self.now - timedelta(minutes=1), None):
                grant = QualificationRequest.objects.create(
                    requested_by=subject.user, beneficiary_membership=subject, category=self.device.category,
                    training_date=self.now.date(), expected_training_version=1, requested_expires_at=expires,
                )
            for status, offset in (("PENDING", 1), ("PENDING", -1), ("WITHDRAWN", 2)):
                start = self.now + timedelta(days=offset)
                end = start + timedelta(hours=2)
                LeaveRequest.objects.create(
                    membership=subject, start_at=start, end_at=end, effective_end_at=end, reason="私人正文",
                    status=status, approval_method="MANUAL",
                )
        page = self.home(self.a)
        self.assertNotContains(page, "私人正文")
        self.assertEqual(page.context["submitted"], {
            "creation": 1, "join": 0, "qualification": 1, "reservation": 1, "policy": 1, "leave": 1,
        })
        management = page.context["management"]
        self.assertEqual(management["pending"], 5)
        expected = {
            "org:join_review_list": join.pk,
            "qualification:request_list": grant.pk,
            "equipment:request_list": policy.pk,
            "reservation:manage_list": booking.pk,
        }
        for label, route, count in management["reviews"]:
            with self.subTest(label=label):
                self.assertEqual(count, 1)
                url = reverse(route, args=[self.a.pk])
                self.assertContains(page, url)
                target = self.client.get(url)
                self.assertEqual(target.status_code, 200)
                if route == "leave:reviews":
                    self.assertEqual(len(target.context["rows"]), count)
                elif route == "reservation:manage_list":
                    rows = target.context["page_obj"]
                    ids = [r.pk for r in rows if r.visible_status == "PENDING" and r.membership_id != self.leader.pk]
                    self.assertEqual(ids, [expected[route]])
                else:
                    rows = target.context["page_obj"]
                    eligible = [r for r in rows if r["status"] == "PENDING"]
                    if route == "equipment:request_list":
                        eligible = [r for r in eligible if r["requested_by__username"] != self.user.username]
                    elif route == "qualification:request_list":
                        eligible = [r for r in eligible if r["beneficiary_membership_id"] != self.leader.pk]
                        for row in eligible:
                            detail = self.client.get(reverse("qualification:request_detail", args=[self.a.pk, row["id"]]))
                            row["expiry"] = detail.context["item"]["requested_expires_at"]
                        eligible = [r for r in eligible if not r["expiry"] or r["expiry"] > self.now]
                    self.assertEqual([r["id"] for r in eligible], [expected[route]])
        self.assertNotContains(self.home(self.b), "待我审批")
        LabMembership.objects.filter(pk=self.member.pk).update(role="LEADER")
        self.assertEqual(self.home(self.b).context["management"]["pending"], 0)
        self.assertEqual(self.home(self.a).context["management"]["pending"], 5)

    def test_usage_attention_is_distinct_and_does_not_release_occupation(self):
        booking = self.book(self.leader, self.device, timedelta(hours=-1), "IN_USE")
        use = UsageRecord.objects.create(reservation=booking, started_at=booking.start_at,
                                         authorization_ended_at=self.now, start_condition="NORMAL")
        marker = ActiveUsage.objects.create(usage=use, equipment=self.device)
        for kind in ("OVERDUE", "POLICY_CHANGED"):
            UsageAnomaly.objects.create(usage=use, anomaly_type=kind, occurred_at=self.now)
        old = self.book(self.other, self.device, timedelta(hours=-3), "COMPLETED")
        finished = UsageRecord.objects.create(reservation=old, started_at=old.start_at,
                                               ended_at=old.end_at, start_condition="NORMAL")
        UsageAnomaly.objects.create(usage=finished, anomaly_type="OVERDUE", occurred_at=old.end_at)
        self.equipment(self.a, "暂停预约", booking_open=False)
        for status in ("REPORTED", "CONFIRMED", "RESOLVED", "DISMISSED", "SCRAPPED", "LAB_CLOSED"):
            FaultReport.objects.create(equipment=self.device, reporter=self.other,
                                       occurrence_stage="OTHER", status=status)
        data = self.home(self.a).context
        self.assertEqual(data["usage"], {"total": 1, "attention": 1})
        management = data["management"]
        self.assertEqual(management["usage"], {"occupied": 1, "attention": 1, "overdue": 1})
        self.assertEqual(management["faults"], 2)
        self.assertEqual(management["devices"]["bookable"], 0)
        self.assertEqual(management["devices"]["AVAILABLE"], 2)
        for url in (reverse("usage:current"), reverse("usage:manage_list", args=[self.a.pk])):
            self.assertEqual([row.pk for row in self.client.get(url).context["page_obj"]], [use.pk])
        self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
        missing = self.book(self.other, self.equipment(self.a, "无标记"), timedelta(minutes=-5), "IN_USE")
        UsageRecord.objects.create(reservation=missing, started_at=missing.start_at, start_condition="NORMAL")
        page = self.home(self.a)
        self.assertEqual(page.context["management"]["usage"], {"occupied": None, "attention": 2, "overdue": 1})
        self.assertContains(page, "实际占用设备<strong>暂无法确认</strong>")

    def test_open_metric_links_to_matching_devices_regardless_of_occupied_status(self):
        booking = self.book(self.leader, self.device, timedelta(minutes=-5), "IN_USE")
        usage = UsageRecord.objects.create(reservation=booking, started_at=booking.start_at,
                                          authorization_ended_at=self.now, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=self.device, usage=usage)
        self.equipment(self.a, "关闭预约", booking_open=False)
        broken = self.equipment(self.a, "待检仪器")
        FaultReport.objects.create(equipment=broken, reporter=self.leader, occurrence_stage="OTHER", status="REPORTED")
        page = self.home(self.a)
        self.assertContains(page, "实际占用设备<strong>1</strong>")
        self.assertContains(page, "开放预约设备<strong>1</strong>")
        url = reverse("equipment:equipment_list", args=[self.a.pk]) + "?booking=open"
        self.assertContains(page, f'href="{url}"')
        self.assertEqual([r["id"] for r in self.client.get(url).context["page_obj"]], [self.device.pk])
        with patch("common.workbench.booking_open_equipment_in_lab", side_effect=OperationalError("test")):
            page = self.home(self.a)
        self.assertContains(page, "开放预约设备<strong>暂无法确认</strong>")
        self.assertContains(page, "实际占用设备<strong>1</strong>")

    def test_local_announcements_and_immediate_loss_of_management(self):
        for lab, title in ((self.a, "甲公告"), (self.b, "乙公告")):
            Announcement.objects.create(lab=lab, title=title, published_by=self.peer)
        self.assertContains(self.home(self.a), "甲公告")
        self.assertNotContains(self.home(self.b), "甲公告")
        self.assertNotContains(self.client.get(f"/?lab_id={self.a.pk}&lab_id={self.b.pk}"), "甲公告")
        self.assertContains(self.home(self.a), "实验室管理工作台")
        self.leader.role = "MEMBER"
        self.leader.save()
        self.assertNotContains(self.home(self.a), "实验室管理工作台")
        self.assertContains(self.home(self.a), "甲公告")
        for member, reason in ((self.leader, "REMOVED"), (self.member, "LEFT")):
            LabMembership.objects.filter(pk=member.pk).update(
                status="ENDED", end_reason=reason, ended_at=self.now, active_marker=None,
            )
            self.assertNotContains(self.home(member.lab), member.lab.name + "公告")
        LabJoinRequest.objects.create(applicant=self.user, lab=self.a)
        page = self.home(self.a)
        self.assertContains(page, "尚未加入实验室")
        self.assertEqual(page.context["waiting"], 1)
        self.assertContains(page, reverse("org:my_join_requests"))

    def test_new_business_account_can_find_and_create_labs_from_home(self):
        _, newcomer = self.login("newcomer")
        home = newcomer.get(reverse("accounts:home"))
        self.assertContains(home, "尚未加入实验室")
        content = home.content.decode().split('id="main-content"', 1)[1]
        first_card = content.split('<details class="card"', 1)[0]
        for route, label in (("org:lab_discovery", "找实验室"),
                             ("org:creation_request_create", "申请创建实验室")):
            url = reverse(route)
            self.assertIn(f'href="{url}">{label}</a>', first_card)
            self.assertEqual(newcomer.get(url).status_code, 200)
        self.assertNotContains(self.client.get(reverse("accounts:home")), "尚未加入实验室")
        _, admin = self.login("onboarding-admin", admin=True)
        self.assertNotContains(admin.get(reverse("accounts:home")), "尚未加入实验室")

    def test_grants_notifications_and_archived_scope(self):
        for n, days in enumerate((7, 8, -1, None)):
            category = EquipmentCategory.objects.create(lab=self.b, name=f"类别{n}")
            Qualification.objects.create(
                membership=self.member, category=category, granted_by=self.peer, training_version=1,
                training_date=self.now.date(), valid_from=self.now - timedelta(days=2),
                expires_at=self.now + timedelta(days=days) if days else None,
            )
        for recipient in (self.user, self.peer):
            Notification.objects.create(recipient=recipient, event_type="QUALIFICATION_EXPIRING_WEEK",
                                        title=f"提醒-{recipient.username}", content="通知正文", event_key="key")
        page = self.home(self.a)
        self.assertEqual(page.context["grants"], {"total": 3, "expiring": 1})
        self.assertContains(page, "提醒-board")
        self.assertNotContains(page, "提醒-peer")
        self.assertNotContains(page, "通知正文")
        self.assertEqual(page.wsgi_request.unread_count, 1)
        self.assertFalse(Notification.objects.filter(read_at__isnull=False).exists())
        self.book(self.member, self.remote, timedelta(hours=1))
        Lab.objects.filter(pk=self.b.pk).update(status="ARCHIVED", archived_at=self.now)
        page = self.home(self.b)
        self.assertEqual(page.context["grants"]["total"], 0)
        self.assertEqual(page.context["recent_count"], 0)
        self.assertIsNone(page.context["current"])
        Lab.objects.filter(pk=self.a.pk).update(status="ARCHIVED", archived_at=self.now)
        self.assertNotContains(self.home(self.a), "实验室管理工作台")

    def test_platform_counts_and_audit_access(self):
        admin, client = self.login("platform", admin=True)
        LabMembership.objects.create(lab=self.b, user=admin, role="LEADER")
        Lab.objects.create(name="历史", status="ARCHIVED", created_by=self.peer)
        LabCreationRequest.objects.create(applicant=self.user, proposed_name="私有申请名")
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        User.objects.filter(pk=self.peer.pk).update(locked_until=self.now + timedelta(days=1))
        self.assertEqual(get_formal_leader_count(self.a.pk), 2)
        self.assertEqual(get_effective_leader_count(self.a.pk), 1)
        page = client.get("/", {"lab_id": self.b.pk})
        self.assertEqual(page.context["labs"], {"running": 2, "unstaffed": 1})
        self.assertEqual(page.context["enabled"], 1)
        self.assertEqual(page.context["pending_count"], 1)
        for text in ("私有申请名", "实验室管理工作台", "个人工作台", "加入审批"):
            self.assertNotContains(page, text)
        event = AuditLog.objects.get(action=Action.AUDIT_QUERIED)
        self.assertEqual(event.actor_id, admin.pk)
        self.assertEqual(event.after_data, {"returned_count": len(page.context["events"])})
        User.objects.filter(pk=self.peer.pk).update(is_active=False)
        self.assertEqual(client.get("/").context["labs"]["unstaffed"], 2)

    def test_query_count_is_independent_of_labs_and_bookings(self):
        self.book(self.leader, self.device, timedelta(hours=1))
        self.home(self.a)
        with CaptureQueriesContext(connection) as baseline:
            self.home(self.a)
        for n in range(10):
            lab = Lab.objects.create(name=f"实验室{n}", created_by=self.user)
            member = LabMembership.objects.create(lab=lab, user=self.user, role="LEADER")
            self.book(member, self.equipment(lab, f"设备{n}"), timedelta(hours=2))
        with CaptureQueriesContext(connection) as expanded:
            page = self.home(self.a)
        self.assertEqual(page.context["recent_count"], 11)
        self.assertEqual(len(expanded), len(baseline))

    def test_governance_filter_matches_platform_counts_and_permissions(self):
        admin, client = self.login("governance-admin", admin=True)
        url = reverse("org:governance_labs")
        # One active leader with a temporary login lock, one disabled leader.
        User.objects.filter(pk=self.peer.pk).update(locked_until=self.now + timedelta(hours=1))
        disabled = User.objects.create_user(username="disabled-leader", is_active=False)
        LabMembership.objects.create(user=disabled, lab=self.b, role="LEADER")
        LabMembership.objects.create(user=admin, lab=self.b, role="LEADER")
        archived = Lab.objects.create(name="Archived lab", created_by=self.peer, status="ARCHIVED")
        LabMembership.objects.create(user=self.peer, lab=archived, role="LEADER")
        ended = User.objects.create_user(username="ended-leader")
        LabMembership.objects.create(user=ended, lab=self.b, role="LEADER", status="ENDED",
                                     active_marker=None, ended_at=self.now)
        counts = client.get("/").context["labs"]
        self.assertEqual(counts, {"running": 2, "unstaffed": 1})
        for scope, expected in (("all", [self.a.pk, self.b.pk]),
                                ("staffed", [self.a.pk]), ("unstaffed", [self.b.pk])):
            page = client.get(url, {"leaders": scope})
            self.assertEqual(page.status_code, 200)
            self.assertEqual([row["id"] for row in page.context["page_obj"]], expected)
            for row in page.context["page_obj"]:
                self.assertEqual(row["effective_leader_count"], get_effective_leader_count(row["id"]))
            self.assertNotContains(page, archived.name)
        self.assertContains(page, reverse("org:leaders", args=[self.b.pk]))
        self.assertContains(page, "无有效负责人")
        self.assertEqual(page.context["page_obj"].paginator.count, counts["unstaffed"])
        self.assertEqual(self.client.get(url, {"leaders": "unstaffed"}).status_code, 403)
        self.assertEqual(Client().get(url).status_code, 302)
        with CaptureQueriesContext(connection) as baseline:
            client.get(url, {"leaders": "unstaffed"})
        Lab.objects.bulk_create([Lab(name=f"Additional {n}", created_by=self.peer) for n in range(22)])
        with CaptureQueriesContext(connection) as expanded:
            page = client.get(url, {"leaders": "unstaffed"})
        self.assertEqual(len(expanded), len(baseline))
        self.assertEqual(page.context["page_obj"].paginator.count, 23)
        self.assertContains(page, "?leaders=unstaffed&amp;page=2")
        self.assertEqual(len(client.get(url, {"leaders": "unstaffed", "page": 2}).context["page_obj"]), 3)
