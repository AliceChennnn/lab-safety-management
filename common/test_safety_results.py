from types import SimpleNamespace
from unittest.mock import patch

from django.db import DatabaseError
from django.test import RequestFactory, SimpleTestCase

from .exceptions import CommitOutcomeUnknown, PostCommitError, ServiceUnavailable, StateConflict
from .page_responses import protected_page
from .safety_results import render_safety_result


class SafetyResultTests(SimpleTestCase):
    def test_committed_facts_are_escaped_and_have_no_resubmit_form(self):
        request = RequestFactory().post("/?show_result=1")
        response = render_safety_result(
            request, title="账号已禁用", facts=["受影响账号：<管理员>", "本次取消预约 2 条。"],
            return_url="/platform/accounts/", return_label="查询账号状态", platform=True,
        )
        self.assertContains(response, "受影响账号：&lt;管理员&gt;")
        self.assertContains(response, "本次取消预约 2 条")
        self.assertContains(response, 'href="/platform/accounts/"')
        self.assertNotContains(response, "<form")

    def test_only_confirmed_outcomes_get_a_definitive_heading(self):
        for error, status, heading in (
            (StateConflict(), 409, "当前状态不允许这项操作"),
            (ServiceUnavailable(), 503, "本次操作未提交"),
            (CommitOutcomeUnknown(), 503, "提交结果待核实"),
            (PostCommitError(), 503, "事务已提交，请核对结果"),
        ):
            with self.subTest(error=error.code):
                @protected_page(methods=("POST",), result_list="fault:my_reports", result_params=("lab_id",))
                def write(request, **kwargs):
                    raise error

                with patch("common.page_responses.request_context"), patch(
                    "common.page_responses.require_business_account", return_value=SimpleNamespace(pk=1),
                ):
                    response = write(RequestFactory().post("/?show_result=1"), lab_id=1)
                self.assertContains(response, f"<h1>{heading}</h1>", status_code=status)
                self.assertContains(response, 'role="alert"', status_code=status)
                self.assertNotContains(response, 'aria-label="本次操作结果"', status_code=status)
                self.assertNotContains(response, "<form", status_code=status)
                self.assertIn("no-store", response["Cache-Control"])

    def test_unverified_failure_or_receipt_from_another_request_does_not_imply_rollback(self):
        ctx = SimpleNamespace(actor_id=1, request_id="current")
        for request_id in (None, "previous"):
            with self.subTest(request_id=request_id):
                error = DatabaseError()
                error.rolled_back_request_id = request_id

                @protected_page(methods=("POST",))
                def write(request, **kwargs):
                    raise error

                with patch("common.page_responses.request_context", return_value=ctx), patch(
                    "common.page_responses.require_business_account", return_value=SimpleNamespace(pk=1),
                ):
                    response = write(RequestFactory().post("/?show_result=1"))
                self.assertContains(response, "暂时无法核实结果", status_code=503)
                self.assertNotContains(response, "本次业务更改已回滚", status_code=503)
