from contextlib import nullcontext
from unittest.mock import patch

from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import RequestContext
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict

from . import governance as service
from . import governance_queries as queries
from .models import LabMembership


class GovernanceRules(SimpleTestCase):
    def setUp(self):
        self.ctx = RequestContext(2, "x" * 32, "governance", None)
        self.args = dict(ctx=self.ctx, lab_id=3, membership_id=4)
        self.member = LabMembership(pk=4, user_id=2, lab_id=3)
        self.now = timezone.now()

    def test_all_writes_require_common_lock(self):
        for operation in (service.appoint_lab_leader, service.dismiss_lab_leader,
                          service.exit_lab, service.remove_lab_member):
            with self.subTest(operation=operation), self.assertRaises(TransactionManagementError):
                operation(**self.args)

    def test_invalid_scope_before_queries(self):
        with patch.object(service, "business_savepoint", side_effect=nullcontext):
            for field in ("lab_id", "membership_id"):
                for value in (None, False, 0, -1, 2**63, "4"):
                    with self.subTest(field=field, value=value), self.assertRaises(InvalidInput):
                        service.appoint_lab_leader(**(self.args | {field: value}))
            with self.assertRaises(InvalidInput):
                service.exit_lab(**(self.args | dict(ctx={"actor_id": 2})))
        with self.assertRaises(InvalidInput):
            queries.list_leader_targets(ctx=self.ctx, lab_id=None)
        with self.assertRaises(InvalidInput):
            queries.list_my_membership_history(ctx={"actor_id": 2})

    def locked_member(self):
        self.enterContext(patch.object(service, "business_savepoint", side_effect=nullcontext))
        self.enterContext(patch.object(service, "_locked_target", return_value=(self.member, self.now)))
        return self.enterContext(patch.object(self.member, "save"))

    def test_wrong_role_does_not_write_or_touch_usage(self):
        save = self.locked_member()
        with self.assertRaises(StateConflict):
            service.dismiss_lab_leader(**self.args)
        self.member.role = LabMembership.Role.LEADER
        with patch.object(service, "has_active_usage_for_member") as usage:
            for operation in (service.appoint_lab_leader, service.exit_lab, service.remove_lab_member):
                with self.subTest(operation=operation), self.assertRaises(StateConflict):
                    operation(**self.args)
            usage.assert_not_called()
        save.assert_not_called()

    def test_zero_effective_after_dismissal_even_with_formal_leader(self):
        save = self.locked_member()
        self.member.role = LabMembership.Role.LEADER
        with (
            patch.object(service, "get_formal_leader_count", return_value=1) as formal,
            patch.object(service, "get_effective_leader_count", return_value=0) as effective,
            self.assertRaises(StateConflict),
        ):
            service.dismiss_lab_leader(**self.args)
        save.assert_called_once_with(update_fields=["role"])
        formal.assert_called_once_with(3)
        effective.assert_called_once_with(3)

    def test_owner_and_actual_occupation(self):
        save = self.locked_member()
        with patch.object(service, "has_active_usage_for_member", return_value=True) as usage:
            with self.assertRaises(StateConflict):
                service.exit_lab(**self.args)
            self.member.user_id = 7
            with self.assertRaises(ResourceNotFound):
                service.exit_lab(**self.args)
            usage.assert_called_once_with(4)
            with self.assertRaises(StateConflict):
                service.remove_lab_member(**self.args)
        save.assert_not_called()

    def test_end_fields_come_from_service(self):
        save = self.locked_member()
        joined = self.member.joined_at
        with patch.object(service, "has_active_usage_for_member", return_value=False):
            ended = service.exit_lab(**self.args)
        self.assertEqual((ended.status, ended.active_marker, ended.ended_at, ended.end_reason, ended.joined_at),
                         ("ENDED", None, self.now, "LEFT", joined))
        save.assert_called_once_with(update_fields=["status", "active_marker", "ended_at", "end_reason"])

    def test_roster_uses_active_relationships_not_account_enabled_filter(self):
        with (
            patch.object(queries, "require_business_account") as actor,
            patch.object(queries, "require_lab_leader") as leader,
            patch.object(queries, "_active_lab_memberships") as active,
        ):
            actor.return_value.pk = self.ctx.actor_id
            queries.list_current_members(ctx=self.ctx, lab_id=3)
            leader.assert_called_once_with(self.ctx.actor_id, 3)
            active.assert_called_once_with(3)
            active.return_value.filter.assert_called_once_with(user__account_type="BUSINESS")
