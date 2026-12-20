from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .events import EVENTS
from .models import Notification
from .targets import inbox_device_targets


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CNotificationLinkTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Notification, Reservation, UsageRecord, FaultReport)
        self.owner, self.owner_client = self.login("owner")
        self.leader, self.leader_client = self.login("leader")
        self.outside, self.outside_client = self.login("outside")
        self.lab = Lab.objects.create(name="Local lab", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Other lab", created_by=self.outside)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.manager = LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        LabMembership.objects.create(lab=self.other_lab, user=self.outside, role="LEADER")
        category = EquipmentCategory.objects.create(lab=self.lab, name="Category")
        self.equipment = Equipment.objects.create(lab=self.lab, category=category, asset_code="01", name="Meter")
        now = timezone.now()
        start = now + timedelta(days=1)
        self.reservation = Reservation.objects.create(
            equipment=self.equipment, membership=self.member, start_at=start,
            end_at=start + timedelta(hours=1), effective_end_at=start + timedelta(hours=1),
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
            status="PENDING", approval_method="MANUAL",
        )
        self.report = FaultReport.objects.create(
            equipment=self.equipment, reporter=self.member, description="private report", occurrence_stage="OTHER",
        )

    def login(self, username):
        password = uuid4().hex
        user = User.objects.create_user(username=username, password=password)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post("/login/", {
            "username": username, "password": password, "csrfmiddlewaretoken": token,
        })
        self.assertEqual(response.status_code, 302)
        return user, client

    def notification(self, account, event, target, **overrides):
        payload = dict(
            recipient=account, lab=self.lab, title=EVENTS[event].title, content=EVENTS[event].content,
            event_type=event, event_key=uuid4().hex, target_type=EVENTS[event].target_type, target_id=target,
        )
        return Notification.objects.create(**(payload | overrides))

    def assert_link(self, client, row, name=None, target_id=None):
        response = client.get(reverse("notice:notification_detail", args=[row.pk]))
        self.assertContains(response, row.content)
        expected = reverse(name, args=[self.lab.pk, target_id]) if name else None
        self.assertEqual(response.context["target_url"], expected)
        if expected:
            labels = {"FAULT_REPORT": "查看故障报告", "RESERVATION": "查看预约", "USAGE_RECORD": "查看使用记录"}
            self.assertContains(response, f'href="{expected}">{labels[row.target_type]}')
            self.assertEqual(client.get(expected).status_code, 200)
        row.refresh_from_db()
        self.assertIsNone(row.read_at)

    def test_inbox_distinguishes_devices_and_rechecks_original_recipient_membership(self):
        other = Equipment.objects.create(lab=self.lab, category=self.equipment.category,
                                         name="Meter", asset_code="M-02")
        report = FaultReport.objects.create(equipment=other, reporter=self.member,
                                           description="a different private description", occurrence_stage="OTHER")
        when = timezone.now()
        first = self.notification(self.leader, "FAULT_SUSPECTED", self.report.pk, created_at=when)
        second = self.notification(self.leader, "FAULT_SUSPECTED", report.pk, created_at=when)
        url = reverse("notice:inbox")
        page = self.leader_client.get(url)
        self.assertContains(page, "Meter（01）")
        self.assertContains(page, "Meter（M-02）")
        self.assertContains(page, "查看故障报告", count=2)
        self.assertNotContains(page, "private")
        self.assertFalse(Notification.objects.filter(read_at__isnull=False).exists())
        LabMembership.objects.filter(pk=self.manager.pk).update(status="ENDED", active_marker=None, ended_at=when)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        hidden = self.leader_client.get(url)
        self.assertContains(hidden, "设备疑似故障", count=2)
        self.assertNotContains(hidden, "M-02")
        self.assertNotContains(hidden, "查看故障报告")
        self.assert_link(self.leader_client, first)
        self.assert_link(self.leader_client, second)

    def test_batched_mixed_targets_bind_membership_and_show_original_booking_interval(self):
        usage = UsageRecord.objects.create(reservation=self.reservation, start_condition="NORMAL")
        fault = self.notification(self.owner, "FAULT_DISMISSED", self.report.pk)
        booking = self.notification(self.owner, "RESERVATION_CANCELLED", self.reservation.pk)
        used = self.notification(self.owner, "USAGE_ANOMALY_USER", usage.pk)
        ids = [fault.pk, used.pk, booking.pk]
        for _ in range(16):
            ids.append(self.notification(self.owner, "FAULT_DISMISSED", self.report.pk).pk)
        bad = self.notification(self.owner, "FAULT_SUSPECTED", self.report.pk)
        foreign = self.notification(self.leader, "FAULT_SUSPECTED", self.report.pk)
        with CaptureQueriesContext(connection) as single:
            inbox_device_targets(account=self.owner, notification_ids=[fault.pk])
        with CaptureQueriesContext(connection) as batch:
            projections = inbox_device_targets(account=self.owner, notification_ids=[*ids, bad.pk, foreign.pk])
        self.assertEqual(len(batch), len(single))
        self.assertEqual(set(projections), set(ids))
        self.assertEqual(projections[booking.pk]["start"], self.reservation.start_at)
        self.assertEqual(projections[booking.pk]["end"], self.reservation.end_at)
        self.assertEqual(projections[used.pk]["label"], "查看使用记录")
        page = self.owner_client.get(reverse("notice:inbox"))
        self.assertContains(page, timezone.localtime(self.reservation.start_at).strftime("%Y-%m-%d %H:%M"))
        self.assertContains(page, timezone.localtime(self.reservation.end_at).strftime("%Y-%m-%d %H:%M"))
        self.assertContains(page, "查看预约")

    def test_reservation_links_follow_current_role_and_original_membership(self):
        target = self.reservation.pk
        submitted = self.notification(self.leader, "MANUAL_RESERVATION_SUBMITTED", target)
        self.assert_link(self.leader_client, submitted, "reservation:manage_detail", target)
        Reservation.objects.filter(pk=target).update(status="APPROVED")
        self.assert_link(self.leader_client, submitted, "reservation:manage_detail", target)
        approved = self.notification(self.owner, "MANUAL_RESERVATION_APPROVED", target)
        self.assert_link(self.owner_client, approved, "reservation:my_detail", target)
        LabMembership.objects.filter(pk=self.manager.pk).update(role="MEMBER")
        self.assert_link(self.leader_client, submitted)
        LabMembership.objects.filter(pk=self.member.pk).update(
            status="ENDED", active_marker=None, ended_at=timezone.now(),
        )
        LabMembership.objects.create(lab=self.lab, user=self.owner, role="LEADER")
        self.assert_link(self.owner_client, approved)
        self.assertEqual(
            self.owner_client.get(reverse("reservation:my_detail", args=[self.lab.pk, target])).status_code, 404,
        )

    def test_usage_links_bind_real_record_and_do_not_widen_leader_access(self):
        Reservation.objects.filter(pk=self.reservation.pk).update(status="IN_USE")
        usage = UsageRecord.objects.create(reservation=self.reservation, start_condition="NORMAL")
        ActiveUsage.objects.create(usage=usage, equipment=self.equipment)
        user_row = self.notification(self.owner, "USAGE_ANOMALY_USER", usage.pk)
        leader_row = self.notification(self.leader, "USAGE_ANOMALY_LEADER", usage.pk)
        self.assert_link(self.owner_client, user_row, "usage:my_detail", usage.pk)
        self.assert_link(self.leader_client, leader_row, "usage:manage_detail", usage.pk)
        wrong_user = self.notification(self.leader, "USAGE_ANOMALY_USER", usage.pk)
        self.assert_link(self.leader_client, wrong_user)
        UsageRecord.objects.filter(pk=usage.pk).update(ended_at=timezone.now(), ended_by=self.owner, end_method="OWNER")
        ActiveUsage.objects.filter(usage=usage).delete()
        self.assert_link(self.leader_client, leader_row)
        self.assert_link(self.owner_client, user_row, "usage:my_detail", usage.pk)

    def test_fault_links_hide_report_from_affected_non_reporter_and_demoted_leader(self):
        suspected = self.notification(self.leader, "FAULT_SUSPECTED", self.report.pk)
        dismissed = self.notification(self.owner, "FAULT_DISMISSED", self.report.pk)
        affected = self.notification(self.leader, "FAULT_DISMISSED", self.report.pk)
        self.assert_link(self.leader_client, suspected, "fault:detail", self.report.pk)
        self.assert_link(self.owner_client, dismissed, "fault:detail", self.report.pk)
        self.assert_link(self.leader_client, affected)
        LabMembership.objects.filter(pk=self.manager.pk).update(role="MEMBER")
        self.assert_link(self.leader_client, suspected)
        self.assertEqual(
            self.leader_client.get(reverse("fault:detail", args=[self.lab.pk, self.report.pk])).status_code, 404,
        )

    def test_wrong_scope_type_target_and_inbox_hide_navigation(self):
        target = self.reservation.pk
        owner = self.notification(self.owner, "RESERVATION_CANCELLED_BY_FAULT", target)
        self.assert_link(self.owner_client, owner, "reservation:my_detail", target)
        self.assertEqual(
            self.outside_client.get(reverse("notice:notification_detail", args=[owner.pk])).status_code, 404,
        )
        wrong_lab = self.notification(self.outside, "MANUAL_RESERVATION_SUBMITTED", target, lab=self.other_lab)
        self.assert_link(self.outside_client, wrong_lab)
        wrong_type = self.notification(self.owner, "RESERVATION_EXPIRED", target, target_type="FAULT_REPORT")
        self.assert_link(self.owner_client, wrong_type)
        missing = self.notification(self.owner, "RESERVATION_EXPIRED", 2**62)
        self.assert_link(self.owner_client, missing)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        self.assert_link(self.owner_client, owner)
