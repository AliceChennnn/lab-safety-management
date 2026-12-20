from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from common.exceptions import ServiceUnavailable
from notice.models import Announcement, Notification
from org.models import LabMembership
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageAnomaly
from workflows.test_fault_mysql import _FaultFixtures


class ConfirmationResultMySQLTests(_FaultFixtures):
    def open_form(self):
        report = self.report().report
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.login(self.leader.user).session_key
        detail_url = reverse("fault:detail", args=(self.lab.pk, report.pk))
        self.handle_url = reverse("fault:handle", args=(self.lab.pk, report.pk)) + "?show_result=1"
        self.assertContains(self.client.get(detail_url), self.handle_url)
        return report

    def confirm(self):
        return self.client.post(self.handle_url, {"decision": "confirm", "note": "private bench notes"})

    def test_leader_follows_live_usage_and_can_reopen_after_recording_actual_stop(self):
        usage = self.make_active_usage(self.member)
        report = self.open_form()
        self.assertEqual(self.confirm().status_code, 200)
        detail = reverse("fault:detail", args=(self.lab.pk, report.pk))
        usage_url = reverse("usage:manage_detail", args=(self.lab.pk, usage.pk))
        page = self.client.get(detail)
        self.assertContains(page, f'href="{usage_url}">查看这次使用')
        self.assertContains(page, 'value="repair"')
        self.assertNotContains(page, 'value="repair_and_reopen"')
        self.assertNotContains(page, 'value="scrap"')
        reporter = Client()
        reporter.cookies[settings.SESSION_COOKIE_NAME] = self.ctx.session_key
        self.assertNotContains(reporter.get(detail), usage_url)

        fields = {"decision": "repair_and_reopen", "note": "已核对维修记录"}
        rejected = self.client.post(self.handle_url, fields)
        self.assertContains(rejected, f'href="{usage_url}"', status_code=409)
        self.assertContains(rejected, fields["note"], status_code=409)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertEqual(self.client.get(usage_url).status_code, 200)
        stopped = self.client.post(reverse("usage:manage_finish", args=(self.lab.pk, usage.pk)), {
            "confirmed_stopped": "on", "condition": "FAULT", "reason": "现场已安全停机",
        })
        self.assertEqual(stopped.status_code, 302)
        self.assertContains(self.client.get(detail), 'value="repair_and_reopen"')
        self.assertEqual(self.client.post(self.handle_url, fields).status_code, 302)
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)

    def test_unknown_occupation_never_links_a_guessed_usage_or_allows_reopen(self):
        usage = self.make_active_usage(self.member)
        report = self.open_form()
        self.assertEqual(self.confirm().status_code, 200)
        ActiveUsage.objects.filter(usage=usage).delete()
        url = reverse("fault:detail", args=(self.lab.pk, report.pk))
        page = self.client.get(url)
        self.assertContains(page, "暂无法确认实际占用")
        self.assertNotContains(page, reverse("usage:manage_detail", args=(self.lab.pk, usage.pk)))
        self.assertNotContains(page, 'value="repair_and_reopen"')
        rejected = self.client.post(self.handle_url, {"decision": "repair_and_reopen", "note": "待核对"})
        self.assertContains(rejected, "暂无法确认实际占用", status_code=409)
        self.equipment.refresh_from_db()
        self.assertFalse(self.equipment.booking_open)

    def test_stale_marker_points_to_read_only_verification_after_rejected_post(self):
        usage = self.make_active_usage(self.member)
        self.open_form()
        self.assertEqual(self.confirm().status_code, 200)
        usage.ended_at = timezone.now()
        usage.save(update_fields=["ended_at"])
        response = self.client.post(self.handle_url, {"decision": "repair_and_reopen", "note": "待核实"})
        self.assertContains(response, "本次操作未提交", status_code=503)
        self.assertContains(response, reverse("usage:manage_list", args=(self.lab.pk,)), status_code=503)
        self.assertNotContains(response, reverse("usage:manage_detail", args=(self.lab.pk, usage.pk)), status_code=503)
        self.assertNotContains(response, "<form", status_code=503)

    def test_confirmation_reports_only_its_own_effects_after_expiry(self):
        active = self.make_active_usage(self.member)
        window = self.make_reservation(self.member, Reservation.Status.APPROVED)
        pending = self.make_reservation(self.member, Reservation.Status.PENDING)
        future = timezone.now() + timedelta(hours=2)
        Reservation.objects.filter(pk=pending.pk).update(
            start_at=future, end_at=future + timedelta(hours=1), effective_end_at=future + timedelta(hours=1),
        )
        expired = self.make_reservation(self.member, Reservation.Status.PENDING)
        report = self.open_form()
        anomaly_ids = list(UsageAnomaly.objects.filter(usage=active).values_list("pk", flat=True))
        result = self.confirm()
        self.assertContains(result, "故障已确认")
        self.assertContains(result, "预约保持关闭")
        self.assertContains(result, "取消了 2 条未执行预约，已写入 2 条预约取消站内通知")
        self.assertContains(result, "确认时设备仍有实际占用")
        self.assertContains(result, "故障确认已记入审计")
        announcement = Announcement.objects.get(event_key=f"fault:{report.pk}:1:fault_confirmed")
        self.assertContains(result, f"实验室系统公告 #{announcement.pk} 已发布")
        self.assertNotContains(result, "private bench notes")
        self.assertNotContains(result, "Excess noise")
        self.assertTrue(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="SUCCESS",
                                               target_id=report.pk, actor=self.leader.user).exists())
        self.assertCountEqual(Notification.objects.filter(event_type="RESERVATION_CANCELLED_BY_FAULT")
                              .values_list("target_id", flat=True), [window.pk, pending.pk])
        self.assertTrue(ActiveUsage.objects.filter(usage=active).exists())
        self.assertCountEqual(UsageAnomaly.objects.filter(usage=active).values_list("pk", flat=True), anomaly_ids)
        expired.refresh_from_db()
        self.assertEqual(expired.status, "EXPIRED")
        self.assertNotContains(self.confirm(), "故障已确认", status_code=409)

    def test_confirmation_without_cancellations_or_occupation(self):
        self.open_form()
        result = self.confirm()
        self.assertContains(result, "取消了 0 条未执行预约，已写入 0 条预约取消站内通知")
        self.assertContains(result, "确认时未登记实际占用")
        self.assertFalse(Notification.objects.filter(event_type="RESERVATION_CANCELLED_BY_FAULT").exists())

    def test_failure_in_required_announcement_never_shows_a_committed_result(self):
        booking = self.make_reservation(self.member, Reservation.Status.APPROVED)
        report = self.open_form()
        with patch("workflows.fault_lifecycle.publish_system_announcement", side_effect=ServiceUnavailable()):
            result = self.confirm()
        self.assertNotContains(result, "故障已确认", status_code=503)
        self.assertContains(result, reverse("fault:detail", args=(self.lab.pk, report.pk)), status_code=503)
        report.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual((report.status, booking.status), ("REPORTED", "APPROVED"))
        self.assertFalse(Notification.objects.filter(event_type="RESERVATION_CANCELLED_BY_FAULT").exists())
        self.assertFalse(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="SUCCESS").exists())

    def test_loss_of_local_role_after_opening_form_hides_confirmation_results(self):
        report = self.open_form()
        LabMembership.objects.filter(pk=self.leader.pk).update(role=LabMembership.Role.MEMBER)
        result = self.confirm()
        self.assertNotContains(result, "故障已确认", status_code=403)
        report.refresh_from_db()
        self.assertEqual(report.status, "REPORTED")
