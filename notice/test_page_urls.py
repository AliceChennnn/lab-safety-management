from contextlib import nullcontext
from unittest.mock import DEFAULT, patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.test import Client, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.context import RequestContext
from common.exceptions import AccessDenied, AuthRequired, CommitOutcomeUnknown, PostCommitError, ResourceNotFound

INBOX = "/me/notifications/"
DETAIL = INBOX + "9/"
READ = DETAIL + "read/"
ALL = INBOX + "read-all/"


class NoticePageTests(SimpleTestCase):
    def setUp(self):
        self.ctx = RequestContext(7, uuid4().hex, uuid4().hex, None)
        self.actor = User(pk=7)
        self.mock("common.page_responses.request_context", self.ctx)
        self.auth = self.mock("common.page_responses.require_authenticated", self.actor)
        self.mock("common.page_responses.observed_outer_transaction", nullcontext())
        locked = self.mock("common.page_responses.User.objects.select_for_update")
        locked.return_value.filter.return_value.exists.return_value = True
        self.mock("common.page_responses.lock_session")
        self.refresh = self.mock("common.page_responses.refresh_locked_session")
        self.audit = self.mock("common.page_responses.record_denial")
        self.count = self.mock("notice.selectors.get_unread_count", 3)
        self.rows = self.mock("notice.selectors.list_my_notifications", [])
        self.detail = self.mock("notice.selectors.get_my_notification", {
            "id": 9, "title": "<Title>", "content": "<script>bad</script>", "read_at": None,
        })
        self.binding = self.mock("notice.targets._inbox").return_value.filter.return_value.values.return_value.first
        self.binding.return_value = None
        self.workflow = self.mock("notice.views.workflow")

    def mock(self, path, value=DEFAULT):
        return self.enterContext(patch(path, return_value=value))

    def test_routes_and_methods(self):
        for name, path, args in (("inbox", INBOX, []), ("notification_detail", DETAIL, [9]),
                                 ("mark_read", READ, [9]), ("mark_all_read", ALL, [])):
            self.assertEqual(reverse("notice:" + name, args=args), path)
        for url in (INBOX, DETAIL):
            self.assertEqual(self.client.head(url).status_code, 200)
            self.assertEqual(self.client.post(url).status_code, 405)
        for url in (READ, ALL):
            self.assertEqual(self.client.head(url).status_code, 405)
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(Client(enforce_csrf_checks=True).post(url).status_code, 403)
        self.refresh.assert_not_called()
        self.assertFalse(self.workflow.mock_calls)

    def test_detail_is_read_only_and_escaped(self):
        response = self.client.get(DETAIL + "?next=https://example.org")
        self.assertContains(response, "&lt;script&gt;bad&lt;/script&gt;")
        self.assertContains(response, "&lt;Title&gt;")
        self.assertNotContains(response, "example.org")
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertIn("no-store", response["Cache-Control"])
        self.detail.assert_called_once_with(user_id=7, notification_id=9)
        self.refresh.assert_called_once()
        self.count.assert_called_once_with(7)
        self.assertFalse(self.workflow.mock_calls)

    def test_unread_pages(self):
        self.rows.return_value = [{"id": i, "title": f"row{i}"} for i in range(1, 22)]
        response = self.client.get(INBOX + "?unread=1&page=2")
        self.rows.assert_called_once_with(user_id=7, unread_only=True)
        self.assertContains(response, "row21")
        self.assertNotContains(response, "row20")
        self.assertContains(response, "unread=1&amp;page=1")
        self.binding.assert_not_called()

    def test_read_state_and_empty_filter_do_not_offer_writes(self):
        self.count.return_value = 0
        self.detail.return_value["read_at"] = timezone.now()
        self.assertNotContains(self.client.get(DETAIL), f'action="{READ}"')
        response = self.client.get(INBOX + "?unread=1")
        self.assertContains(response, "暂无未读通知")
        self.assertContains(response, '?unread=1" aria-current="page"')
        self.assertNotContains(response, f'action="{ALL}"')
        self.rows.return_value = [{"id": 9, "title": "<private>", "read_at": timezone.now()}]
        response = self.client.get(INBOX)
        self.assertContains(response, "&lt;private&gt;")
        self.assertNotContains(response, "notice-row--unread")

    def test_admin_counts_independent(self):
        self.actor.account_type = "ADMIN"
        self.mock("notice.views.pending_creation_count", 2)
        response = self.client.get(INBOX)
        self.assertContains(response, 'title="待审批">2</span>')
        self.assertContains(response, 'title="未读通知">3</span>')
        self.assertNotContains(response, "/me/labs/")
        self.count.return_value = 0
        self.assertNotContains(self.client.get(INBOX), "unread-badge")

    def test_missing_object_no_refresh_or_resolution(self):
        self.detail.side_effect = ResourceNotFound()
        self.assertEqual(self.client.get(DETAIL).status_code, 404)
        self.binding.assert_not_called()
        self.refresh.assert_not_called()

    def test_expired_session(self):
        self.auth.side_effect = AuthRequired()
        self.assertRedirects(self.client.post(ALL), "/login/", fetch_redirect_response=False)
        self.audit.assert_called_once()
        self.assertFalse(self.workflow.mock_calls)

    def test_fixed_redirects_and_identity(self):
        for url, expected in ((READ, DETAIL), (ALL, INBOX)):
            response = self.client.post(url, {"next": "//example.org", "user_id": 8, "notification_id": 10})
            self.assertRedirects(response, expected, fetch_redirect_response=False)
        self.workflow.mark_notification_read.assert_called_once_with(request_ctx=self.ctx, notification_id=9)
        self.workflow.mark_all_notifications_read.assert_called_once_with(request_ctx=self.ctx)
        self.refresh.assert_not_called()

    def test_uncertain_results(self):
        for url, expected, method, error in (
            (READ, DETAIL, self.workflow.mark_notification_read, CommitOutcomeUnknown()),
            (ALL, INBOX, self.workflow.mark_all_notifications_read, PostCommitError()),
        ):
            method.side_effect = error
            response = self.client.post(url)
            self.assertContains(response, error.safe_message, status_code=503)
            self.assertContains(response, f'href="{expected}"', status_code=503)
            self.assertNotContains(response, "<form", status_code=503)
            method.assert_called_once()
        self.audit.assert_not_called()

    def test_database_failure_is_safe(self):
        self.count.side_effect = OperationalError("private")
        self.assertNotContains(self.client.get(INBOX), "private", status_code=503)
        self.refresh.assert_not_called()

    def test_six_targets_use_current_scope_and_request_id(self):
        rows = self.mock("notice.targets.selectors")
        leader = self.mock("notice.targets.require_lab_leader")
        self.mock("notice.views.pending_creation_count", 0)
        for event, path in (
            ("LAB_CREATION_SUBMITTED", "/platform/lab-creation-requests/8/"),
            ("LAB_CREATION_APPROVED", "/me/lab-creation-requests/8/"),
            ("LAB_CREATION_REJECTED", "/me/lab-creation-requests/8/"),
            ("LAB_JOIN_SUBMITTED", "/labs/42/join-requests/8/"),
            ("LAB_JOIN_APPROVED", "/me/lab-join-requests/8/"),
            ("LAB_JOIN_REJECTED", "/me/lab-join-requests/8/"),
        ):
            with self.subTest(event=event):
                self.actor.account_type = "ADMIN" if event == "LAB_CREATION_SUBMITTED" else "BUSINESS"
                kind = "LAB_JOIN_REQUEST" if event.startswith("LAB_JOIN_") else "LAB_CREATION_REQUEST"
                self.binding.return_value = dict(event_type=event, target_type=kind, target_id=8, lab_id=42)
                label = "查看加入申请" if kind == "LAB_JOIN_REQUEST" else "查看创建申请"
                self.assertContains(self.client.get(DETAIL), f'href="{path}">{label}')
        rows.get_creation_review.assert_called_once_with(request_id=8)
        leader.assert_called_once_with(7, 42)
        rows.get_join_review.assert_called_once_with(lab_id=42, request_id=8)
        for selector in (rows.get_my_creation_request, rows.get_my_join_request):
            self.assertEqual(selector.call_count, 2)
            selector.assert_called_with(user_id=7, request_id=8)

    def test_equipment_target_requires_current_leader_before_request_lookup(self):
        self.binding.return_value = dict(event_type="EQUIPMENT_POLICY_APPROVED",
                                         target_type="EQUIPMENT_POLICY_REQUEST", target_id=8, lab_id=42)
        leader = self.mock("notice.targets.require_lab_leader")
        lookup = self.mock("notice.targets.get_policy_request_in_lab", {"requested_by_id": 7})
        leader.side_effect = AccessDenied()
        self.assertIsNone(self.client.get(DETAIL).context["target_url"])
        leader.assert_called_once_with(7, 42)
        lookup.assert_not_called()
        leader.side_effect = None
        self.assertContains(self.client.get(DETAIL), 'href="/labs/42/equipment/requests/8/">查看策略申请')
        lookup.assert_called_once_with(lab_id=42, request_id=8)

    def test_lost_role_and_missing_target_keep_body(self):
        self.binding.return_value = dict(event_type="LAB_JOIN_SUBMITTED", target_type="LAB_JOIN_REQUEST",
                                         target_id=8, lab_id=42)
        leader = self.mock("notice.targets.require_lab_leader")
        review = self.mock("notice.targets.selectors.get_join_review")
        leader.side_effect = AccessDenied()
        response = self.client.get(DETAIL)
        self.assertContains(response, "&lt;Title&gt;")
        self.assertIsNone(response.context["target_url"])
        review.assert_not_called()
        leader.side_effect = None
        review.side_effect = ResourceNotFound()
        self.assertIsNone(self.client.get(DETAIL).context["target_url"])

    def test_unsupported_and_mismatched_targets(self):
        for event, kind in (("UNKNOWN", "LAB_CREATION_REQUEST"), ("LAB_JOIN_APPROVED", "LAB_CREATION_REQUEST"),
                            ("LAB_CREATION_SUBMITTED", "LAB_CREATION_REQUEST"), ("LAB_JOIN_SUBMITTED", "LAB_JOIN_REQUEST")):
            self.binding.return_value = dict(event_type=event, target_type=kind, target_id=8, lab_id=None)
            self.assertIsNone(self.client.get(DETAIL).context["target_url"])
