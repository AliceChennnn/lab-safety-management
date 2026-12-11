from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase

from common.exceptions import AccessDenied, ResourceNotFound
from org.models import Lab, LabMembership
from org.permissions import require_active_lab, require_lab_leader, require_lab_member
from org.selectors import get_effective_leader_count, get_formal_leader_count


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
