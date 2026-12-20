from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.enums import ActorRole, Scope
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.selectors import get_lab_overview, list_my_labs
from tests.mysql import BusinessMySQLTestCase


class LabPageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Lab, LabMembership, AuditLog)
        self.client = Client(enforce_csrf_checks=True)
        self.user = User.objects.create_user(username="reader")
        self.owner = User.objects.create_user(username="private-owner")
        self.lab = Lab.objects.create(name="<Local>", description="<script>private-test</script>",
                                      created_by=self.owner)
        self.other = Lab.objects.create(name="Remote", created_by=self.owner)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        LabMembership.objects.create(user=self.owner, lab=self.other, role="LEADER")
        self.home = f"/labs/{self.lab.pk}/"
        self.overview = self.home + "overview/"
        self.paths = ("/me/labs/", "/labs/", self.overview, self.home)
        self.denials = AuditLog.objects.filter(action=Action.PROTECTED_ACCESS)

    def login(self, admin=False):
        secret = uuid4().hex
        if admin:
            self.user.account_type = User.AccountType.ADMIN
        self.user.set_password(secret)
        self.user.save()
        path = "/platform/login/" if admin else "/login/"
        self.client.get(path)
        response = self.client.post(path, {
            "username": self.user.username, "password": secret,
            "csrfmiddlewaretoken": self.client.cookies[settings.CSRF_COOKIE_NAME].value,
        })
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.key = self.client.cookies[settings.SESSION_COOKIE_NAME].value

    def session(self):
        return Session.objects.values("session_data", "expire_date").get(pk=self.key)

    def assert_denial(self, role):
        row = self.denials.get()
        anonymous = role == ActorRole.ANONYMOUS
        self.assertEqual((row.result, row.scope, row.actor_role), (Result.DENIED, Scope.PLATFORM, role))
        self.assertEqual(row.actor_id, None if anonymous else self.user.pk)
        self.assertEqual(row.reason_code, "AUTH_REQUIRED" if anonymous else "PERMISSION_DENIED")
        self.assertEqual((row.lab_id, row.target_type, row.target_id), (None, "", None))

    def test_foreground_get_refreshes_only_session(self):
        self.login()
        models = (Lab, LabMembership, LabCreationRequest, LabJoinRequest, AuditLog)

        def snapshot():
            return [list(model.objects.order_by("pk").values()) for model in models]

        before = snapshot()
        for path in self.paths:
            previous = self.session()
            response = self.client.get(path)
            self.assertContains(response, "&lt;Local&gt;")
            self.assertNotContains(response, "<script>private-test")
            self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertGreater(self.session()["expire_date"], previous["expire_date"])
        self.assertEqual(snapshot(), before)

    def test_head_and_polling_do_not_refresh(self):
        self.login()
        before = self.session()
        for path in self.paths:
            self.assertEqual(self.client.head(path).status_code, 200)
            self.assertEqual(self.client.get(path, HTTP_SEC_FETCH_MODE="cors").status_code, 200)
        self.assertEqual(self.session(), before)
        self.assertFalse(self.denials.exists())

    def test_local_roles_and_navigation(self):
        self.login()
        LabMembership.objects.create(user=self.user, lab=self.other, role="LEADER")
        self.assertContains(self.client.get("/"), "/me/labs/")
        rows = list_my_labs(user_id=self.user.pk)
        self.assertEqual({r["lab_id"]: r["role"] for r in rows},
                         {self.lab.pk: "MEMBER", self.other.pk: "LEADER"})
        self.assertContains(self.client.get(self.home), "普通成员")
        self.assertContains(self.client.get(f"/labs/{self.other.pk}/"), "负责人")

    def test_navigation_tracks_role_loss_and_ended_memberships(self):
        self.login()
        other = LabMembership.objects.create(user=self.user, lab=self.other, role="LEADER")
        leader_url = f"/?lab_id={self.other.pk}"
        queue = f"/labs/{self.other.pk}/join-requests/"
        self.assertContains(self.client.get(leader_url), queue)
        self.assertNotContains(self.client.get(self.home + f"?lab_id={self.other.pk}"), queue)
        self.assertContains(self.client.get(leader_url), queue)
        LabMembership.objects.filter(pk=other.pk).update(role="MEMBER")
        self.assertNotContains(self.client.get(leader_url), queue)
        self.assertContains(self.client.get(leader_url), "我的当前使用")
        self.assertEqual(self.client.get(queue).status_code, 403)
        for row, reason in ((self.member, "LEFT"), (other, "REMOVED")):
            LabMembership.objects.filter(pk=row.pk).update(
                status="ENDED", active_marker=None, ended_at=timezone.now(), end_reason=reason,
            )
            self.assertNotContains(self.client.get(f"/?lab_id={row.lab_id}"), "实验室事务")
            self.assertContains(self.client.get(f"/?lab_id={row.lab_id}"), "我的当前使用")
            self.assertEqual(self.client.get(f"/labs/{row.lab_id}/").status_code, 404)
        self.assertNotContains(self.client.get("/"), "lab-switch")

    def test_archived_lab_cannot_be_selected_on_global_page(self):
        self.login()
        url = f"/?lab_id={self.lab.pk}"
        self.assertContains(self.client.get(url), "实验室事务")
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        response = self.client.get(url)
        self.assertNotContains(response, "实验室事务")
        self.assertContains(response, "我的当前使用")
        self.assertNotContains(response, "&lt;Local&gt;")

    def test_public_projection_and_cross_lab_denial(self):
        self.login()
        path = f"/labs/{self.other.pk}/"
        self.assertEqual(get_lab_overview(user_id=self.user.pk, lab_id=self.other.pk),
                         dict(id=self.other.pk, name="Remote", description="", is_member=False))
        response = self.client.get(path + "overview/")
        self.assertContains(response, "Remote")
        self.assertNotContains(response, self.owner.username)
        self.assertNotContains(response, "进入实验室")
        self.assertNotContains(response, "负责人")
        self.assertNotContains(self.client.get("/me/labs/"), "Remote")
        before = self.session()
        denied = self.client.get(path)
        missing = self.client.get("/labs/0/")
        self.assertEqual((denied.status_code, missing.status_code), (404, 404))
        self.assertEqual(denied.content, missing.content)
        self.assertEqual(self.session(), before)
        self.assert_denial(ActorRole.BUSINESS_USER)

    def test_archived_and_missing_are_not_denials(self):
        self.login()
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        for path in self.paths[:2]:
            self.assertNotContains(self.client.get(path), "&lt;Local&gt;")
        before = self.session()
        for path in (self.home, self.overview, f"/labs/{2**63}/", "/labs/0/overview/"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertFalse(self.denials.exists())
        self.assertEqual(self.session(), before)

    def test_admin_even_with_membership_is_denied(self):
        self.login(admin=True)
        self.assertNotContains(self.client.get("/"), "/me/labs/")
        before = self.session()
        for index, path in enumerate(self.paths, 1):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.denials.count(), index)
            if index == 1:
                self.assert_denial(ActorRole.PLATFORM_ADMIN)
        self.assertEqual(self.session(), before)

    def test_invalid_session_redirect_does_not_replace_cookie(self):
        self.login()
        before = self.session()
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        response = self.client.get(self.home)
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertEqual(self.session(), before)
        self.assert_denial(ActorRole.ANONYMOUS)

    def test_membership_ended_while_entering_user_lock(self):
        self.login()
        before = self.session()
        locking = Event()

        def observe(execute, sql, params, many, context):
            if User._meta.db_table in sql and "FOR UPDATE" in sql.upper():
                locking.set()
            return execute(sql, params, many, context)

        def read():
            try:
                with connection.execute_wrapper(observe):
                    return self.client.get(self.home)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                User.objects.select_for_update().get(pk=self.user.pk)
                pending = pool.submit(read)
                self.assertTrue(locking.wait(10))
                LabMembership.objects.filter(pk=self.member.pk).update(
                    status="ENDED", active_marker=None, ended_at=timezone.now(),
                )
            response = pending.result(timeout=10)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.session(), before)
        self.assert_denial(ActorRole.BUSINESS_USER)
        self.assertNotContains(self.client.get("/me/labs/"), "&lt;Local&gt;")
        self.assertNotContains(self.client.get(self.overview), "进入实验室")
