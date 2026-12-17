from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase
from django.utils import timezone

from audit.services import Action
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ServiceUnavailable, StateConflict
from org import governance as service
from org.models import LabMembership

from . import governance, governance_events as events
from .governance_lifecycle import Lifecycle


class GovernanceRules(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()
        self.ctx = OperationContext(1, ActorRole.PLATFORM_ADMIN, Scope.LAB, 2, self.now, "r", "org", None)
        self.member = LabMembership(pk=3, user_id=4, lab_id=2)

    def test_dissolution_checks_every_device_and_exact_fault_receipts(self):
        state = SimpleNamespace(device_ids=[4, 5, 6], open_faults=[(4, 8), (6, 9)])
        with patch("workflows.governance_lifecycle.close_fault_for_lab_dissolution") as close:
            close.side_effect = [8, None, 9]
            Lifecycle._close_faults(state, self.ctx)
            self.assertEqual([c.kwargs for c in close.call_args_list],
                             [dict(equipment_id=i, ctx=self.ctx) for i in state.device_ids])
            for receipts in ([9, None, 8], [8, 2, 9], [None, None, 9]):
                close.side_effect = receipts
                with self.assertRaises(ServiceUnavailable):
                    Lifecycle._close_faults(state, self.ctx)

    def test_archive_needs_business_transaction_and_workflow_requires_real_request(self):
        with self.assertRaises(TransactionManagementError):
            service.archive_lab_memberships(ctx=RequestContext(1, "key", "r", None), lab_id=2)
        with self.assertRaises(InvalidInput):
            governance.dissolve_lab(request_ctx=self.ctx, lab_id=2, confirmed=True)
        with self.assertRaises(InvalidInput):
            governance.dissolve_lab(request_ctx=RequestContext(1, "key", "r", None), lab_id=2)
        with self.assertRaises(InvalidInput):
            governance.exit_lab(request_ctx=RequestContext(1, "key", "r", None), lab_id=True, membership_id=3)

    def test_demotion_audit_precedes_invalidation_and_missing_notice_fails(self):
        calls = Mock()
        calls.success.return_value.pk = 19
        calls.invalidate.return_value = []
        with (
            patch.object(events, "success", calls.success),
            patch.object(events.policies, "invalidate_demoted_leader_requests", calls.invalidate),
            patch.object(events, "policy_events", calls.policy),
            patch.object(events.notice, "create_notifications", return_value=[]),
            self.assertRaises(ServiceUnavailable),
        ):
            events.role_events(self.ctx, Action.LAB_LEADER_REMOVED, self.member, "LEADER")
        self.assertEqual([item[0] for item in calls.mock_calls], ["success", "invalidate", "policy"])
        calls.success.assert_called_once_with(self.ctx, Action.LAB_LEADER_REMOVED, "LAB_MEMBERSHIP", 3,
                                              {"role": "LEADER"}, {"role": "MEMBER"})
        calls.invalidate.assert_called_once_with(ctx=self.ctx, membership_id=3)

    def test_decision_clock_reprocesses_new_deadline_and_rejects_backwards_time(self):
        deadline = self.now + timedelta(seconds=1)
        state = SimpleNamespace(deadlines={deadline}, expire=Mock())
        with patch("workflows.governance_lifecycle.timezone.now", side_effect=[deadline, deadline]):
            self.assertEqual(Lifecycle.decision_time(state, self.now), deadline)
        self.assertEqual([c.args[0] for c in state.expire.call_args_list], [self.now, deadline])
        with patch("workflows.governance_lifecycle.timezone.now", return_value=self.now):
            with self.assertRaises(ServiceUnavailable):
                Lifecycle.decision_time(state, deadline)

    def test_unexpected_due_result_or_unplanned_cancellation_cannot_commit(self):
        with patch.object(events.leaves, "terminate_membership_leaves",
                          return_value=SimpleNamespace(due_ids={7})):
            with self.assertRaises(ServiceUnavailable):
                events.terminate_leaves(self.ctx, self.member, {}, "MEMBER_EXIT")
        with patch.object(events, "cancel_unstarted_reservations", return_value=[9]):
            with self.assertRaises(ServiceUnavailable):
                events.cancel_reservations(self.ctx, self.member, {8: "PENDING"}, "LAB_DISSOLVED")

    def test_dissolution_checks_occupation_then_archives_before_revocation_and_audit(self):
        scope = SimpleNamespace(lab=Mock(pk=2, status="ACTIVE"), members={3: self.member},
                                users={4: SimpleNamespace(account_type="BUSINESS")})
        with patch.object(service, "has_active_usage_in_lab", return_value=True):
            with self.assertRaises(StateConflict):
                service._archive_locked(scope, self.now)
        scope.lab.save.assert_not_called()
        self.assertEqual(self.member.status, "ACTIVE")
        calls = Mock()

        def check_state(*args):
            self.assertEqual((scope.lab.status, scope.lab.archived_at), ("ARCHIVED", self.now))
            self.assertEqual((self.member.status, self.member.ended_at, self.member.end_reason),
                             ("ENDED", self.now, "LAB_DISSOLVED"))

        calls.revoke.side_effect = check_state
        with (patch.object(service, "has_active_usage_in_lab", return_value=False),
              patch.object(self.member, "save"), patch.object(events, "success", calls.audit),
              patch.object(events, "deliver", calls.deliver)):
            lab = governance._decide(scope, self.ctx, Action.LAB_DISSOLVED, None)
            governance._complete(scope, self.ctx, Action.LAB_DISSOLVED, lab, None, calls)
        self.assertEqual([c[0] for c in calls.mock_calls], ["revoke", "audit", "deliver"])
        calls.deliver.assert_called_once_with(self.ctx, "LAB_DISSOLVED", "LAB", 2, {4}, "1:dissolved")
