from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase

from .models import ActiveUsage, UsageRecord


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StartUsagePagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.start = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)
        self.enterContext(patch("django.utils.timezone.now", return_value=self.start + timedelta(minutes=1)))
        password = uuid4().hex
        self.owner = User.objects.create_user(username="start-owner", password=password)
        self.leader = User.objects.create_user(username="start-leader")
        self.lab = Lab.objects.create(name="Start lab", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Qualification required")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="START-01", name="Microscope",
        )
        self.reservation = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=self.start,
            end_at=self.start + timedelta(hours=1), effective_end_at=self.start + timedelta(hours=1),
            status=Reservation.Status.APPROVED, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )
        ReservationSlot.objects.bulk_create([
            ReservationSlot(reservation=self.reservation, equipment=self.equipment, slot_start=self.start),
            ReservationSlot(reservation=self.reservation, equipment=self.equipment,
                            slot_start=self.start + timedelta(minutes=30)),
        ])
        self.client = Client(enforce_csrf_checks=True)
        login_url = reverse("accounts:login")
        self.client.get(login_url)
        self.assertEqual(self._post(login_url, username=self.owner.username, password=password).status_code, 302)
        self.start_url = reverse("usage:start", args=(self.lab.pk, self.reservation.pk))

    def _post(self, url, **data):
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        return self.client.post(url, {"csrfmiddlewaretoken": token, **data})

    def test_start_form_preserves_fault_reporting_when_qualification_is_missing(self):
        response = self.client.get(self.start_url)
        self.assertContains(response, "当前资格未覆盖完整预约时段。")
        self.assertNotContains(response, 'value="normal"')
        self.assertContains(response, 'value="on"')
        self.assertContains(response, "提交故障报告")

        self.assertEqual(self._post(self.start_url, fault_found="normal").status_code, 409)
        self.assertEqual(self._post(self.start_url, fault_found="on").status_code, 400)
        self.assertFalse(UsageRecord.objects.exists())
        self.assertFalse(ActiveUsage.objects.exists())
        self.assertFalse(FaultReport.objects.exists())
        self.assertTrue(Equipment.objects.get(pk=self.equipment.pk).booking_open)

        report = self._post(self.start_url, fault_found="on", fault_description="Broken casing")
        self.assertEqual(report.status_code, 302)
        fault = FaultReport.objects.get(equipment=self.equipment)
        self.assertEqual(fault.occurrence_stage, FaultReport.OccurrenceStage.BEFORE)
        self.assertEqual(fault.reporter_id, self.member.pk)
        self.assertTrue(ActiveFault.objects.filter(equipment=self.equipment, fault=fault).exists())
        self.assertFalse(Equipment.objects.get(pk=self.equipment.pk).booking_open)
        self.assertFalse(UsageRecord.objects.exists())
        self.assertFalse(ActiveUsage.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="FAULT_REPORTED", target_id=fault.pk,
                                                actor=self.owner, result="SUCCESS").exists())
        self.assertTrue(Notification.objects.filter(event_type="FAULT_SUSPECTED", target_id=fault.pk,
                                                    recipient=self.leader).exists())

    def test_at_start_deadline_get_is_read_only_and_direct_post_rechecks(self):
        with patch("django.utils.timezone.now", return_value=self.start + timedelta(minutes=15)):
            response = self.client.get(self.start_url)
            self.assertContains(response, "不在预约开始后 15 分钟的开始窗口内")
            self.assertNotContains(response, 'value="normal"')
            self.assertContains(response, 'value="on"')
            self.assertContains(response, "开始截止时间")
            self.reservation.refresh_from_db()
            self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)
            self.assertEqual(self.reservation.slots.count(), 2)

            self.assertEqual(self._post(self.start_url, fault_found="normal").status_code, 409)
            self.reservation.refresh_from_db()
            self.assertEqual(self.reservation.status, Reservation.Status.EXPIRED)
            self.assertFalse(self.reservation.slots.exists())
            self.assertFalse(UsageRecord.objects.exists())
            self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED",
                                                    target_id=self.reservation.pk).exists())

            report = self._post(self.start_url, fault_found="on", fault_description="Broken casing")
            self.assertEqual(report.status_code, 302)
            self.assertTrue(FaultReport.objects.filter(equipment=self.equipment, reporter=self.member).exists())
            self.assertFalse(UsageRecord.objects.exists())

    def test_cross_lab_start_url_cannot_report_through_a_foreign_reservation(self):
        other_lab = Lab.objects.create(name="Other lab", created_by=self.owner)
        LabMembership.objects.create(lab=other_lab, user=self.owner, role=LabMembership.Role.LEADER)
        url = reverse("usage:start", args=(other_lab.pk, self.reservation.pk))
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self._post(url, fault_found="on", fault_description="Broken casing").status_code, 404)
        self.assertFalse(FaultReport.objects.exists())
        self.assertFalse(UsageRecord.objects.exists())

    def test_archived_equipment_does_not_offer_an_invalid_start_or_report(self):
        self.equipment.status = Equipment.Status.ARCHIVED
        self.equipment.booking_open = False
        self.equipment.save(update_fields=("status", "booking_open"))

        response = self.client.get(self.start_url)
        self.assertContains(response, "设备已归档")
        self.assertNotContains(response, 'name="fault_found"')
        self.assertEqual(self._post(self.start_url, fault_found="normal").status_code, 409)
        self.assertEqual(self._post(self.start_url, fault_found="on", fault_description="Broken casing").status_code, 409)
        self.assertFalse(FaultReport.objects.exists())
        self.assertFalse(UsageRecord.objects.exists())
