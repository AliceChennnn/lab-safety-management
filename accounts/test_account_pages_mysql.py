from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from leave.models import LeaveRequest
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord


class AccountManagementPageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.admin_client = self.login("b01-page-admin", admin=True)
        self.member, self.member_client = self.login("b01-page-member")

    def login(self, username, admin=False):
        password = "B01-Page-2026!"
        user = User.objects.create_user(
            username=username,
            password=password,
            account_type=User.AccountType.ADMIN if admin else User.AccountType.BUSINESS,
        )
        client = Client()
        response = client.post(
            "/platform/login/" if admin else "/login/",
            {"username": username, "password": password},
        )
        self.assertEqual(response.status_code, 302)
        return user, client

    def test_admin_list_filters_and_manages_accounts(self):
        response = self.admin_client.get("/platform/accounts/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.admin.get_username())
        self.assertContains(response, self.member.get_username())
        self.assertContains(response, "当前登录账号，不可自我禁用")

        filtered = self.admin_client.get("/platform/accounts/", {"q": "b01-page-member"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "b01-page-member")
        self.assertNotContains(filtered, "b01-page-admin")

        disabled = self.admin_client.post(f"/platform/accounts/{self.member.pk}/disable/")
        self.assertEqual(disabled.status_code, 302)
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, target_id=self.member.pk, result=Result.SUCCESS,
        ).exists())

        restored = self.admin_client.post(f"/platform/accounts/{self.member.pk}/restore/")
        self.assertEqual(restored.status_code, 302)
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_RESTORED, target_id=self.member.pk, result=Result.SUCCESS,
        ).exists())

    def test_non_admin_cannot_view_or_mutate_accounts(self):
        self.assertEqual(self.member_client.get("/platform/accounts/").status_code, 403)
        response = self.member_client.post(f"/platform/accounts/{self.admin.pk}/disable/?show_result=1")
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "停用成功审计已记录", status_code=403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_disable_receipt_distinguishes_cancelled_expired_and_occupied(self):
        now = timezone.now()
        lab = Lab.objects.create(name="private-lab", created_by=self.member)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        category = EquipmentCategory.objects.create(lab=lab, name="category")
        equipment = Equipment.objects.create(
            lab=lab, category=category, name="private-equipment", asset_code="S09",
        )

        def reservation(status, start):
            end = start + timedelta(hours=1)
            row = Reservation.objects.create(
                membership=membership, equipment=equipment, start_at=start, end_at=end,
                effective_end_at=end, status=status, approval_method="MANUAL",
                lab_name_snapshot=lab.name, equipment_name_snapshot=equipment.name,
            )
            ReservationSlot.objects.create(reservation=row, equipment=equipment, slot_start=start)
            return row

        pending = reservation("PENDING", now + timedelta(hours=2))
        due = reservation("PENDING", now - timedelta(hours=2))
        in_use = reservation("IN_USE", now - timedelta(minutes=15))
        usage = UsageRecord.objects.create(reservation=in_use, started_at=in_use.start_at, start_condition="NORMAL")
        occupancy = ActiveUsage.objects.create(usage=usage, equipment=equipment)

        def leave(status, start):
            end = start + timedelta(hours=1)
            return LeaveRequest.objects.create(
                membership=membership, status=status, start_at=start, end_at=end, effective_end_at=end,
                reason="private-leave", lab_name_snapshot=lab.name, approval_method="MANUAL",
            )

        future_leave = leave("PENDING", now + timedelta(hours=2))
        due_leave = leave("PENDING", now - timedelta(minutes=5))
        approved_leave = leave("APPROVED", now + timedelta(hours=5))
        policy = EquipmentPolicyRequest.objects.create(
            lab=lab, requested_by=self.member, request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY, proposed_changes={}, reason="private-policy",
        )
        disable_url = f"/platform/accounts/{self.member.pk}/disable/?show_result=1"
        confirmation = self.admin_client.get("/platform/accounts/")
        self.assertContains(confirmation, disable_url)
        self.assertContains(confirmation, f"确认禁用 {self.member.username}")
        self.assertContains(confirmation, "实际占用继续保留")

        receipt = self.admin_client.post(disable_url, {"cancelled_reservations": 99})
        self.assertContains(receipt, f"账号 {self.member.username} 已禁用")
        self.assertContains(receipt, "取消的未开始预约：1 条")
        self.assertContains(receipt, "取消的待审请假：1 条")
        self.assertContains(receipt, "失效的待审设备策略申请：1 条")
        self.assertContains(receipt, "本次新增账号停用异常：1 条")
        self.assertContains(receipt, "仍保留的实际占用：1 条")
        self.assertContains(receipt, "账号停用成功审计已记录")
        for private_text in (lab.name, equipment.name, "private-leave", "private-policy"):
            self.assertNotContains(receipt, private_text)
        for row, expected in (
            (pending, "CANCELLED"), (due, "EXPIRED"), (in_use, "IN_USE"),
            (future_leave, "CANCELLED"), (due_leave, "EXPIRED"), (approved_leave, "APPROVED"),
            (policy, "INVALIDATED"),
        ):
            row.refresh_from_db()
            self.assertEqual(row.status, expected)
        self.assertTrue(ActiveUsage.objects.filter(pk=occupancy.pk).exists())
        self.assertRedirects(self.member_client.get("/"), "/login/", fetch_redirect_response=False)
        self.assertEqual(Notification.objects.filter(
            event_type="ACCOUNT_DISABLED", recipient=self.member, target_type="USER", target_id=self.member.pk,
        ).count(), 1)

        repeated = self.admin_client.post(disable_url)
        self.assertNotContains(repeated, "账号停用成功审计已记录", status_code=409)
        self.assertEqual(self.admin_client.post(f"/platform/accounts/{self.member.pk}/restore/").status_code, 302)
        self.assertRedirects(self.member_client.get("/"), "/login/", fetch_redirect_response=False)
        second_occurrence = self.admin_client.post(disable_url)
        self.assertContains(second_occurrence, "本次新增账号停用异常：0 条")
        self.assertContains(second_occurrence, "仍保留的实际占用：1 条")

    def test_disable_notice_failure_does_not_render_success_receipt(self):
        old_version = self.member.session_version
        with patch("workflows.accounts.notice.create_notification", side_effect=DatabaseError("test")):
            failed = self.admin_client.post(f"/platform/accounts/{self.member.pk}/disable/?show_result=1")
        self.assertNotContains(failed, "账号停用成功审计已记录", status_code=503)
        self.assertContains(failed, "本次业务更改已回滚", status_code=503)
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(self.member.session_version, old_version)
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, target_id=self.member.pk, result=Result.SUCCESS,
        ).exists())

    def test_self_disable_denied_and_no_success_audit(self):
        response = self.admin_client.post(f"/platform/accounts/{self.admin.pk}/disable/")
        self.assertEqual(response.status_code, 409)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, target_id=self.admin.pk, result=Result.SUCCESS,
        ).exists())
