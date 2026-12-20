from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.db.transaction import TransactionManagementError
from django.test import Client, SimpleTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import User
from audit.services import Action, Result
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, PostCommitError, ResourceNotFound,
)
from org.models import LabMembership


class LabPageTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("notice.selectors.get_unread_count", return_value=0))
        self.ctx = RequestContext(8, uuid4().hex, uuid4().hex, None)
        self.actor = User(pk=8)
        self.context = self.mock_page("request_context", self.ctx)
        self.transaction = self.mock_page("observed_outer_transaction", nullcontext())
        self.mock_page("User.objects.select_for_update").return_value.filter.return_value.exists.return_value = True
        self.lock = self.mock_page("lock_session")
        self.auth = self.mock_page("require_business_account", self.actor)
        self.refresh = self.mock_page("refresh_locked_session")
        self.audit = self.mock_page("record_denial")
        self.lab = dict(id=3, name="<b>Lab</b>", description="<script>text</script>", is_member=False)
        self.overview = self.enterContext(patch("org.selectors.get_lab_overview", return_value=self.lab))
        self.enterContext(patch("org.selectors.pending_join_id", return_value=None))
        self.pending = self.enterContext(patch("org.selectors.pending_join_count", return_value=0))

    def mock_page(self, name, value=None):
        mock = self.enterContext(patch("common.page_responses." + name))
        if value is not None:
            mock.return_value = value
        return mock

    def assert_denial(self, role, reason):
        self.audit.assert_called_once()
        kwargs = self.audit.call_args.kwargs
        ctx = kwargs["ctx"]
        self.assertEqual((ctx.actor_role, ctx.actor_id), (role, None if role == ActorRole.ANONYMOUS else 8))
        self.assertEqual((ctx.scope, ctx.lab_id), (Scope.PLATFORM, None))
        self.assertEqual(kwargs, dict(ctx=ctx, action=Action.PROTECTED_ACCESS,
                                      result=Result.DENIED, reason_code=reason))

    def test_named_routes(self):
        for name, path, args in (
            ("my_labs", "/me/labs/", []), ("lab_discovery", "/labs/", []),
            ("lab_overview", "/labs/3/overview/", [3]), ("lab_home", "/labs/3/", [3]),
        ):
            self.assertEqual(reverse("org:" + name, args=args), path)
            self.assertEqual(resolve(path).view_name, "org:" + name)

    def test_post_disallowed(self):
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post("/labs/").status_code, 403)
        response = self.client.post("/labs/")
        self.assertEqual(response.status_code, 405)
        self.assertIn("no-store", response["Cache-Control"])
        self.context.assert_not_called()

    def test_account_home_navigation_tracks_account_type(self):
        business = self.enterContext(patch("accounts.views.business_home", return_value={}))
        platform = self.enterContext(patch("accounts.views.platform_home", return_value={}))
        self.enterContext(patch("org.templatetags.navigation.list_my_labs", return_value=[]))
        count = self.enterContext(patch("accounts.views.pending_creation_count", return_value=3))
        self.enterContext(patch("accounts.views.require_authenticated", return_value=self.actor))
        with patch("accounts.middleware._request_user", return_value=self.actor):
            response = self.client.head("/")
            self.assertEqual(response.status_code, 200)
            self.assertContains(self.client.get("/"), "/me/labs/")
            count.assert_not_called()
            platform.assert_not_called()
            self.assertEqual(business.call_count, 2)
            self.actor.account_type = User.AccountType.ADMIN
            response = self.client.get("/")
            self.assertNotContains(response, "/me/labs/")
            self.assertContains(response, 'class="pending-badge" title="待审批">3</span>', count=2)
            count.assert_called_once_with()
            platform.assert_called_once()
            self.assertEqual(business.call_count, 2)
            self.assertEqual(self.refresh.call_count, 2)

    def test_local_count_only_for_leader_and_hidden_at_zero(self):
        self.enterContext(patch("accounts.middleware._request_user", return_value=self.actor))
        memberships = self.enterContext(patch("org.templatetags.navigation.list_my_labs"))
        memberships.return_value = [{"lab_id": 3, "lab__name": "Lab", "role": "MEMBER"}]
        self.lab["is_member"] = True
        member = LabMembership(role="MEMBER")
        with patch("org.views.require_lab_member", return_value=member):
            self.assertNotContains(self.client.get("/labs/3/"), "pending-badge")
            self.pending.assert_not_called()
            member.role = "LEADER"
            memberships.return_value[0]["role"] = "LEADER"
            self.assertNotContains(self.client.get("/labs/3/"), "pending-badge")
            self.pending.assert_called_once_with(lab_id=3)
            self.pending.return_value = 12
            self.assertContains(self.client.get("/labs/3/"), 'title="待审批">12</span>', count=2)

    def test_expiry_at_refresh_discards_authorized_data(self):
        self.refresh.side_effect = AuthRequired
        response = self.client.get("/labs/3/overview/")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assert_denial(ActorRole.ANONYMOUS, "AUTH_REQUIRED")

    def test_anonymous(self):
        self.context.side_effect = AuthRequired
        response = self.client.get("/labs/3/?next=/labs/")
        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assert_denial(ActorRole.ANONYMOUS, "AUTH_REQUIRED")
        self.transaction.assert_not_called()

    def test_admin(self):
        self.auth.side_effect = AccessDenied
        self.assertEqual(self.client.get("/labs/3/").status_code, 403)
        self.assert_denial(ActorRole.PLATFORM_ADMIN, "PERMISSION_DENIED")
        self.overview.assert_not_called()
        self.refresh.assert_not_called()

    def test_not_found_and_non_member_have_same_response(self):
        forbidden = self.client.get("/labs/3/")
        self.assertEqual(forbidden.status_code, 404)
        self.assert_denial(ActorRole.BUSINESS_USER, "PERMISSION_DENIED")
        self.overview.side_effect = ResourceNotFound
        missing = self.client.get("/labs/4/")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(forbidden.content, missing.content)
        self.audit.assert_called_once()
        self.refresh.assert_not_called()

    def test_lock_time_expiry(self):
        self.lock.side_effect = AuthRequired
        self.assertEqual(self.client.get("/labs/3/").status_code, 302)
        self.assert_denial(ActorRole.ANONYMOUS, "AUTH_REQUIRED")
        self.overview.assert_not_called()
        self.refresh.assert_not_called()

    def test_overview_escapes_and_refreshes_once(self):
        response = self.client.get("/labs/3/overview/?user_id=22")
        self.assertContains(response, "&lt;script&gt;")
        self.assertContains(response, "&lt;b&gt;Lab")
        self.assertNotContains(response, "进入实验室")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.overview.assert_called_once_with(user_id=8, lab_id=3)
        self.refresh.assert_called_once()
        self.assertEqual(self.refresh.call_args.args, (self.ctx,))

    def test_background_and_head_check_identity_without_refresh(self):
        path = "/labs/3/overview/"
        self.assertEqual(self.client.head(path).status_code, 200)
        for headers in ({"Sec-Fetch-Mode": "cors"}, {"X-Requested-With": "XMLHttpRequest"},
                        {"Sec-Purpose": "prefetch"}, {"Sec-Fetch-Dest": "iframe"}):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 200)
        self.assertEqual(self.auth.call_count, 5)
        self.transaction.assert_not_called()
        self.refresh.assert_not_called()

    def test_member_role_requires_current_membership(self):
        self.lab["is_member"] = True
        with patch("org.views.require_lab_member", return_value=LabMembership(role="LEADER")) as check:
            self.assertContains(self.client.get("/labs/3/"), "负责人")
            check.assert_called_once_with(8, 3)
            check.side_effect = ResourceNotFound
            self.assertEqual(self.client.get("/labs/3/").status_code, 404)
        self.refresh.assert_called_once()

    def test_lists_and_empty_state(self):
        row = dict(lab_id=3, lab__name="Local", role="MEMBER", joined_at=timezone.now())
        with patch("org.selectors.list_my_labs", side_effect=[[row], []]):
            self.assertContains(self.client.get("/me/labs/"), "普通成员")
            self.assertContains(self.client.get("/me/labs/"), "浏览实验室")
        with patch("org.selectors.list_discoverable_labs", return_value=[self.lab] * 21):
            response = self.client.get("/labs/")
            self.assertContains(response, "下一页")
            self.assertContains(response, "/labs/3/overview/", count=20)

    def test_safe_failure_responses(self):
        for error, status in ((OperationalError("private"), 503), (TransactionManagementError("private"), 500),
                              (CommitOutcomeUnknown(), 503), (PostCommitError(), 503)):
            self.refresh.side_effect = error
            response = self.client.get("/labs/3/overview/")
            self.assertNotContains(response, "private", status_code=status)
            self.assertIn("no-store", response["Cache-Control"])
            if hasattr(error, "safe_message"):
                self.assertContains(response, error.safe_message, status_code=status)
        self.audit.assert_not_called()
