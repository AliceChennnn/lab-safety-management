from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.db.transaction import TransactionManagementError
from django.test import Client, SimpleTestCase
from django.urls import resolve, reverse

from accounts.models import User
from common.context import RequestContext
from common.enums import ActorRole
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError,
    ResourceNotFound, ServiceUnavailable, StateConflict,
)
from org.forms import LabCreationRequestForm, ReviewRejectionForm
from org.models import LabCreationRequest
from org.page_test_helpers import assert_request_pages


MINE = "/me/lab-creation-requests/"
NEW = MINE + "new/"
REVIEWS = "/platform/lab-creation-requests/"
DETAIL = REVIEWS + "5/"


class CreationFormTests(SimpleTestCase):
    def test_raw_limits_precede_trimming(self):
        for form, field, size in ((LabCreationRequestForm, "proposed_name", 100),
                                  (ReviewRejectionForm, "review_reason", 500)):
            for value in ("", "  \t", "x" * size + " "):
                self.assertFalse(form({field: value}).is_valid())
            valid = form({field: " " + "x" * (size - 1)})
            self.assertTrue(valid.is_valid())
            self.assertEqual(valid.cleaned_data[field], "x" * (size - 1))

    def test_description_preserves_whitespace(self):
        data = dict(proposed_name="x", proposed_description=" " * 2000)
        form = LabCreationRequestForm(data)
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data, data)
        data["proposed_description"] += " "
        self.assertFalse(LabCreationRequestForm(data).is_valid())


class CreationPageTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch("notice.selectors.get_unread_count", return_value=0))
        self.ctx = RequestContext(7, uuid4().hex, uuid4().hex, None)
        self.context = self.mock("request_context")
        self.context.return_value = self.ctx
        self.business = self.mock("require_business_account")
        self.business.return_value = User(pk=7)
        self.admin = self.mock("require_platform_admin")
        self.admin.return_value = User(pk=7, account_type="ADMIN")
        self.mock("observed_outer_transaction").return_value = nullcontext()
        self.mock("User.objects.select_for_update").return_value.filter.return_value.exists.return_value = True
        self.mock("lock_session")
        self.refresh = self.mock("refresh_locked_session")
        self.audit = self.mock("record_denial")
        self.workflow = self.enterContext(patch("org.views.workflow"))
        self.rows = self.enterContext(patch("org.views.selectors"))
        self.rows.pending_creation_count.return_value = 1
        self.item = dict(id=5, proposed_name="<Lab>", proposed_description="<script>hi</script>",
                         applicant__username="reader", status="PENDING")
        self.rows.get_creation_review.return_value = self.item
        self.rows.get_my_creation_request.return_value = self.item

    def mock(self, name):
        return self.enterContext(patch("common.page_responses." + name))

    def test_routes(self):
        for name, path in (("my_creation_requests", MINE), ("creation_request_create", NEW),
                           ("my_creation_request_detail", MINE + "5/"), ("creation_review_list", REVIEWS),
                           ("creation_review_detail", DETAIL), ("creation_review_approve", DETAIL + "approve/"),
                           ("creation_review_reject", DETAIL + "reject/")):
            match = resolve(path)
            self.assertEqual(match.view_name, "org:" + name)
            self.assertEqual(reverse(match.view_name, kwargs=match.kwargs), path)

    def test_platform_login_and_role_denials(self):
        self.context.side_effect = AuthRequired
        response = self.client.get(REVIEWS)
        self.assertRedirects(response, "/platform/login/", fetch_redirect_response=False)
        self.assertEqual(self.audit.call_args.kwargs["ctx"].actor_role, ActorRole.ANONYMOUS)
        self.context.side_effect = None
        self.admin.side_effect = AccessDenied
        self.assertEqual(self.client.post(DETAIL + "approve/").status_code, 403)
        self.assertEqual(self.audit.call_args.kwargs["ctx"].actor_role, ActorRole.BUSINESS_USER)
        self.business.side_effect = AccessDenied
        self.assertEqual(self.client.get(NEW).status_code, 403)
        self.assertEqual(self.audit.call_args.kwargs["ctx"].actor_role, ActorRole.PLATFORM_ADMIN)
        self.assertEqual(self.audit.call_count, 3)
        self.assertFalse(self.workflow.mock_calls)
        self.refresh.assert_not_called()

    def test_my_scope_and_missing_detail(self):
        self.rows.list_my_creation_requests.return_value = [self.item]
        self.assertContains(self.client.get(MINE), MINE + "5/")
        self.rows.list_my_creation_requests.assert_called_once_with(user_id=7)
        self.rows.get_my_creation_request.side_effect = ResourceNotFound
        self.assertEqual(self.client.get(MINE + "5/?user_id=1").status_code, 404)
        self.rows.get_my_creation_request.assert_called_once_with(user_id=7, request_id=5)
        self.audit.assert_not_called()
        self.refresh.assert_called_once()

    def test_read_only_views_and_terminal_states(self):
        self.rows.list_creation_reviews.return_value = [self.item]
        self.assertContains(self.client.get(REVIEWS), DETAIL)
        response = self.client.get(DETAIL)
        self.assertContains(response, DETAIL + "approve/")
        self.assertContains(response, 'title="待审批">1</span>', count=1)
        self.assertContains(response, DETAIL + "reject/")
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "/me/labs/")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotContains(self.client.get(MINE + "5/"), "批准创建")
        for status in ("APPROVED", "REJECTED", "INVALIDATED"):
            self.item.update(status=status, review_reason="<reason>")
            response = self.client.get(DETAIL)
            self.assertNotContains(response, DETAIL + "approve/")
            self.assertNotContains(response, DETAIL + "reject/")
            if status == "REJECTED":
                self.assertContains(response, "&lt;reason&gt;")
        self.assertFalse(self.workflow.mock_calls)

    def test_methods_and_csrf(self):
        strict = Client(enforce_csrf_checks=True)
        for path in (NEW, DETAIL + "approve/", DETAIL + "reject/"):
            self.assertEqual(strict.post(path).status_code, 403)
        for path in (DETAIL + "approve/", DETAIL + "reject/"):
            self.assertEqual(self.client.get(path).status_code, 405)
        self.assertEqual(self.client.post(DETAIL).status_code, 405)
        self.assertFalse(self.workflow.mock_calls)

    def test_form_get_head_and_invalid_post(self):
        self.assertContains(self.client.get(NEW), "csrfmiddlewaretoken")
        self.assertEqual(self.client.head(NEW).status_code, 200)
        self.assertContains(self.client.post(NEW, {"proposed_name": " "}), "有效内容", status_code=400)
        response = self.client.post(DETAIL + "reject/", {"review_reason": " "})
        self.assertContains(response, "有效内容", status_code=400)
        self.refresh.assert_called_once()
        self.assertFalse(self.workflow.mock_calls)

    def test_creation_lists_paginate_supplied_rows(self):
        ids = list(range(21, 0, -1))
        for url, query in ((MINE, self.rows.list_my_creation_requests),
                           (REVIEWS, self.rows.list_creation_reviews)):
            with self.subTest(url=url):
                query.return_value = [dict(self.item, id=pk) for pk in ids]
                assert_request_pages(self, self.client, url, ids)

    def test_invalid_rejection_respects_creation_status(self):
        for status in ("PENDING", "APPROVED", "REJECTED"):
            with self.subTest(status=status):
                self.item["status"] = status
                response = self.client.post(DETAIL + "reject/", {"review_reason": " "})
                if status == "PENDING":
                    self.assertContains(response, "请填写有效内容", status_code=400)
                    self.assertContains(response, DETAIL + "reject/", status_code=400)
                else:
                    self.assertContains(response, "本次驳回操作未执行", status_code=409)
                    self.assertContains(response, f'href="{REVIEWS}"', status_code=409)
                    self.assertNotContains(response, "<form", status_code=409)
        self.assertFalse(self.workflow.mock_calls)
        self.refresh.assert_not_called()

    def test_submit_whitelist_and_redirect(self):
        self.workflow.submit_lab_creation_request.return_value = LabCreationRequest(pk=5)
        response = self.client.post(NEW, dict(proposed_name=" Lab ", proposed_description=" X ",
                                              applicant_id=2, status="APPROVED", role="ADMIN"))
        self.assertRedirects(response, MINE + "5/", fetch_redirect_response=False)
        self.workflow.submit_lab_creation_request.assert_called_once_with(
            request_ctx=self.ctx, proposed_name="Lab", proposed_description=" X ")
        self.refresh.assert_not_called()
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)

    def test_review_whitelist_and_redirect(self):
        for action in ("approve", "reject"):
            response = self.client.post(DETAIL + action + "/", dict(
                request_id=3, review_reason=" why ", reviewed_by=6, created_lab=4))
            self.assertRedirects(response, DETAIL, fetch_redirect_response=False)
        self.workflow.approve_lab_creation_request.assert_called_once_with(request_ctx=self.ctx, request_id=5)
        self.workflow.reject_lab_creation_request.assert_called_once_with(
            request_ctx=self.ctx, request_id=5, review_reason="why")
        self.refresh.assert_not_called()
        self.audit.assert_not_called()

    def test_workflow_errors_are_not_reaudited_or_replayed(self):
        approve = self.workflow.approve_lab_creation_request
        cases = ((AuthRequired(), 302), (AccessDenied(), 403), (InvalidInput(), 400),
                 (ResourceNotFound(), 404), (StateConflict(), 409), (TransactionManagementError(), 500),
                 (OperationalError("private"), 503), (ServiceUnavailable(), 503),
                 (CommitOutcomeUnknown(), 503), (PostCommitError(), 503))
        for error, status in cases:
            approve.side_effect = error
            response = self.client.post(DETAIL + "approve/")
            self.assertNotContains(response, "private", status_code=status)
            self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
            if status == 302:
                self.assertEqual(response.url, "/platform/login/")
            if isinstance(error, (CommitOutcomeUnknown, PostCommitError)):
                self.assertContains(response, error.safe_message, status_code=503)
                self.assertContains(response, REVIEWS, status_code=503)
                self.assertNotContains(response, "<form", status_code=503)
        self.assertEqual(approve.call_count, len(cases))
        self.audit.assert_not_called()
        self.refresh.assert_not_called()

    def test_internal_failure_is_safe(self):
        self.workflow.submit_lab_creation_request.side_effect = RuntimeError("private")
        with self.assertLogs("common.page_responses", "ERROR") as logs:
            response = self.client.post(NEW, {"proposed_name": "Lab"})
        self.assertNotContains(response, "private", status_code=500)
        self.assertNotIn("private", str(logs.output))
