from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, override_settings
from django.urls import reverse

from accounts.models import User
from common.exceptions import CommitOutcomeUnknown
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import FaultReport


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class FaultPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_client = self.login("reporter")
        self.member, self.member_client = self.login("member")
        self.leader, self.leader_client = self.login("leader")
        self.lab = Lab.objects.create(name="Local", created_by=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.member)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Optics")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, name="Microscope", asset_code="F-01", booking_open=False,
        )
        self.report_url = reverse("fault:report", args=[self.lab.pk])
        self.status_url = reverse("fault:device_status", args=[self.lab.pk, self.equipment.pk])
        self.mine_url = reverse("fault:my_reports", args=[self.lab.pk])

    def login(self, username):
        secret = uuid4().hex
        user = User.objects.create_user(username=username, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        self.assertEqual(self.post(client, "/login/", username=username, password=secret).status_code, 302)
        return user, client

    def post(self, client, url, **fields):
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, {"csrfmiddlewaretoken": token, **fields})

    def report(self, client, **overrides):
        fields = {"equipment_id": self.equipment.pk, "occurrence_stage": "BEFORE", "description": "<private>"}
        return self.post(client, self.report_url, **(fields | overrides))

    def test_preselection_and_duplicate_protect_original_report_details(self):
        response = self.owner_client.get(self.report_url, {"equipment_id": self.equipment.pk})
        self.assertEqual(response.context["form"].initial["equipment_id"], self.equipment.pk)
        response = self.report(self.owner_client)
        report = FaultReport.objects.get()
        detail = reverse("fault:detail", args=[self.lab.pk, report.pk])
        self.assertEqual(response.url, detail)
        self.assertContains(self.owner_client.get(detail), "&lt;private&gt;")
        self.assertNotContains(self.owner_client.get(detail), "<private>")
        self.assertContains(self.leader_client.get(detail), "&lt;private&gt;")
        self.assertNotContains(self.member_client.get(detail), "private", status_code=404)

        duplicate = self.report(self.member_client, description="new observation")
        self.assertEqual(duplicate.url, self.status_url)
        response = self.member_client.get(self.status_url)
        self.assertContains(response, "当前有未关闭的故障报告。")
        self.assertContains(response, "未追加或发送新的故障描述")
        self.assertContains(response, "直接联系负责人")
        self.assertNotContains(response, "new observation")
        self.assertNotContains(response, "private")
        self.assertNotContains(response, detail)
        self.assertEqual(FaultReport.objects.count(), 1)
        self.assertNotContains(self.member_client.get(self.mine_url), detail)
        self.assertContains(self.owner_client.get(self.mine_url), detail)

    def test_leader_fault_history_and_device_link_follow_current_authority(self):
        self.report(self.owner_client)
        report = FaultReport.objects.get()
        detail = reverse("fault:detail", args=[self.lab.pk, report.pk])
        history = reverse("fault:lab_history", args=[self.lab.pk])
        self.assertContains(self.leader_client.get(history), detail)
        self.assertContains(self.leader_client.get(self.status_url), detail)
        self.assertEqual(self.member_client.get(history).status_code, 403)
        self.assertNotContains(self.member_client.get(self.status_url), detail)

    def test_leader_handles_real_report_and_reopens_after_checking_safety(self):
        self.assertEqual(self.report(self.owner_client).status_code, 302)
        report = FaultReport.objects.get()
        detail = reverse("fault:detail", args=[self.lab.pk, report.pk])
        handle = reverse("fault:handle", args=[self.lab.pk, report.pk])
        self.assertNotContains(self.owner_client.get(detail), handle)
        self.assertContains(self.leader_client.get(detail), handle)
        fields = {"decision": "confirm", "note": "现场复核"}
        self.assertEqual(self.leader_client.get(handle).status_code, 405)
        self.assertEqual(self.leader_client.post(handle, fields).status_code, 403)
        self.assertEqual(self.post(self.member_client, handle, **fields).status_code, 403)
        self.assertEqual(self.post(self.leader_client, handle, **fields, equipment_id=10).status_code, 400)
        self.assertEqual(self.post(self.leader_client, handle, decision="confirm", note=" ").status_code, 400)
        self.assertEqual(self.post(self.leader_client, handle, **fields).status_code, 302)
        self.assertEqual(self.post(self.leader_client, handle, **fields).status_code, 409)
        self.assertContains(self.leader_client.get(detail), "维修完成")
        self.assertNotContains(self.owner_client.get(detail), "现场复核")
        self.assertEqual(self.post(self.leader_client, handle, decision="repair", note="已校准").status_code, 302)
        self.assertContains(self.leader_client.get(detail), 'value="reopen"')
        self.assertEqual(self.post(self.leader_client, handle, decision="reopen").status_code, 302)
        self.assertNotContains(self.leader_client.get(detail), handle)
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)

    def test_old_decision_page_rechecks_leader_and_lab(self):
        self.report(self.owner_client)
        report = FaultReport.objects.get()
        other = Lab.objects.create(name="Other", created_by=self.leader)
        LabMembership.objects.create(lab=other, user=self.leader, role="LEADER")
        fields = {"decision": "dismiss", "note": "现场复核"}
        foreign = reverse("fault:handle", args=[other.pk, report.pk])
        self.assertEqual(self.post(self.leader_client, foreign, **fields).status_code, 404)
        handle = reverse("fault:handle", args=[self.lab.pk, report.pk])
        self.assertContains(self.leader_client.get(reverse("fault:detail", args=[self.lab.pk, report.pk])), handle)
        LabMembership.objects.filter(lab=self.lab, user=self.leader).update(role="MEMBER")
        self.assertEqual(self.post(self.leader_client, handle, **fields).status_code, 403)
        report.refresh_from_db()
        self.assertEqual(report.status, "REPORTED")

    def test_csrf_and_scoped_device_choices(self):
        other_lab = Lab.objects.create(name="Elsewhere", created_by=self.member)
        category = EquipmentCategory.objects.create(lab=other_lab, name="Other")
        foreign = Equipment.objects.create(lab=other_lab, category=category, name="Other", asset_code="F-01")

        self.assertEqual(self.owner_client.post(self.report_url).status_code, 403)
        self.assertEqual(self.report(self.owner_client, usage_id=1).status_code, 400)
        self.assertEqual(self.report(self.owner_client, equipment_id=foreign.pk).status_code, 400)
        self.assertEqual(
            self.owner_client.get(self.report_url, {"equipment_id": foreign.pk}).status_code, 404
        )
        Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.ARCHIVED)
        self.assertEqual(self.report(self.owner_client).status_code, 400)
        self.assertFalse(FaultReport.objects.exists())

    def test_uncertain_result_offers_read_only_history(self):
        with patch("fault.views.workflow.report_fault", side_effect=CommitOutcomeUnknown()):
            response = self.report(self.owner_client)
        self.assertContains(response, self.mine_url, status_code=503)
        self.assertContains(response, "请停止操作并联系现场负责人", status_code=503)
        self.assertNotContains(response, "<form", status_code=503)
