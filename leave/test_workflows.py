from datetime import timedelta
from unittest.mock import patch

from django.template.loader import get_template
from django.test import SimpleTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from common.exceptions import InvalidInput, PostCommitError, ServiceUnavailable
from org.models import LabMembership
from workflows import leave

from .forms import LeaveForm, RejectForm
from .selectors import list_due_leave_ids
from .services import HumanOperation


class LeaveInputTests(SimpleTestCase):
    def test_local_minute_and_text(self):
        fields = dict(start_at="2030-06-07T15:30", end_at="2030-06-07T16:00", reason=" test ")
        form = LeaveForm(fields)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["start_at"].utcoffset(), timedelta(hours=8))
        self.assertEqual(form.cleaned_data["reason"], "test")
        for changes in ({"membership_id": 1}, {"status": "APPROVED"}, {"reason": " "},
                        {"reason": "字" * 501}, {"start_at": "2030-06-07T15:30:01"},
                        {"end_at": "2030-06-07T16:00Z"}):
            self.assertFalse(LeaveForm(fields | changes).is_valid())
        self.assertFalse(RejectForm({"review_reason": " "}).is_valid())
        self.assertFalse(RejectForm({"review_reason": "no", "reviewed_by": 1}).is_valid())

    def test_urls_and_templates(self):
        for template in ("list", "detail", "new"):
            get_template(f"leave/{template}.html")
        for name in ("approve", "reject", "early", "withdraw", "cancel", "review_detail", "detail"):
            url = reverse(f"leave:{name}", args=[7, 8])
            self.assertEqual(resolve(url).kwargs["leave_id"], 8)

    def test_invalid_batch_parameters_before_query(self):
        for bad in ({"now": None}, {"now": timezone.now().replace(tzinfo=None)}, {"limit": True},
                    {"limit": 0}, {"after_id": -1}, {"lab_id": 2**63}):
            with self.assertRaises(InvalidInput):
                list_due_leave_ids(**({"now": timezone.now()} | bad))
        with self.assertRaises(InvalidInput):
            leave.process_due_leaves(lab_id=1, leave_ids=[True])
        with self.assertRaises(InvalidInput):
            leave.approve_leave(request_ctx=None, lab_id=1, leave_id=2)


class DecisionTimeTests(SimpleTestCase):
    """Clock and response rules only. Database effects are tested on MySQL."""

    def setUp(self):
        self.start = timezone.now()
        member = LabMembership(pk=1)
        self.op = HumanOperation(member, member, None, self.start, frozenset())
        self.rows = leave._RelatedRows(leave.Action.LEAVE_SUBMITTED, {})

    def test_equal_boundary_rescans_once_and_skips_elapsed_deadlines(self):
        tick = timedelta(seconds=1)
        self.rows.deadlines = {self.start, self.start + tick, self.start + 2 * tick}
        times = [self.start + 2 * tick, self.start + 3 * tick]
        with (patch.object(self.rows, "expire") as expire,
              patch("workflows.leave.timezone.now", side_effect=times)):
            result = self.rows.decision_snapshot(self.op, False)
        self.assertEqual([call.args[0].now for call in expire.call_args_list], [self.start, times[0]])
        self.assertEqual(result.now, times[1])

    def test_clock_regression_fails_closed(self):
        self.rows.deadlines = set()
        with (patch.object(self.rows, "expire"),
              patch("workflows.leave.timezone.now", return_value=self.start - timedelta(microseconds=1)),
              self.assertRaises(ServiceUnavailable)):
            self.rows.decision_snapshot(self.op, False)

    def test_post_commit_refusal_has_specific_safe_message(self):
        for has_expiry in (True, False):
            error = leave._RefusedAfterCommit(has_expiry=has_expiry)
            self.assertIsInstance(error, PostCommitError)
            self.assertEqual(error.code, "POST_COMMIT_ERROR")
            self.assertIn("已被拒绝", error.safe_message)
            self.assertNotIn("操作已提交", str(error))
            self.assertEqual("独立到期处理已提交" in error.safe_message, has_expiry)
