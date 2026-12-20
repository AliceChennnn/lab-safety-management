from unittest.mock import patch

from django.conf import settings
from django.test import Client
from django.urls import reverse

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import ServiceUnavailable
from equipment.models import Equipment
from notice.models import Notification
from notice.services import NotificationContractError
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows.test_fault_mysql import _FaultFixtures

from .models import FaultReport


class FirstReportResultsMySQLTests(_FaultFixtures):
    def client_for(self, ctx):
        client = Client()
        client.cookies[settings.SESSION_COOKIE_NAME] = ctx.session_key
        return client

    def result_url(self, name, *ids):
        return reverse(name, args=[self.lab.pk, *ids]) + "?show_result=1"

    def post_report(self, ctx, description="private vibration detail"):
        return self.client_for(ctx).post(self.result_url("fault:report"), {
            "equipment_id": self.equipment.pk, "description": description, "occurrence_stage": "DURING",
        })

    def test_first_report_and_duplicate_keep_anonymous_occupation_and_original_deliveries(self):
        usage = self.make_active_usage(self.member)
        response = self.post_report(self.ctx)
        self.assertContains(response, "已暂停接受新预约")
        self.assertContains(response, "继续使用授权已终止")
        self.assertContains(response, "实际占用仍保留")
        self.assertContains(response, "本次新增设备故障使用异常")
        self.assertContains(response, "已写入实验室负责人的首报站内通知")
        self.assertContains(response, "已写入使用异常站内通知")
        self.assertContains(response, "已记录故障首报审计")
        self.assertNotContains(response, "private vibration detail")
        self.assertNotContains(response, "<form")
        report = FaultReport.objects.get()
        detail = reverse("fault:detail", args=[self.lab.pk, report.pk])
        self.assertContains(response, detail)
        usage.refresh_from_db()
        self.assertIsNotNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="EQUIPMENT_FAULT").exists())
        self.assertEqual(Notification.objects.filter(read_at__isnull=True).count(), 3)

        viewer = self.make_member("other-reporter", "MEMBER")
        repeat = self.post_report(self.login(viewer.user), "a different observation")
        self.assertContains(repeat, "本次沿用原记录")
        self.assertContains(repeat, "未追加或发送新的故障描述")
        self.assertContains(repeat, "未向负责人发送新的故障通知")
        self.assertContains(repeat, "当面告知值守人员")
        self.assertContains(repeat, reverse("fault:device_status", args=[self.lab.pk, self.equipment.pk]))
        for private in (detail, "private vibration detail", "a different observation", "已记录故障首报审计", "使用异常站内通知"):
            self.assertNotContains(repeat, private)
        report.refresh_from_db()
        self.assertEqual(report.description, "private vibration detail")
        self.assertEqual(FaultReport.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action=Action.FAULT_REPORTED, result=Result.SUCCESS).count(), 1)
        self.assertEqual(Notification.objects.count(), 3)

    def test_reporting_another_persons_usage_hides_whether_the_owner_is_the_sole_leader(self):
        other = self.make_member("other-user", "MEMBER")
        self.make_active_usage(other)
        member_response = self.post_report(self.ctx)
        self.assertEqual(member_response.status_code, 200)
        member_facts = member_response.context["result_facts"]
        self.assertEqual(Notification.objects.filter(event_type__startswith="USAGE_ANOMALY_").count(), 2)

        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.equipment.category, name="Second microscope", asset_code="F-02",
        )
        other_usage = self.make_active_usage(self.leader)
        leader_response = self.post_report(self.ctx)
        self.assertEqual(leader_response.status_code, 200)
        self.assertEqual(Notification.objects.filter(
            target_type="USAGE_RECORD", target_id=other_usage.pk, event_type__startswith="USAGE_ANOMALY_",
        ).count(), 1)
        self.assertEqual(leader_response.context["result_facts"], member_facts)
        for number in ("1 条", "2 条"):
            self.assertNotContains(member_response, number)
            self.assertNotContains(leader_response, number)

    def test_empty_audience_and_previously_closed_booking(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=False)
        User.objects.filter(pk=self.leader.user_id).update(is_active=False)
        response = self.post_report(self.ctx)
        self.assertContains(response, "预约入口此前已关闭")
        self.assertContains(response, "首报时未查到实际占用标记")
        self.assertNotContains(response, "已写入实验室负责人的首报站内通知")
        self.assertContains(response, "按现场规程联系值守人员")
        self.assertNotContains(response, "本次新增设备故障使用异常")
        self.assertFalse(Notification.objects.exists())

    def test_existing_usage_anomaly_is_not_counted_as_new(self):
        usage = self.make_active_usage(self.member)
        UsageAnomaly.objects.create(usage=usage, anomaly_type="EQUIPMENT_FAULT", occurred_at=usage.started_at)
        response = self.post_report(self.ctx)
        self.assertContains(response, "已有设备故障异常记录")
        self.assertNotContains(response, "已写入使用异常站内通知")
        self.assertNotContains(response, "已写入异常审计")
        self.assertFalse(AuditLog.objects.filter(action=Action.USAGE_ANOMALY_MARKED).exists())

    def test_before_use_report_keeps_approved_booking_without_starting(self):
        booking = self.make_reservation(self.member, Reservation.Status.APPROVED)
        url = self.result_url("usage:start", booking.pk)
        client = self.client_for(self.ctx)
        self.assertContains(client.get(reverse("usage:start", args=[self.lab.pk, booking.pk])), url)
        response = client.post(url, {"fault_found": "on", "fault_description": "private observation"})
        self.assertContains(response, "本次检查未开始使用设备")
        self.assertContains(response, reverse("reservation:my_detail", args=[self.lab.pk, booking.pk]))
        self.assertEqual(FaultReport.objects.get().occurrence_stage, "BEFORE")
        notice_count = Notification.objects.count()
        repeat = client.post(reverse("usage:start", args=[self.lab.pk, booking.pk]), {
            "fault_found": "on", "fault_description": "changed before use",
        }, follow=True)
        self.assertContains(repeat, "未追加或发送新的故障描述")
        self.assertNotContains(repeat, "changed before use")
        self.assertEqual(Notification.objects.count(), notice_count)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reservation.Status.APPROVED)
        self.assertFalse(UsageRecord.objects.exists())

    def test_delegated_stop_releases_occupancy_after_first_report(self):
        usage = self.make_active_usage(self.member)
        url = self.result_url("usage:manage_finish", usage.pk)
        client = self.client_for(self.login(self.leader.user))
        self.assertContains(client.get(reverse("usage:manage_detail", args=[self.lab.pk, usage.pk])), url)
        response = client.post(url, {"confirmed_stopped": "on", "condition": "FAULT",
                                     "fault_description": "private stop description", "reason": "private reason"})
        self.assertContains(response, "本次新增设备故障使用异常")
        self.assertContains(response, "该次使用已结束，实际占用已释放")
        self.assertNotContains(response, "实际占用仍保留")
        self.assertNotContains(response, "private")
        report = FaultReport.objects.get()
        self.assertEqual((report.occurrence_stage, report.usage_id), ("AFTER", usage.pk))
        usage.refresh_from_db()
        self.assertEqual(usage.end_method, UsageRecord.EndMethod.LEADER)
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())

    def test_owner_can_end_with_an_existing_fault_without_another_first_report(self):
        usage = self.make_active_usage(self.member)
        self.report()
        count = Notification.objects.count()
        response = self.client_for(self.ctx).post(self.result_url("usage:finish", usage.pk),
                                                  {"confirmed_stopped": "on", "condition": "FAULT"})
        self.assertContains(response, "本次沿用原记录")
        self.assertContains(response, "实际占用已释放")
        self.assertContains(response, "未向负责人发送新的故障通知")
        self.assertNotContains(response, "已写入实验室负责人的首报站内通知")
        self.assertFalse(ActiveUsage.objects.exists())
        self.assertEqual(Notification.objects.count(), count)

    def test_delegated_finish_redirect_separates_stop_from_unsent_fault_description(self):
        usage = self.make_active_usage(self.member)
        self.report()
        notices = Notification.objects.count()
        client = self.client_for(self.login(self.leader.user))
        response = client.post(reverse("usage:manage_finish", args=[self.lab.pk, usage.pk]), {
            "confirmed_stopped": "on", "condition": "FAULT",
            "fault_description": "new observation at shutdown", "reason": "operator left",
        }, follow=True)
        self.assertContains(response, "使用结束已登记")
        self.assertContains(response, "未追加或发送新的故障描述")
        self.assertContains(response, "直接联系负责人")
        self.assertNotContains(response, "new observation at shutdown")
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertEqual(Notification.objects.count(), notices)

    def test_required_write_failure_returns_no_success_facts(self):
        with patch("workflows.fault.audit.record_event", side_effect=ServiceUnavailable()):
            response = self.post_report(self.ctx)
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, "已记录故障首报审计", status_code=503)
        self.assertFalse(FaultReport.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)

    def test_incomplete_required_notice_shows_verified_rollback(self):
        with patch("workflows.fault.notice.create_notifications", side_effect=NotificationContractError("test")):
            response = self.post_report(self.ctx)
        self.assertContains(response, "本次业务更改已回滚", status_code=500)
        self.assertNotContains(response, "已记录故障首报审计", status_code=500)
        self.assertFalse(FaultReport.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="FAULT_REPORTED", result="SUCCESS").exists())
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)
