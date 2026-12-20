from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db.transaction import TransactionManagementError
from django.test import Client, SimpleTestCase
from django.urls import resolve, reverse

from accounts.models import User
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, PostCommitError,
    ResourceNotFound, StateConflict,
)
from org.models import LabJoinRequest
from org.page_test_helpers import assert_request_pages


MINE = "/me/lab-join-requests/"
SUBMIT = "/labs/3/join/"
QUEUE = "/labs/3/join-requests/"
DETAIL = QUEUE + "9/"


class JoinPageTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("notice.selectors.get_unread_count", return_value=0))
        self.ctx = RequestContext(7, uuid4().hex, uuid4().hex, None)
        self.mock("request_context").return_value = self.ctx
        self.auth = self.mock("require_business_account")
        self.auth.return_value = User(pk=7)
        self.mock("observed_outer_transaction").return_value = nullcontext()
        self.mock("User.objects.select_for_update").return_value.filter.return_value.exists.return_value = True
        self.mock("lock_session")
        self.refresh = self.mock("refresh_locked_session")
        self.audit = self.mock("record_denial")
        self.workflow = self.enterContext(patch("org.views.workflow"))
        self.rows = self.enterContext(patch("org.views.selectors"))
        self.rows.pending_join_count.return_value = 2
        self.leader = self.enterContext(patch("org.views.require_lab_leader"))
        self.lab = dict(id=3, name="Lab", is_member=True)
        self.rows.get_lab_overview.return_value = self.lab
        self.item = dict(id=9, lab__name="<Lab>", applicant__username="<reader>", status="PENDING")
        self.rows.get_join_review.return_value = self.item
        self.rows.get_my_join_request.return_value = self.item

    def mock(self, name):
        return self.enterContext(patch("common.page_responses." + name))

    def test_named_routes_and_methods(self):
        for name, url in (("my_join_requests", MINE), ("my_join_request_detail", MINE + "9/"),
                          ("join_review_list", QUEUE), ("join_review_detail", DETAIL),
                          ("join_request_create", SUBMIT), ("join_review_approve", DETAIL + "approve/"),
                          ("join_review_reject", DETAIL + "reject/")):
            self.assertEqual(reverse("org:" + name, kwargs=resolve(url).kwargs), url)
        strict = Client(enforce_csrf_checks=True)
        for url in (SUBMIT, DETAIL + "approve/", DETAIL + "reject/"):
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(strict.post(url).status_code, 403)
        self.assertFalse(self.workflow.mock_calls)

    def test_overview_action_tracks_current_user(self):
        url = "/labs/3/overview/"
        self.lab["is_member"] = False
        self.rows.pending_join_id.return_value = None
        response = self.client.get(url)
        self.assertContains(response, SUBMIT)
        self.rows.pending_join_id.assert_called_once_with(user_id=7, lab_id=3)
        self.rows.pending_join_id.return_value = 9
        response = self.client.get(url)
        self.assertContains(response, MINE + "9/")
        self.assertNotContains(response, SUBMIT)
        self.lab["is_member"] = True
        self.assertContains(self.client.get(url), "进入实验室")
        self.assertFalse(self.workflow.mock_calls)

    def test_mine_no_review_authority(self):
        self.rows.list_my_join_requests.return_value = [self.item]
        self.assertContains(self.client.get(MINE), MINE + "9/")
        self.rows.list_my_join_requests.assert_called_once_with(user_id=7)
        response = self.client.get(MINE + "9/?applicant_id=1")
        self.rows.get_my_join_request.assert_called_once_with(user_id=7, request_id=9)
        self.assertContains(response, "&lt;Lab&gt;")
        self.assertNotContains(response, "批准加入")
        self.assertNotContains(response, QUEUE)

    def test_leader_scope_and_terminal_states(self):
        self.enterContext(patch("accounts.middleware._request_user", return_value=self.auth.return_value))
        self.enterContext(patch("org.templatetags.navigation.list_my_labs", return_value=[
            {"lab_id": 3, "lab__name": "Lab", "role": "LEADER"},
        ]))
        self.rows.list_join_reviews.return_value = [self.item]
        self.assertContains(self.client.get(QUEUE), DETAIL)
        self.rows.list_join_reviews.assert_called_once_with(lab_id=3)
        self.leader.assert_called_once_with(7, 3)
        response = self.client.get(DETAIL)
        self.rows.get_join_review.assert_called_once_with(lab_id=3, request_id=9)
        self.assertContains(response, "&lt;reader&gt;")
        self.assertContains(response, DETAIL + "approve/")
        self.assertContains(response, 'title="待审批">2</span>', count=1)
        self.assertContains(response, DETAIL + "reject/")
        self.assertIn("no-store", response["Cache-Control"])
        for status in ("APPROVED", "REJECTED", "INVALIDATED"):
            self.item.update(status=status, review_reason="<why>")
            response = self.client.get(DETAIL)
            self.assertNotContains(response, DETAIL + "approve/")
            self.assertNotContains(response, DETAIL + "reject/")
            if status == "REJECTED":
                self.assertContains(response, "&lt;why&gt;")
        self.assertFalse(self.workflow.mock_calls)

    def test_member_and_nonmember_preflight_denials(self):
        self.leader.side_effect = AccessDenied
        for method, url in ((self.client.get, QUEUE), (self.client.post, DETAIL + "reject/")):
            self.assertEqual(method(url).status_code, 403)
        self.lab["is_member"] = False
        self.assertEqual(self.client.post(DETAIL + "approve/").status_code, 404)
        self.assertEqual(self.audit.call_count, 3)
        for call in self.audit.call_args_list:
            ctx = call.kwargs["ctx"]
            self.assertEqual((ctx.actor_role, ctx.scope, ctx.lab_id), (ActorRole.BUSINESS_USER, Scope.PLATFORM, None))
            self.assertEqual(call.kwargs["reason_code"], "PERMISSION_DENIED")
        self.rows.get_join_review.assert_not_called()
        self.refresh.assert_not_called()
        self.assertFalse(self.workflow.mock_calls)

    def test_admin_rejected_before_lab_lookup(self):
        self.auth.side_effect = AccessDenied
        self.assertEqual(self.client.post(DETAIL + "approve/").status_code, 403)
        self.assertEqual(self.audit.call_args.kwargs["ctx"].actor_role, ActorRole.PLATFORM_ADMIN)
        self.rows.get_lab_overview.assert_not_called()

    def test_out_of_scope_request_no_unscoped_lookup(self):
        self.rows.get_join_review.side_effect = ResourceNotFound
        self.assertEqual(self.client.post(DETAIL + "reject/").status_code, 404)
        self.rows.get_join_review.assert_called_once_with(lab_id=3, request_id=9)
        self.assertFalse(self.workflow.mock_calls)
        self.audit.assert_not_called()

    def test_submit_only_uses_url_and_context(self):
        self.workflow.submit_lab_join_request.return_value = LabJoinRequest(pk=9)
        response = self.client.post(SUBMIT, {"lab_id": 4, "applicant_id": 2, "role": "LEADER"})
        self.assertRedirects(response, MINE + "9/", fetch_redirect_response=False)
        self.workflow.submit_lab_join_request.assert_called_once_with(request_ctx=self.ctx, lab_id=3)
        self.refresh.assert_not_called()

    def test_approval_and_rejection_use_bound_ids(self):
        for action in ("approve", "reject"):
            response = self.client.post(DETAIL + action + "/", dict(
                request_id=4, lab_id=2, review_reason=" note ", reviewed_by=3, status="APPROVED"))
            self.assertRedirects(response, DETAIL, fetch_redirect_response=False)
        self.workflow.approve_lab_join_request.assert_called_once_with(
            request_ctx=self.ctx, lab_id=3, request_id=9)
        self.workflow.reject_lab_join_request.assert_called_once_with(
            request_ctx=self.ctx, lab_id=3, request_id=9, review_reason="note")
        self.refresh.assert_not_called()

    def test_join_lists_paginate_supplied_rows(self):
        ids = list(range(21, 0, -1))
        for url, query in ((MINE, self.rows.list_my_join_requests), (QUEUE, self.rows.list_join_reviews)):
            with self.subTest(url=url):
                query.return_value = [dict(self.item, id=pk) for pk in ids]
                assert_request_pages(self, self.client, url, ids)

    def test_invalid_rejection_renders_scoped_form(self):
        for reason in (" ", "x" * 500 + " "):
            response = self.client.post(DETAIL + "reject/", {"review_reason": reason})
            self.assertContains(response, DETAIL + "reject/", status_code=400)
            self.assertIn("review_reason", response.context["form"].errors)
        for status in ("APPROVED", "REJECTED"):
            with self.subTest(status=status):
                self.item["status"] = status
                response = self.client.post(DETAIL + "reject/", {"review_reason": " "})
                self.assertContains(response, "本次驳回操作未执行", status_code=409)
                self.assertContains(response, f'href="{QUEUE}"', status_code=409)
                self.assertNotContains(response, "<form", status_code=409)
        self.assertFalse(self.workflow.mock_calls)
        self.refresh.assert_not_called()

    def test_workflow_errors_do_not_repeat_audit_or_refresh(self):
        approve = self.workflow.approve_lab_join_request
        for error, status in ((StateConflict(), 409), (AuthRequired(), 302), (AccessDenied(), 403),
                              (CommitOutcomeUnknown(), 503), (PostCommitError(), 503)):
            approve.reset_mock()
            approve.side_effect = error
            response = self.client.post(DETAIL + "approve/")
            approve.assert_called_once_with(request_ctx=self.ctx, lab_id=3, request_id=9)
            self.assertEqual(response.status_code, status)
            self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
            if status == 503:
                self.assertContains(response, error.safe_message, status_code=503)
                self.assertContains(response, QUEUE, status_code=503)
                self.assertNotContains(response, "<form", status_code=503)
        self.workflow.submit_lab_join_request.side_effect = StateConflict
        self.assertContains(self.client.post(SUBMIT), MINE, status_code=409)
        self.workflow.submit_lab_join_request.assert_called_once_with(request_ctx=self.ctx, lab_id=3)
        self.audit.assert_not_called()
        self.refresh.assert_not_called()

    def test_approval_transaction_management_error_is_safe(self):
        approve = self.workflow.approve_lab_join_request
        approve.side_effect = TransactionManagementError("private")
        response = self.client.post(DETAIL + "approve/")
        approve.assert_called_once_with(request_ctx=self.ctx, lab_id=3, request_id=9)
        self.assertContains(response, "系统内部错误", status_code=500)
        self.assertContains(response, f'href="{QUEUE}"', status_code=500)
        for text in ("private", "<form", "已提交", "未提交"):
            self.assertNotContains(response, text, status_code=500)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.audit.assert_not_called()
        self.refresh.assert_not_called()
