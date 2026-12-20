from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import PostCommitError, ServiceUnavailable
from equipment.models import EquipmentPolicyRequest
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Notification
from .services import mark_notification_read

INBOX = "/me/notifications/"


class NotificationPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Notification, Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        self.user, self.reader = self.login("reader")
        self.admin, self.platform = self.login("reviewer", admin=True)

    def login(self, name, admin=False):
        secret = uuid4().hex
        account = User.objects.create_user(username=name, password=secret,
                                           account_type="ADMIN" if admin else "BUSINESS")
        client = Client(enforce_csrf_checks=True)
        url = "/platform/login/" if admin else "/login/"
        client.get(url)
        self.post(client, url, username=name, password=secret)
        return account, client

    def post(self, client, url, *, status=302, **fields):
        fields["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(url, fields)
        self.assertEqual(response.status_code, status)
        return response

    def add(self, recipient, **fields):
        return Notification.objects.create(recipient=recipient, event_key=uuid4().hex, title=recipient.username,
                                           event_type="OTHER", content="<private>", **fields)

    def activity(self):
        return Session.objects.get(pk=self.reader.cookies[settings.SESSION_COOKIE_NAME].value).expire_date

    def test_ownership_csrf_and_first_read(self):
        mine = self.add(self.user)
        other = self.add(self.admin)
        url = f"{INBOX}{mine.pk}/"
        self.assertNotContains(self.platform.get(INBOX), "reader")
        self.assertNotContains(self.platform.get(url), "private", status_code=404)
        self.post(self.platform, url + "read/", status=404)
        self.assertEqual(self.reader.get(f"{INBOX}{other.pk}/").status_code, 404)
        before = self.activity()
        self.assertEqual(self.reader.head(url).status_code, 200)
        self.assertEqual(self.activity(), before)
        response = self.reader.get(url)
        self.assertContains(response, "&lt;private&gt;")
        self.assertIsNone(response.context["target_url"])
        self.assertGreater(self.activity(), before)
        for action in (url + "read/", INBOX + "read-all/"):
            self.assertEqual(self.reader.post(action).status_code, 403)
        before = self.activity()
        wrong = "a" * 32 if self.reader.cookies[settings.CSRF_COOKIE_NAME].value != "a" * 32 else "b" * 32
        self.assertEqual(self.reader.post(url + "read/", {"csrfmiddlewaretoken": wrong}).status_code, 403)
        self.assertEqual(self.activity(), before)
        mine.refresh_from_db()
        self.assertIsNone(mine.read_at)
        before = self.activity()
        response = self.post(self.reader, url + "read/", next="//example.org", notification_id=other.pk)
        self.assertEqual(response.url, url)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertGreater(self.activity(), before)
        mine.refresh_from_db()
        first = mine.read_at
        self.assertIsNotNone(first)
        self.post(self.reader, url + "read/")
        mine.refresh_from_db()
        self.assertEqual(mine.read_at, first)
        other.refresh_from_db()
        self.assertIsNone(other.read_at)

    def test_filter_pagination_and_mark_all(self):
        now = timezone.now()
        rows = [self.add(self.user, created_at=now) for _ in range(21)]
        read = self.add(self.user, read_at=now)
        other = self.add(self.admin)
        for path in ("/", "/me/labs/", INBOX):
            self.assertContains(self.reader.get(path), 'title="未读通知">21</span>', count=1)
        page = self.reader.get(INBOX + "?unread=1&page=2")
        self.assertEqual([r["id"] for r in page.context["page_obj"]], [rows[0].pk])
        response = self.post(self.reader, INBOX + "read-all/", user_id=self.admin.pk)
        self.assertEqual(response.url, INBOX)
        self.assertContains(self.reader.get(INBOX + "?unread=1"), "暂无未读通知")
        self.assertNotContains(self.reader.get("/"), "unread-badge")
        read.refresh_from_db()
        self.assertEqual(read.read_at, now)
        other.refresh_from_db()
        self.assertIsNone(other.read_at)
        self.assertContains(self.platform.get("/"), 'title="未读通知">1</span>')
        self.post(self.platform, INBOX + "read-all/")
        self.assertNotContains(self.platform.get(INBOX), "unread-badge")

    def target(self, client, recipient, event, pk, expected):
        row = Notification.objects.get(recipient=recipient, event_type=event, target_id=pk)
        url = f"{INBOX}{row.pk}/"
        labels = {
            "LAB_CREATION_REQUEST": "查看创建申请", "LAB_JOIN_REQUEST": "查看加入申请",
            "EQUIPMENT_POLICY_REQUEST": "查看策略申请",
        }
        self.assertContains(client.get(url), f'href="{expected}">{labels[row.target_type]}')
        self.assertEqual(client.get(expected).status_code, 200)
        return url

    def test_creation_targets_and_pending_badge(self):
        for action, event in (("reject", "LAB_CREATION_REJECTED"), ("approve", "LAB_CREATION_APPROVED")):
            response = self.post(self.reader, "/me/lab-creation-requests/new/", proposed_name=action)
            item = LabCreationRequest.objects.get(applicant=self.user, proposed_name=action)
            review = f"/platform/lab-creation-requests/{item.pk}/"
            self.target(self.platform, self.admin, "LAB_CREATION_SUBMITTED", item.pk, review)
            self.assertContains(self.platform.get(INBOX), 'title="待审批">1</span>')
            self.post(self.platform, review + action + "/", review_reason="reason")
            self.target(self.reader, self.user, event, item.pk, response.url)
        self.assertNotContains(self.platform.get(INBOX), 'title="待审批"')
        self.assertContains(self.platform.get(INBOX), 'title="未读通知">2</span>')

    def test_join_targets_then_loss_of_authority(self):
        owner, leader = self.login("owner")
        lab = Lab.objects.create(name="Local", created_by=owner)
        role = LabMembership.objects.create(user=owner, lab=lab, role="LEADER")
        for action, event in (("reject", "LAB_JOIN_REJECTED"), ("approve", "LAB_JOIN_APPROVED")):
            response = self.post(self.reader, f"/labs/{lab.pk}/join/")
            item = LabJoinRequest.objects.get(lab=lab, applicant=self.user, status="PENDING")
            review = f"/labs/{lab.pk}/join-requests/{item.pk}/"
            url = self.target(leader, owner, "LAB_JOIN_SUBMITTED", item.pk, review)
            self.post(leader, review + action + "/", review_reason="reason")
            self.target(self.reader, self.user, event, item.pk, response.url)
        # 另一实验室的真实负责人也不能凭错配的通知进入该申请。
        other = Lab.objects.create(name="Other", created_by=owner)
        LabMembership.objects.create(user=owner, lab=other, role="LEADER")
        mismatched = Notification.objects.create(
            recipient=owner, lab=other, event_key=uuid4().hex, event_type="LAB_JOIN_SUBMITTED",
            target_type="LAB_JOIN_REQUEST", target_id=item.pk, title="History", content="Local history",
        )
        history = leader.get(f"{INBOX}{mismatched.pk}/")
        self.assertContains(history, "Local history")
        self.assertIsNone(history.context["target_url"])
        role.role = "MEMBER"
        role.save(update_fields=["role"])
        self.assertIsNone(leader.get(url).context["target_url"])
        self.assertEqual(leader.get(review).status_code, 403)
        LabMembership.objects.filter(lab=lab).update(status="ENDED", ended_at=timezone.now(), active_marker=None)
        Lab.objects.filter(pk=lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        history = leader.get(url)
        self.assertContains(history, Notification.objects.get(recipient=owner, lab=lab, target_id=item.pk).content)
        self.assertIsNone(history.context["target_url"])
        self.post(leader, url + "read/")

    def equipment_request(self):
        owner, client = self.login("equipment-owner")
        lab = Lab.objects.create(name="Local", created_by=owner)
        for user in (owner, self.user):
            LabMembership.objects.create(user=user, lab=lab, role="LEADER")
        response = self.post(
            client, f"/labs/{lab.pk}/equipment/categories/new/", name="Category",
            requires_qualification="false", approval_mode="AUTO", reason="needed",
        )
        item = EquipmentPolicyRequest.objects.get(lab=lab, requested_by=owner)
        return item, client, response.url

    def assert_history_only(self, client, row):
        page = client.get(f"{INBOX}{row.pk}/")
        self.assertContains(page, row.content)
        self.assertIsNone(page.context["target_url"])

    def test_equipment_submission_after_approval_and_result_after_loss_of_access(self):
        item, applicant, detail = self.equipment_request()
        url = self.target(self.reader, self.user, "EQUIPMENT_POLICY_SUBMITTED", item.pk, detail)
        self.assertEqual(applicant.get(url).status_code, 404)
        self.post(self.reader, detail + "approve/")
        self.target(self.reader, self.user, "EQUIPMENT_POLICY_SUBMITTED", item.pk, detail)
        self.target(applicant, item.requested_by, "EQUIPMENT_POLICY_APPROVED", item.pk, detail)
        result = Notification.objects.get(event_type="EQUIPMENT_POLICY_APPROVED", target_id=item.pk)
        role = LabMembership.objects.filter(lab=item.lab, user=item.requested_by)
        role.update(role="MEMBER")
        self.assert_history_only(applicant, result)
        self.assertEqual(applicant.get(detail).status_code, 403)
        role.update(status="ENDED", ended_at=timezone.now(), active_marker=None)
        self.assert_history_only(applicant, result)
        self.assertEqual(applicant.get(detail).status_code, 404)
        Lab.objects.filter(pk=item.lab_id).update(status="ARCHIVED", archived_at=timezone.now())
        submitted = Notification.objects.get(event_type="EQUIPMENT_POLICY_SUBMITTED", target_id=item.pk)
        self.assert_history_only(self.reader, submitted)

    def test_equipment_rejection_target(self):
        item, applicant, detail = self.equipment_request()
        self.post(self.reader, detail + "reject/", reason="declined")
        self.target(applicant, item.requested_by, "EQUIPMENT_POLICY_REJECTED", item.pk, detail)

    def test_equipment_target_checks_applicant_scope_and_object(self):
        item, applicant, detail = self.equipment_request()
        EquipmentPolicyRequest.objects.filter(pk=item.pk).update(status="INVALIDATED")
        foreign = Lab.objects.create(name="Other", created_by=self.user)
        LabMembership.objects.create(user=self.user, lab=foreign, role="LEADER")

        def history(recipient, action, **changes):
            fields = dict(lab=item.lab, target_type="EQUIPMENT_POLICY_REQUEST", target_id=item.pk)
            return Notification.objects.create(
                recipient=recipient, event_key=uuid4().hex, event_type=f"EQUIPMENT_POLICY_{action}",
                title="History", content="Policy history", **(fields | changes),
            )

        history(item.requested_by, "INVALIDATED")
        self.target(applicant, item.requested_by, "EQUIPMENT_POLICY_INVALIDATED", item.pk, detail)
        self.assert_history_only(applicant, history(item.requested_by, "SUBMITTED"))
        for action in ("APPROVED", "REJECTED", "INVALIDATED"):
            with self.subTest(action=action):
                self.assert_history_only(self.reader, history(self.user, action))
        for changes in ({"lab": foreign}, {"lab": None}, {"target_id": item.pk + 1},
                        {"target_type": "EQUIPMENT"}):
            with self.subTest(changes=changes):
                self.assert_history_only(self.reader, history(self.user, "SUBMITTED", **changes))

    def test_rollback_at_page_boundary(self):
        row = self.add(self.user)
        before = self.activity()
        with patch("notice.services.mark_notification_read", side_effect=ServiceUnavailable()):
            self.post(self.reader, f"{INBOX}{row.pk}/read/", status=503)
        self.assertEqual(self.activity(), before)
        row.refresh_from_db()
        self.assertIsNone(row.read_at)

    def test_session_version_changes_while_read_post_waits(self):
        row = self.add(self.user)
        url = f"{INBOX}{row.pk}/"
        self.assertContains(self.reader.get(url), "标为已读")
        before = self.activity()
        locking = Event()

        def observe(execute, sql, params, many, context):
            if User._meta.db_table in sql and "FOR UPDATE" in sql.upper():
                locking.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                # execute_wrapper 只观察当前线程的连接，须覆盖整个 HTTP 请求。
                with connection.execute_wrapper(observe):
                    return self.post(self.reader, url + "read/")
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                actor = User.objects.select_for_update().get(pk=self.user.pk)
                pending = pool.submit(submit)
                reached_lock = locking.wait(10)
                if pending.done():
                    # 提前异常时由 result() 还原工作线程的异常栈。
                    early = pending.result()
                    self.fail(f"主线程释放账号锁前 POST 已返回 HTTP {early.status_code}")
                self.assertTrue(reached_lock, "工作线程未在 10 秒内进入 User FOR UPDATE")
                actor.session_version += 1
                actor.save(update_fields=["session_version"])
            response = pending.result(timeout=15)
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertEqual(self.activity(), before)
        row.refresh_from_db()
        self.assertIsNone(row.read_at)
        denial = AuditLog.objects.get(action=Action.PROTECTED_ACCESS)
        self.assertEqual(denial.result, Result.DENIED)
        self.assertIsNone(denial.actor_id)

    def test_idle_boundary_after_lock_does_not_refresh_or_mark_all(self):
        row = self.add(self.user)
        before = self.activity()
        with patch("workflows.notice.timezone") as timer:
            timer.now.return_value = before
            response = self.post(self.reader, INBOX + "read-all/")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertEqual(self.activity(), before)
        row.refresh_from_db()
        self.assertIsNone(row.read_at)

    def test_post_commit_failure_links_to_committed_read(self):
        row = self.add(self.user)
        url = f"{INBOX}{row.pk}/"

        def fail():
            raise RuntimeError("private callback detail")

        def schedule(**kwargs):
            transaction.on_commit(fail)
            return mark_notification_read(**kwargs)

        with patch("notice.services.mark_notification_read", side_effect=schedule) as write:
            response = self.post(self.reader, url + "read/", status=503)
        write.assert_called_once()
        self.assertContains(response, PostCommitError().safe_message, status_code=503)
        self.assertContains(response, f'href="{url}"', status_code=503)
        self.assertNotContains(response, "<form", status_code=503)
        self.assertNotContains(response, "private callback detail", status_code=503)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertFalse(AuditLog.objects.filter(action=Action.PROTECTED_ACCESS).exists())
        self.assertNotContains(self.reader.get(url), "标为已读")
        row.refresh_from_db()
        self.assertIsNotNone(row.read_at)
