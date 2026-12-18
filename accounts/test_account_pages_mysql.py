from django.test import Client

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from tests.mysql import BusinessMySQLTestCase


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
        response = self.member_client.post(f"/platform/accounts/{self.admin.pk}/disable/")
        self.assertEqual(response.status_code, 403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_self_disable_denied_and_no_success_audit(self):
        response = self.admin_client.post(f"/platform/accounts/{self.admin.pk}/disable/")
        self.assertEqual(response.status_code, 409)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, target_id=self.admin.pk, result=Result.SUCCESS,
        ).exists())