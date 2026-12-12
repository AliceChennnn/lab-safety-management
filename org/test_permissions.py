from unittest.mock import MagicMock, patch

from django.db import OperationalError
from django.test import SimpleTestCase

from common.exceptions import AccessDenied, ResourceNotFound
from org.models import Lab, LabMembership
from org.permissions import require_active_lab, require_lab_leader, require_lab_member
from org.selectors import (
    get_effective_leader_count,
    get_effective_leader_user_ids,
    get_formal_leader_count,
)


class OrgPermissionTests(SimpleTestCase):
    def test_missing_scope_uses_the_same_public_error(self):
        cases = (
            (require_active_lab, (1,), Lab.DoesNotExist),
            (require_lab_member, (1, 1), LabMembership.DoesNotExist),
            (require_lab_leader, (1, 1), LabMembership.DoesNotExist),
        )
        for require, args, missing in cases:
            with self.subTest(require=require.__name__):
                with patch("django.db.models.QuerySet.get", side_effect=missing):
                    with self.assertRaises(ResourceNotFound) as caught:
                        require(*args)
                self.assertEqual(caught.exception.code, "RESOURCE_NOT_FOUND")
                self.assertEqual(caught.exception.safe_message, ResourceNotFound().safe_message)

    def test_leader_check_reuses_the_validated_membership(self):
        membership = LabMembership(user_id=1, lab_id=2, role=LabMembership.Role.LEADER)
        with patch("org.permissions.require_lab_member", return_value=membership) as require_member:
            self.assertIs(require_lab_leader(1, 2), membership)
            require_member.assert_called_once_with(1, 2)

        membership.role = LabMembership.Role.MEMBER
        with patch("org.permissions.require_lab_member", return_value=membership):
            with self.assertRaises(AccessDenied) as caught:
                require_lab_leader(1, 2)
        self.assertEqual(caught.exception.code, "PERMISSION_DENIED")

    def test_database_failures_propagate_from_all_five_functions(self):
        cases = (
            (require_active_lab, (1,), "get"),
            (require_lab_member, (1, 1), "get"),
            (require_lab_leader, (1, 1), "get"),
            (get_formal_leader_count, (1,), "count"),
            (get_effective_leader_count, (1,), "count"),
        )
        for query, args, method in cases:
            with self.subTest(query=query.__name__):
                failure = OperationalError("database unavailable")
                with patch(f"django.db.models.QuerySet.{method}", side_effect=failure):
                    with self.assertRaises(OperationalError) as caught:
                        query(*args)
                self.assertIs(caught.exception, failure)


class EffectiveLeaderRecipientTests(SimpleTestCase):
    def test_count_and_recipients_share_the_same_leader_queryset(self):
        with patch("org.selectors._effective_lab_leaders") as leaders:
            leaders.return_value.count.return_value = 2
            leaders.return_value.order_by.return_value.values_list.return_value = iter([4, 9])
            self.assertEqual(get_effective_leader_count(3), 2)
            result = get_effective_leader_user_ids(3)
            self.assertIs(type(result), list)
            self.assertEqual(result, [4, 9])
            self.assertEqual(leaders.call_args_list, [((3,),), ((3,),)])
            leaders.return_value.order_by.assert_called_once_with("user_id")
            leaders.return_value.order_by.return_value.values_list.assert_called_once_with(
                "user_id", flat=True
            )

    def test_empty_queryset_is_an_evaluated_empty_list(self):
        with patch("org.selectors._effective_lab_leaders") as leaders:
            leaders.return_value.order_by.return_value.values_list.return_value = iter([])
            self.assertEqual(get_effective_leader_user_ids(3), [])

    def test_each_call_queries_again_without_caching(self):
        with patch("org.selectors._effective_lab_leaders") as leaders:
            leaders.return_value.order_by.return_value.values_list.side_effect = (
                iter([4, 9]), iter([9])
            )
            previous = get_effective_leader_user_ids(3)
            self.assertEqual(get_effective_leader_user_ids(3), [9])
            self.assertEqual(previous, [4, 9])
            self.assertEqual(leaders.call_count, 2)

    def test_no_additional_id_validation_is_applied(self):
        for lab_id in (0, -1, None, "3"):
            with self.subTest(lab_id=lab_id), patch(
                "org.selectors._effective_lab_leaders"
            ) as leaders:
                leaders.return_value.order_by.return_value.values_list.return_value = []
                self.assertEqual(get_effective_leader_user_ids(lab_id), [])
                leaders.assert_called_once_with(lab_id)

    def test_database_failure_during_evaluation_propagates_unchanged(self):
        failure = OperationalError("database unavailable")
        rows = MagicMock()
        rows.__iter__.side_effect = failure
        with patch("django.db.models.QuerySet.values_list", return_value=rows):
            with self.assertRaises(OperationalError) as caught:
                get_effective_leader_user_ids(3)
        self.assertIs(caught.exception, failure)
