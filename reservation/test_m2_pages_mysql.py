from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.exceptions import ResourceConflict
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ReservationUsagePagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        owner, self.owner_client = self._login("page-owner")
        self.leader, self.leader_client = self._login("page-leader")
        outsider, self.outside_client = self._login("page-other")
        self.lab = Lab.objects.create(name="Optics", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        other_lab = Lab.objects.create(name="Outside", created_by=outsider)
        LabMembership.objects.create(lab=other_lab, user=outsider)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Optics")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="PAGE-01", name="<Equipment>",
        )
        self.begin = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        self.end = self.begin + timedelta(hours=1)
        self.reservation = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=self.begin, end_at=self.end,
            effective_end_at=self.end, status=Reservation.Status.APPROVED,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )

    def _login(self, username):
        secret = uuid4().hex
        user = User.objects.create_user(username=username, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        self.assertEqual(self._post(client, "/login/", username=username, password=secret).status_code, 302)
        return user, client

    @staticmethod
    def _post(client, url, **data):
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, {"csrfmiddlewaretoken": token, **data})

    def test_scope_and_escaping_and_historical_projection(self):
        url = reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk))
        response = self.owner_client.get(url)
        self.assertContains(response, "&lt;Equipment&gt;")
        self.assertNotContains(response, "<Equipment>")
        self.assertEqual(self.outside_client.get(url).status_code, 404)
        self.assertEqual(self.leader_client.get(url).status_code, 404)
        manage = reverse("reservation:manage_detail", args=(self.lab.pk, self.reservation.pk))
        self.assertEqual(self.leader_client.get(manage).status_code, 200)
        self.assertEqual(self.owner_client.get(manage).status_code, 403)

        LabMembership.objects.filter(pk=self.member.pk).update(status=LabMembership.Status.ENDED, active_marker=None)
        self.assertEqual(self.owner_client.get(url).status_code, 404)
        history = self.owner_client.get(reverse("reservation:my_history"))
        self.assertContains(history, "&lt;Equipment&gt;")
        self.assertNotContains(history, url)

    def test_availability_is_read_only_and_post_conflict_returns_409(self):
        equipment_args = (self.lab.pk, self.equipment.pk)
        data = {
            "start_at": timezone.localtime(self.begin).strftime("%Y-%m-%dT%H:%M"),
            "end_at": timezone.localtime(self.end).strftime("%Y-%m-%dT%H:%M"),
        }
        url = reverse("reservation:availability", args=equipment_args)
        self.assertContains(self.owner_client.get(url, data), "该时段无预约占用")
        self.assertEqual(self.outside_client.get(url, data).status_code, 404)
        self.assertEqual(Reservation.objects.count(), 1)

        url = reverse("reservation:create", args=equipment_args)
        self.assertEqual(self.owner_client.post(url, data).status_code, 403)
        with patch("reservation.views.workflow.submit_reservation", side_effect=ResourceConflict()):
            response = self._post(self.owner_client, url, **data)
        self.assertContains(response, "预约发生冲突", status_code=409)
        self.assertContains(response, reverse("reservation:mine", args=(self.lab.pk,)), status_code=409)

    def test_leader_requires_cancellation_reason(self):
        url = reverse("reservation:manage_cancel", args=(self.lab.pk, self.reservation.pk))
        with patch("reservation.views.workflow.cancel_reservation") as cancel:
            response = self._post(self.leader_client, url, reason=" ")
        self.assertContains(response, "取消理由", status_code=400)
        cancel.assert_not_called()
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)

    def test_reservation_and_usage_posts_reject_unknown_fields(self):
        lab_id, reservation_id = self.lab.pk, self.reservation.pk
        cases = (
            (self.owner_client, reverse("reservation:create", args=(lab_id, self.equipment.pk)), {
                "start_at": timezone.localtime(self.begin).isoformat(),
                "end_at": timezone.localtime(self.end).isoformat(),
            }),
            (self.leader_client, reverse("reservation:approve", args=(lab_id, reservation_id)), {}),
            (self.leader_client, reverse("reservation:reject", args=(lab_id, reservation_id)), {"reason": "No"}),
            (self.leader_client, reverse("reservation:manage_cancel", args=(lab_id, reservation_id)), {"reason": "Stop"}),
            (self.owner_client, reverse("reservation:cancel", args=(lab_id, reservation_id)), {}),
            (self.owner_client, reverse("usage:start", args=(lab_id, reservation_id)), {}),
        )
        for client, url, data in cases:
            with self.subTest(url=url):
                self.assertEqual(self._post(client, url, unexpected="extra", **data).status_code, 400)
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)
        self.assertFalse(UsageRecord.objects.exists())

        self.reservation.status = Reservation.Status.IN_USE
        self.reservation.save(update_fields=("status",))
        usage = UsageRecord.objects.create(reservation=self.reservation, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        finish_url = reverse("usage:finish", args=(lab_id, usage.pk))
        result = self._post(self.owner_client, finish_url, confirmed_stopped="on", condition="NORMAL", reason="extra")
        self.assertEqual(result.status_code, 400)
        usage.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

    def test_use_pages_require_owner_or_local_leader_and_explicit_stop(self):
        r = self.reservation
        r.status = Reservation.Status.IN_USE
        r.save(update_fields=("status",))
        usage = UsageRecord.objects.create(reservation=r, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        mine = reverse("usage:my_detail", args=(self.lab.pk, usage.pk))
        manage = reverse("usage:manage_detail", args=(self.lab.pk, usage.pk))
        self.assertContains(self.owner_client.get(mine), "我已确认设备实际安全停止")
        self.assertContains(self.leader_client.get(manage), "代结束理由")
        self.assertEqual(self.outside_client.get(mine).status_code, 404)
        self.assertEqual(self.owner_client.get(manage).status_code, 403)
        finish = reverse("usage:finish", args=(self.lab.pk, usage.pk))
        with patch("usage.views.workflow.finish_usage") as finish_workflow:
            response = self._post(self.owner_client, finish, condition="NORMAL")
        self.assertContains(response, "我已确认设备实际安全停止", status_code=400)
        finish_workflow.assert_not_called()
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())


    def test_delegate_can_check_their_completed_result_outside_the_active_list(self):
        r = self.reservation
        r.status = Reservation.Status.COMPLETED
        r.save(update_fields=("status",))
        stop = timezone.now()
        usage = UsageRecord.objects.create(
            reservation=r, started_at=stop - timedelta(minutes=1), start_condition="NORMAL", end_condition="NORMAL",
            ended_by=self.leader, end_method=UsageRecord.EndMethod.LEADER, ended_at=stop,
        )
        detail = reverse("usage:manage_detail", args=(self.lab.pk, usage.pk))
        response = self.leader_client.get(detail)
        self.assertContains(response, "结束于")
        self.assertNotContains(response, "提交结束登记")
        self.assertNotContains(self.leader_client.get(reverse("usage:manage_list", args=(self.lab.pk,))), detail)
        self.assertEqual(self.outside_client.get(detail).status_code, 404)
