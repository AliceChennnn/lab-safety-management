from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput
from common.models import SystemWriteLock
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from workflows.org import edit_lab_description


class LabDescriptionMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Lab, LabMembership, AuditLog)
        self.leader = User.objects.create_user(username="leader")
        self.member = User.objects.create_user(username="member")
        self.outsider = User.objects.create_user(username="outsider")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Local", description="Original", created_by=self.leader)
        self.membership = LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        LabMembership.objects.create(user=self.member, lab=self.lab)
        remote = Lab.objects.create(name="Remote", created_by=self.outsider)
        LabMembership.objects.create(user=self.outsider, lab=remote, role="LEADER")
        self.home = reverse("org:lab_home", args=[self.lab.pk])
        self.url = reverse("org:edit_lab_description", args=[self.lab.pk])
        self.events = AuditLog.objects.filter(action=Action.LAB_DESCRIPTION_EDITED)

    def login(self, user):
        client = Client(enforce_csrf_checks=True)
        password = uuid4().hex
        user.set_password(password)
        user.save(update_fields=["password"])
        path = "/platform/login/" if user.account_type == User.AccountType.ADMIN else "/login/"
        client.get(path)
        response = client.post(path, {"username": user.username, "password": password,
                                      "csrfmiddlewaretoken": client.cookies[settings.CSRF_COOKIE_NAME].value})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return client

    def post(self, client, description="Updated", **extra):
        return client.post(self.url, {"description": description, **extra,
                                      "csrfmiddlewaretoken": client.cookies[settings.CSRF_COOKIE_NAME].value})

    def assert_original(self):
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.description, "Original")
        self.assertFalse(self.events.filter(result=Result.SUCCESS).exists())

    def context(self, client):
        return RequestContext(self.leader.pk, client.cookies[settings.SESSION_COOKIE_NAME].value,
                              uuid4().hex, "127.0.0.1")

    def test_edit_display_save_cancel_and_audit(self):
        client = self.login(self.leader)
        self.assertContains(client.get(self.home), self.url)
        response = client.get(self.url)
        self.assertContains(response, "Original")
        self.assertContains(response, f'href="{self.home}"')
        self.assertEqual(response.context["form"].initial, {"description": "Original"})
        client.get(self.home)  # Cancel link
        self.assert_original()
        self.assertFalse(self.events.exists())
        value = "  New <script>probe</script>\nsecond line  "
        response = self.post(client, value)
        self.assertRedirects(response, self.home, fetch_redirect_response=False)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.description, value)
        row = self.events.get()
        self.assertEqual((row.actor_id, row.actor_role, row.scope, row.lab_id),
                         (self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk))
        self.assertEqual((row.target_type, row.target_id, row.result), ("LAB", self.lab.pk, Result.SUCCESS))
        self.assertIsNone(row.before_data)
        self.assertEqual(row.after_data, {"changed_fields": ["description"]})
        self.assertEqual(row.detail, "")
        home = client.get(self.home)
        self.assertContains(home, "实验室简介已保存。")
        self.assertContains(home, "&lt;script&gt;probe&lt;/script&gt;<br>second line")
        self.assertNotContains(home, "<script>probe")
        member = self.login(self.member)
        home = member.get(self.home)
        self.assertNotContains(home, self.url)
        self.assertContains(home, "New &lt;script&gt;probe&lt;/script&gt;")
        outsider = self.login(self.outsider)
        for path in ("/labs/", self.home + "overview/"):
            response = outsider.get(path)
            self.assertContains(response, "New &lt;script&gt;probe&lt;/script&gt;")
            self.assertNotContains(response, self.url)

    def test_input_validation_and_whitelist(self):
        client = self.login(self.leader)
        for value in ("x" * 2001, "\x00"):
            response = self.post(client, value)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.context["form"]["description"].value(), value)
            self.assertTrue(response.context["form"].errors)
            self.assert_original()
        self.assertEqual(self.post(client, name="Hacked", status="ARCHIVED", created_by=self.member.pk).status_code, 400)
        self.assert_original()
        self.assertEqual((self.lab.name, self.lab.status, self.lab.created_by_id),
                         ("Local", "ACTIVE", self.leader.pk))
        for value in (" " * 2000, ""):
            self.assertRedirects(self.post(client, value), self.home, fetch_redirect_response=False)
            self.lab.refresh_from_db()
            self.assertEqual(self.lab.description, value)

    def test_idempotent_save_updates_only_actual_changes(self):
        client = self.login(self.leader)
        updates = []

        def observe(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith("UPDATE") and f"`{Lab._meta.db_table}`" in sql:
                updates.append(sql)
            return execute(sql, params, many, context)

        for value, count in (("Original", 0), ("Updated", 1), ("Updated", 1),
                             ("Updated", 1), ("Original", 2)):
            with self.subTest(value=value, count=count), connection.execute_wrapper(observe):
                self.assertRedirects(self.post(client, value), self.home, fetch_redirect_response=False)
                self.lab.refresh_from_db()
                self.assertEqual(self.lab.description, value)
                self.assertEqual(len(updates), count)
                self.assertEqual(self.events.filter(result=Result.SUCCESS).count(), count)
        self.assertEqual(list(self.events.values_list("after_data", flat=True)),
                         [{"changed_fields": ["description"]}] * 2)

    def test_whitespace_changes_are_exact(self):
        client = self.login(self.leader)
        for count, value in enumerate(("Original ", "Original \n", "Original\n"), start=1):
            self.assertRedirects(self.post(client, value), self.home, fetch_redirect_response=False)
            self.lab.refresh_from_db()
            self.assertEqual(self.lab.description, value)
            self.assertEqual(self.events.filter(result=Result.SUCCESS).count(), count)

    def test_unauthenticated_and_csrf(self):
        client = self.login(self.leader)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        anonymous = Client(enforce_csrf_checks=True)
        anonymous.cookies[settings.CSRF_COOKIE_NAME] = token
        self.assertRedirects(anonymous.get(self.url), "/login/", fetch_redirect_response=False)
        self.assertRedirects(self.post(anonymous), "/login/", fetch_redirect_response=False)
        for data in ({"description": "new"}, {"description": "new", "csrfmiddlewaretoken": "invalid"}):
            self.assertEqual(client.post(self.url, data).status_code, 403)
        self.assert_original()

    def test_role_and_cross_lab_denials(self):
        for user, status in ((self.member, 403), (self.outsider, 404), (self.admin, 403)):
            with self.subTest(user=user.username):
                client = self.login(user)
                self.assertEqual(client.get(self.url).status_code, status)
                self.assertEqual(self.post(client).status_code, status)
                self.assertEqual(self.post(client, "Original").status_code, status)
                self.assert_original()

    def test_archive_after_get(self):
        client = self.login(self.leader)
        self.assertEqual(client.get(self.url).status_code, 200)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        self.assertEqual(client.get(self.url).status_code, 404)
        self.assertEqual(self.post(client).status_code, 404)
        self.assert_original()

    def test_demotion_after_get(self):
        client = self.login(self.leader)
        self.assertEqual(client.get(self.url).status_code, 200)
        LabMembership.objects.filter(pk=self.membership.pk).update(role="MEMBER")
        self.assertEqual(self.post(client).status_code, 403)
        self.assertEqual(self.post(client, "Original").status_code, 403)
        self.assert_original()

    def test_ended_membership_after_get(self):
        client = self.login(self.leader)
        self.assertEqual(client.get(self.url).status_code, 200)
        for reason in ("LEFT", "REMOVED"):
            LabMembership.objects.filter(pk=self.membership.pk).update(
                status="ENDED", active_marker=None, ended_at=timezone.now(), end_reason=reason,
            )
            self.assertEqual(self.post(client).status_code, 404)
            self.assert_original()

    def test_disabled_account_after_get(self):
        client = self.login(self.leader)
        self.assertEqual(client.get(self.url).status_code, 200)
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        self.assertRedirects(self.post(client), "/login/", fetch_redirect_response=False)
        self.assert_original()

    def test_workflow_revalidates_after_global_lock_wait(self):
        client = self.login(self.leader)
        ctx = self.context(client)
        waiting = Event()

        def observe(execute, sql, params, many, context):
            if SystemWriteLock._meta.db_table in sql and "FOR UPDATE" in sql.upper():
                waiting.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.execute_wrapper(observe):
                    edit_lab_description(request_ctx=ctx, lab_id=self.lab.pk, description="Original")
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                SystemWriteLock.objects.select_for_update().get(pk=1)
                pending = pool.submit(submit)
                self.assertTrue(waiting.wait(10))
                LabMembership.objects.filter(pk=self.membership.pk).update(role="MEMBER")
            with self.assertRaises(AccessDenied):
                pending.result(timeout=10)
        self.assert_original()
        row = self.events.get()
        self.assertEqual((row.result, row.scope, row.target_id), (Result.DENIED, Scope.PLATFORM, None))

    def test_service_input_type_and_audit_rollback(self):
        client = self.login(self.leader)
        ctx = self.context(client)
        for value in (None, 123, "x" * 2001, "\x00"):
            with self.assertRaises(InvalidInput):
                edit_lab_description(request_ctx=ctx, lab_id=self.lab.pk, description=value)
            self.assert_original()
        with patch("workflows.org.audit.record_event", return_value=None):
            self.assertEqual(self.post(client).status_code, 503)
        self.assert_original()
        self.assertEqual(self.events.filter(result=Result.FAILED).count(), 1)
