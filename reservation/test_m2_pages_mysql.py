import re
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.models import User
from common.exceptions import ResourceConflict
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from leave.models import LeaveRequest
from org.models import Lab, LabMembership
from qualification.models import QualificationRequest
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .prefill import create_prefill_url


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

    def test_open_report_without_marker_prevents_availability_booking_and_start(self):
        EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
        FaultReport.objects.create(
            equipment=self.equipment, reporter=self.member, occurrence_stage="BEFORE", description="仪器异常",
        )
        dates = {"start_at": timezone.localtime(self.begin).strftime("%Y-%m-%dT%H:%M"),
                 "end_at": timezone.localtime(self.end).strftime("%Y-%m-%dT%H:%M")}
        device_args = (self.lab.pk, self.equipment.pk)
        availability = self.owner_client.get(reverse("reservation:availability", args=device_args), dates)
        self.assertContains(availability, "当前设备未开放预约")
        self.assertIsNone(availability.context["result"])
        self.assertNotContains(availability, reverse("reservation:create", args=device_args))
        self.assertContains(availability, reverse("fault:device_status", args=device_args))
        submit = self._post(self.owner_client, reverse("reservation:create", args=device_args), **dates)
        self.assertEqual(submit.status_code, 503)
        self.assertEqual(Reservation.objects.filter(equipment=self.equipment).count(), 1)

        now = timezone.now()
        Reservation.objects.filter(pk=self.reservation.pk).update(
            start_at=now - timedelta(minutes=1), end_at=now + timedelta(minutes=29),
            effective_end_at=now + timedelta(minutes=29),
        )
        start = reverse("usage:start", args=(self.lab.pk, self.reservation.pk))
        self.assertEqual(self._post(self.owner_client, start, fault_found="normal").status_code, 503)
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)
        self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())

    def test_unknown_booking_state_does_not_offer_submission_or_claim_an_empty_slot(self):
        device_args = (self.lab.pk, self.equipment.pk)
        url = reverse("reservation:availability", args=device_args)
        create_url = reverse("reservation:create", args=device_args)
        self.assertContains(self.owner_client.get(url), create_url)
        with patch("equipment.selectors.booking_open_equipment_in_lab", side_effect=OperationalError("test")):
            page = self.owner_client.get(url)
        self.assertContains(page, "预约开放状态暂无法确认")
        self.assertNotContains(page, create_url)
        self.assertNotContains(page, "该时段无预约占用")

    def test_start_action_uses_visible_status_and_half_open_window(self):
        EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
        detail = reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk))
        start = reverse("usage:start", args=(self.lab.pk, self.reservation.pk))
        report = reverse("fault:report", args=(self.lab.pk,))
        deadline = self.begin + timedelta(minutes=15)
        cases = (
            (self.begin - timedelta(microseconds=1), "已批准", False),
            (self.begin, "已批准", True),
            (deadline - timedelta(microseconds=1), "已批准", True),
            (deadline, "已过期", False),
        )
        for now, status, can_start in cases:
            with self.subTest(now=now), patch("reservation.views.timezone", wraps=timezone) as clock:
                clock.now.return_value = now
                response = self.owner_client.get(detail)
                self.assertContains(response, status)
                self.assertContains(response, report)
                if can_start:
                    self.assertContains(response, start)
                else:
                    self.assertNotContains(response, start)
                self.assertContains(response, timezone.localtime(deadline).strftime("%Y-%m-%d %H:%M"))
                self.reservation.refresh_from_db()
                self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)
                self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())

    def test_approved_reservation_reports_own_qualification_leave_and_device_blockers(self):
        detail = reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk))
        start = reverse("usage:start", args=(self.lab.pk, self.reservation.pk))
        report = reverse("fault:report", args=(self.lab.pk,))
        rebook = reverse("reservation:availability", args=(self.lab.pk, self.equipment.pk))
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.begin
            response = self.owner_client.get(detail)
            self.assertContains(response, "当前资格未覆盖完整预约时段")
            self.assertContains(response, "请查看本人资格")
            self.assertNotContains(response, start)
            self.assertContains(response, report)
            self.assertContains(response, rebook)

            EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
            leave = LeaveRequest.objects.create(
                membership=self.member, start_at=self.begin, end_at=self.end, effective_end_at=self.end,
                status=LeaveRequest.Status.APPROVED, approval_method=LeaveRequest.ApprovalMethod.MANUAL,
                lab_name_snapshot=self.lab.name, reason="private-leave-body",
            )
            response = self.owner_client.get(detail)
            self.assertContains(response, "预约的剩余时段与已批准请假冲突")
            self.assertContains(response, "请查看本人的请假安排")
            self.assertNotContains(response, "private-leave-body")
            self.assertNotContains(response, start)
            self.assertContains(response, report)

            LeaveRequest.objects.filter(pk=leave.pk).update(status=LeaveRequest.Status.CANCELLED)
            Equipment.objects.filter(pk=self.equipment.pk).update(
                status=Equipment.Status.SUSPECTED_FAULT, booking_open=False,
            )
            response = self.owner_client.get(detail)
            self.assertContains(response, "设备状态为疑似故障或故障")
            self.assertContains(response, "当前设备未开放预约")
            self.assertNotContains(response, start)
            self.assertContains(response, report)

    def test_overdue_occupation_blocks_next_start_without_disclosing_owner(self):
        EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
        prior_user = User.objects.create_user(username="prior-private-operator")
        prior_member = LabMembership.objects.create(lab=self.lab, user=prior_user)
        earlier = Reservation.objects.create(
            membership=prior_member, equipment=self.equipment, start_at=self.begin - timedelta(hours=1),
            end_at=self.begin, effective_end_at=self.begin, status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )
        prior_usage = UsageRecord.objects.create(
            reservation=earlier, started_at=earlier.start_at, start_condition="NORMAL",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=prior_usage)
        detail = reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk))
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.begin + timedelta(minutes=1)
            response = self.owner_client.get(detail)
        self.assertContains(response, "设备仍有未结束的实际使用")
        self.assertContains(response, "请联系负责人核实实际停止情况")
        self.assertNotContains(response, "prior-private-operator")
        self.assertNotContains(response, reverse("usage:manage_detail", args=(self.lab.pk, prior_usage.pk)))
        self.assertNotContains(response, reverse("usage:start", args=(self.lab.pk, self.reservation.pk)))
        self.assertContains(response, reverse("fault:report", args=(self.lab.pk,)))
        self.assertTrue(ActiveUsage.objects.filter(usage=prior_usage).exists())
        prior_usage.refresh_from_db()
        self.assertIsNone(prior_usage.ended_at)

    def test_unfinished_usage_without_marker_blocks_get_and_post_but_allows_fault_report(self):
        EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
        now = timezone.now()
        start_at = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)
        if now >= start_at + timedelta(minutes=15):
            start_at += timedelta(minutes=30)
        now = max(now, start_at)
        end_at = start_at + timedelta(hours=1)
        Reservation.objects.filter(pk=self.reservation.pk).update(
            start_at=start_at, end_at=end_at, effective_end_at=end_at,
        )
        prior_user = User.objects.create_user(username="prior-without-marker")
        prior_member = LabMembership.objects.create(lab=self.lab, user=prior_user)
        earlier = Reservation.objects.create(
            membership=prior_member, equipment=self.equipment, start_at=start_at - timedelta(hours=1),
            end_at=start_at, effective_end_at=start_at, status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )
        prior_usage = UsageRecord.objects.create(
            reservation=earlier, started_at=earlier.start_at, start_condition="NORMAL",
        )
        detail = reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk))
        start = reverse("usage:start", args=(self.lab.pk, self.reservation.pk))
        report = reverse("fault:report", args=(self.lab.pk,))
        with patch("django.utils.timezone.now", return_value=now):
            response = self.owner_client.get(detail)
            self.assertContains(response, "暂时无法核实设备使用条件")
            self.assertNotContains(response, start)
            self.assertNotContains(response, "prior-without-marker")
            self.assertContains(response, report)
            response = self._post(self.owner_client, start, fault_found="normal")
            self.assertEqual(response.status_code, 503)
            self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())
            self.assertFalse(ActiveUsage.objects.exists())
            self.reservation.refresh_from_db()
            self.assertEqual(self.reservation.status, Reservation.Status.APPROVED)

            EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=True)
            response = self._post(self.owner_client, report, equipment_id=self.equipment.pk,
                                  occurrence_stage="BEFORE", description="Observed hazard")
            self.assertEqual(response.status_code, 302)
            self.assertTrue(FaultReport.objects.filter(reporter=self.member, equipment=self.equipment).exists())
            self.equipment.refresh_from_db()
            self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
            self.assertFalse(self.equipment.booking_open)
        prior_usage.refresh_from_db()
        self.assertIsNone(prior_usage.ended_at)

    def test_archived_equipment_has_no_unavailable_fault_or_booking_action(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.ARCHIVED, booking_open=False)
        Reservation.objects.filter(pk=self.reservation.pk).update(status=Reservation.Status.CANCELLED)
        response = self.owner_client.get(reverse("reservation:my_detail", args=(self.lab.pk, self.reservation.pk)))
        self.assertEqual(response.status_code, 200)
        # 侧栏有实验室级快速报障和设备列表，设备操作只检查预约详情正文。
        main = re.search(r'<main\b[^>]*\sid="main-content"[^>]*>(.*?)</main>', response.text, re.S)
        self.assertIsNotNone(main)
        body = main.group(1)
        self.assertIn("设备已归档，无法提交新的故障报告", body)
        self.assertNotIn(reverse("fault:report", args=(self.lab.pk,)), body)
        equipment_args = (self.lab.pk, self.equipment.pk)
        self.assertNotIn(reverse("reservation:availability", args=equipment_args), body)
        self.assertNotIn(reverse("reservation:create", args=equipment_args), body)
        self.assertNotIn(reverse("usage:start", args=(self.lab.pk, self.reservation.pk)), body)
        self.assertIn(reverse("equipment:equipment_list", args=(self.lab.pk,)), body)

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
        self.assertContains(response, "改时段并查询", status_code=409)
        self.assertNotContains(response, "看同类设备", status_code=409)
        with patch("reservation.views.workflow.submit_reservation", side_effect=ResourceConflict()), patch(
            "reservation.views.recommend_for_reservation_conflict", side_effect=OperationalError("lookup unavailable"),
        ):
            unavailable = self._post(self.owner_client, url, **data)
        self.assertContains(unavailable, "暂时无法查询同类设备", status_code=409)
        self.assertContains(unavailable, f'value="{data["start_at"]}"', status_code=409)

    def test_available_slot_survives_navigation_and_later_conflict_offers_same_interval(self):
        EquipmentCategory.objects.filter(pk=self.equipment.category_id).update(requires_qualification=False)
        spare = Equipment.objects.create(lab=self.lab, category=self.equipment.category, name="备用仪器", asset_code="SP")
        dates = {key: timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")
                 for key, value in (("start_at", self.begin), ("end_at", self.end))}
        scope = (self.lab.pk, self.equipment.pk)
        search = reverse("reservation:availability", args=scope)
        submit = reverse("reservation:create", args=scope)
        selected = reverse("reservation:create", args=scope, query=dates)
        available = self.owner_client.get(search, dates)
        self.assertContains(available, f'form="availability-interval" formaction="{submit}"')
        self.assertContains(available, '<form id="availability-interval" method="get"')
        for value in dates.values():
            self.assertContains(available, f'value="{value}"')
        prefilled = self.owner_client.get(selected)
        for value in dates.values():
            self.assertContains(prefilled, f'value="{value}"')
        self.assertEqual(Reservation.objects.count(), 1)

        # The interval was available during lookup; it is taken before confirmation.
        ReservationSlot.objects.create(reservation=self.reservation, equipment=self.equipment, slot_start=self.begin)
        conflict = self._post(self.owner_client, submit, **dates)
        alternative = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=spare.pk, start_at=self.begin, end_at=self.end,
        )
        self.assertIn("2026-", alternative)
        self.assertIn("%3A00%3A00%2B08%3A00", alternative)
        for page, status in ((conflict, 409), (self.owner_client.get(search, dates), 200)):
            self.assertContains(page, "改时段", status_code=status)
            self.assertContains(page, "看同类设备", status_code=status)
            self.assertContains(page, f'href="{escape(alternative)}"', status_code=status)
            for value in dates.values():
                self.assertContains(page, f'value="{value}"', status_code=status)
        self.assertEqual(self.outside_client.get(alternative).status_code, 404)
        spare_form = self.owner_client.get(alternative)
        self.assertContains(spare_form, spare.name)
        for value in dates.values():
            self.assertContains(spare_form, f'value="{value}"')
        self.assertEqual(Reservation.objects.count(), 1)
        accepted = self._post(self.owner_client, reverse("reservation:create", args=(self.lab.pk, spare.pk)), **dates)
        spare_reservation = Reservation.objects.get(equipment=spare)
        self.assertRedirects(accepted, reverse("reservation:my_detail", args=(self.lab.pk, spare_reservation.pk)))
        self.assertEqual((spare_reservation.start_at, spare_reservation.end_at), (self.begin, self.end))
        self.assertEqual(self.reservation.slots.count(), 1)

    def test_missing_qualification_points_to_own_existing_request_or_scoped_form(self):
        scope = (self.lab.pk, self.equipment.pk)
        submit = reverse("reservation:create", args=scope)
        dates = {key: timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")
                 for key, value in (("start_at", self.begin), ("end_at", self.end))}
        application = reverse("qualification:request_create", args=[self.lab.pk],
                              query={"category": self.equipment.category_id})
        denied = self._post(self.owner_client, submit, **dates)
        self.assertContains(denied, f'href="{escape(application)}"', status_code=409)
        for value in dates.values():
            self.assertContains(denied, f'value="{value}"', status_code=409)

        pending = QualificationRequest.objects.create(
            requested_by=self.member.user, beneficiary_membership=self.member, category=self.equipment.category,
            trainer="Trainer", training_date=self.begin.date(), training_evidence="private", expected_training_version=1,
        )
        progress = reverse("qualification:request_detail", args=[self.lab.pk, pending.pk])
        self.assertContains(self._post(self.owner_client, submit, **dates), f'href="{progress}"', status_code=409)
        detail = reverse("reservation:my_detail", args=[self.lab.pk, self.reservation.pk])
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.begin
            self.assertContains(self.owner_client.get(detail), f'href="{progress}"')
            self.assertNotContains(self.outside_client.get(detail), progress, status_code=404)
        self.assertEqual(Reservation.objects.count(), 1)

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
        owner_detail = self.owner_client.get(mine)
        self.assertContains(owner_detail, "我已确认设备实际安全停止")
        self.assertContains(owner_detail, '<option value="" selected>请选择现场检查结果</option>', html=True)
        self.assertContains(owner_detail, reverse("fault:report", args=(self.lab.pk,)))
        self.assertContains(self.leader_client.get(manage), "代结束理由")
        self.assertEqual(self.outside_client.get(mine).status_code, 404)
        self.assertEqual(self.owner_client.get(manage).status_code, 403)
        finish = reverse("usage:finish", args=(self.lab.pk, usage.pk))
        response = self._post(self.owner_client, finish, confirmed_stopped="on")
        self.assertContains(response, "请先检查并选择结束时的设备状态", status_code=400)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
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
