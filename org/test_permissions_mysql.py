from datetime import timedelta

from django.contrib.auth.models import Group
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from common.exceptions import AccessDenied, ResourceNotFound
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.permissions import require_active_lab, require_lab_leader, require_lab_member
from org.selectors import (
    get_effective_leader_count,
    get_effective_leader_user_ids,
    get_formal_leader_count,
)
from tests.mysql import MySQLTransactionTestCase


class OrgPermissionMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(
            User, Group, User.groups.through, Lab, LabMembership, LabCreationRequest, LabJoinRequest
        )
        self.leader = User.objects.create_user(username="leader")
        self.other_leader = User.objects.create_user(username="other-leader")
        self.member = User.objects.create_user(
            username="member", is_staff=True, is_superuser=True
        )
        self.member.groups.add(Group.objects.create(name=LabMembership.Role.LEADER))
        self.lab = Lab.objects.create(name="Materials Lab", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Optics Lab", created_by=self.member)
        self.leadership = LabMembership.objects.create(
            user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER
        )
        self.other_leadership = LabMembership.objects.create(
            user=self.other_leader, lab=self.lab, role=LabMembership.Role.LEADER
        )
        self.membership = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.leadership_in_other_lab = LabMembership.objects.create(
            user=self.member, lab=self.other_lab, role=LabMembership.Role.LEADER
        )

    def assert_leader_counts(self, lab_id, *, formal, effective):
        self.assertEqual(get_formal_leader_count(lab_id), formal)
        self.assertEqual(get_effective_leader_count(lab_id), effective)
        self.assertEqual(len(get_effective_leader_user_ids(lab_id)), effective)

    def assert_membership_hidden(self, user_id, lab_id):
        for require in (require_lab_member, require_lab_leader):
            with self.subTest(require=require.__name__):
                with self.assertRaises(ResourceNotFound) as caught:
                    require(user_id, lab_id)
                self.assertEqual(caught.exception.code, "RESOURCE_NOT_FOUND")

    def test_membership_and_leadership_are_scoped_to_the_lab(self):
        self.assertEqual(require_active_lab(self.lab.pk), self.lab)
        membership = require_lab_member(self.member.pk, self.lab.pk)
        self.assertEqual(membership, self.membership)
        self.assertEqual(membership.user_id, self.member.pk)
        self.assertEqual(membership.lab_id, self.lab.pk)
        self.assertEqual(membership.role, LabMembership.Role.MEMBER)
        self.assertEqual(membership.status, LabMembership.Status.ACTIVE)
        self.assertEqual(require_lab_member(self.leader.pk, self.lab.pk), self.leadership)
        self.assertEqual(require_lab_leader(self.leader.pk, self.lab.pk), self.leadership)
        self.assertEqual(
            require_lab_leader(self.member.pk, self.other_lab.pk), self.leadership_in_other_lab
        )
        with self.assertRaises(AccessDenied) as caught:
            require_lab_leader(self.member.pk, self.lab.pk)
        self.assertEqual(caught.exception.code, "PERMISSION_DENIED")
        self.assert_leader_counts(self.lab.pk, formal=2, effective=2)
        self.assert_leader_counts(self.other_lab.pk, formal=1, effective=1)

    def test_missing_ids_and_non_members_cannot_access_lab_scope(self):
        missing_user_id = self.member.pk + 1
        missing_lab_id = self.other_lab.pk + 1
        self.assert_membership_hidden(missing_user_id, self.lab.pk)
        self.assert_membership_hidden(self.leader.pk, missing_lab_id)
        self.assert_membership_hidden(self.leader.pk, self.other_lab.pk)
        with self.assertRaises(ResourceNotFound):
            require_active_lab(missing_lab_id)
        self.assert_leader_counts(missing_lab_id, formal=0, effective=0)

    def test_login_lock_keeps_permissions_but_disabling_revokes_them(self):
        User.objects.filter(pk=self.leader.pk).update(
            failed_login_count=5, locked_until=timezone.now() + timedelta(minutes=10)
        )
        self.assertEqual(require_lab_member(self.leader.pk, self.lab.pk), self.leadership)
        self.assertEqual(require_lab_leader(self.leader.pk, self.lab.pk), self.leadership)
        self.assert_leader_counts(self.lab.pk, formal=2, effective=2)

        User.objects.filter(pk=self.other_leader.pk).update(is_active=False)
        self.assert_membership_hidden(self.other_leader.pk, self.lab.pk)
        self.assert_leader_counts(self.lab.pk, formal=2, effective=1)

        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        self.assert_membership_hidden(self.leader.pk, self.lab.pk)
        self.assert_leader_counts(self.lab.pk, formal=2, effective=0)

    def test_admin_membership_is_counted_formally_but_grants_no_access(self):
        admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        LabMembership.objects.create(user=admin, lab=self.lab, role=LabMembership.Role.LEADER)

        self.assert_membership_hidden(admin.pk, self.lab.pk)
        self.assert_leader_counts(self.lab.pk, formal=3, effective=2)

    def test_archived_lab_is_unavailable_even_with_active_membership_rows(self):
        Lab.objects.filter(pk=self.lab.pk).update(
            status=Lab.Status.ARCHIVED, archived_at=timezone.now()
        )

        with self.assertRaises(ResourceNotFound):
            require_active_lab(self.lab.pk)
        self.assert_membership_hidden(self.leader.pk, self.lab.pk)
        self.assert_leader_counts(self.lab.pk, formal=2, effective=0)
        self.assert_leader_counts(self.other_lab.pk, formal=1, effective=1)

    def test_demotion_is_reflected_in_the_next_query(self):
        previous_membership = require_lab_leader(self.leader.pk, self.lab.pk)
        LabMembership.objects.filter(pk=previous_membership.pk).update(role=LabMembership.Role.MEMBER)

        current_membership = require_lab_member(self.leader.pk, self.lab.pk)
        self.assertEqual(current_membership.pk, previous_membership.pk)
        self.assertEqual(previous_membership.role, LabMembership.Role.LEADER)
        self.assertEqual(current_membership.role, LabMembership.Role.MEMBER)
        with self.assertRaises(AccessDenied):
            require_lab_leader(self.leader.pk, self.lab.pk)
        self.assert_leader_counts(self.lab.pk, formal=1, effective=1)

    def test_ended_leadership_does_not_transfer_to_new_membership(self):
        previous_membership = require_lab_leader(self.member.pk, self.other_lab.pk)
        LabMembership.objects.filter(pk=previous_membership.pk).update(
            status=LabMembership.Status.ENDED, active_marker=None, ended_at=timezone.now()
        )
        self.assert_membership_hidden(self.member.pk, self.other_lab.pk)
        self.assert_leader_counts(self.other_lab.pk, formal=0, effective=0)

        new_membership = LabMembership.objects.create(user=self.member, lab=self.other_lab)
        current_membership = require_lab_member(self.member.pk, self.other_lab.pk)
        self.assertNotEqual(previous_membership.pk, current_membership.pk)
        self.assertEqual(current_membership, new_membership)
        self.assertEqual(current_membership.status, LabMembership.Status.ACTIVE)
        with self.assertRaises(AccessDenied):
            require_lab_leader(self.member.pk, self.other_lab.pk)
        self.assert_leader_counts(self.other_lab.pk, formal=0, effective=0)

    def test_queries_leave_business_records_unchanged(self):
        models = (User, Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        before = {model: list(model.objects.order_by("pk").values()) for model in models}

        with CaptureQueriesContext(connection) as queries:
            require_active_lab(self.lab.pk)
            require_lab_member(self.member.pk, self.lab.pk)
            require_lab_leader(self.leader.pk, self.lab.pk)
            self.assert_membership_hidden(self.leader.pk, self.other_lab.pk)
            with self.assertRaises(AccessDenied):
                require_lab_leader(self.member.pk, self.lab.pk)
            self.assert_leader_counts(self.lab.pk, formal=2, effective=2)

        self.assertTrue(queries)
        for query in queries:
            sql = query["sql"].lstrip().upper()
            self.assertTrue(sql.startswith("SELECT "), sql)
            self.assertNotIn("FOR UPDATE", sql)
        after = {model: list(model.objects.order_by("pk").values()) for model in models}
        self.assertEqual(after, before)

    def assert_recipient_ids(self, lab_id, expected):
        result = get_effective_leader_user_ids(lab_id)
        self.assertIs(type(result), list)
        self.assertTrue(all(type(user_id) is int for user_id in result))
        self.assertEqual(result, expected)
        self.assertEqual(len(result), get_effective_leader_count(lab_id))

    def test_recipient_ids_are_user_keys_in_ascending_order(self):
        # 反序创建关系，并显式使用不同的关系主键，避免 User/关系 ID 偶然相等。
        earlier = User.objects.create_user(username="earlier-recipient")
        later = User.objects.create_user(username="later-recipient")
        next_membership_id = LabMembership.objects.order_by("-pk").first().pk + later.pk + 10
        later_membership = LabMembership.objects.create(
            pk=next_membership_id, user=later, lab=self.lab, role=LabMembership.Role.LEADER
        )
        earlier_membership = LabMembership.objects.create(
            pk=next_membership_id + 1, user=earlier, lab=self.lab, role=LabMembership.Role.LEADER
        )
        self.assertNotEqual(earlier_membership.pk, earlier.pk)
        self.assertNotEqual(later_membership.pk, later.pk)
        self.assert_recipient_ids(
            self.lab.pk, [self.leader.pk, self.other_leader.pk, earlier.pk, later.pk]
        )
        self.assert_recipient_ids(self.other_lab.pk, [self.member.pk])

    def test_recipients_exclude_disabled_and_admin_but_keep_login_locked_leader(self):
        User.objects.filter(pk=self.leader.pk).update(
            failed_login_count=5, locked_until=timezone.now() + timedelta(minutes=10)
        )
        User.objects.filter(pk=self.other_leader.pk).update(is_active=False)
        admin = User.objects.create_user(username="recipient-admin", account_type=User.AccountType.ADMIN)
        LabMembership.objects.create(user=admin, lab=self.lab, role=LabMembership.Role.LEADER)
        self.assert_recipient_ids(self.lab.pk, [self.leader.pk])
        self.assertEqual(get_formal_leader_count(self.lab.pk), 3)

    def test_recipient_queries_reflect_demotion_and_ended_membership_immediately(self):
        previous = get_effective_leader_user_ids(self.lab.pk)
        self.assertEqual(previous, [self.leader.pk, self.other_leader.pk])
        LabMembership.objects.filter(pk=self.leadership.pk).update(role=LabMembership.Role.MEMBER)
        self.assert_recipient_ids(self.lab.pk, [self.other_leader.pk])
        LabMembership.objects.filter(pk=self.other_leadership.pk).update(
            status=LabMembership.Status.ENDED, active_marker=None, ended_at=timezone.now()
        )
        self.assert_recipient_ids(self.lab.pk, [])
        LabMembership.objects.create(user=self.other_leader, lab=self.lab)
        self.assert_recipient_ids(self.lab.pk, [])
        self.assertEqual(previous, [self.leader.pk, self.other_leader.pk])

    def test_missing_archived_and_leaderless_labs_have_no_recipients(self):
        self.assert_recipient_ids(self.other_lab.pk + 1, [])
        empty_lab = Lab.objects.create(name="Leaderless", created_by=self.member)
        LabMembership.objects.create(user=self.member, lab=empty_lab)
        self.assert_recipient_ids(empty_lab.pk, [])
        Lab.objects.filter(pk=self.lab.pk).update(
            status=Lab.Status.ARCHIVED, archived_at=timezone.now()
        )
        self.assert_recipient_ids(self.lab.pk, [])
        self.assertEqual(get_formal_leader_count(self.lab.pk), 2)

    def test_recipient_query_only_selects_without_locks_or_business_writes(self):
        models = (User, Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        before = {model: list(model.objects.order_by("pk").values()) for model in models}
        with CaptureQueriesContext(connection) as queries:
            result = get_effective_leader_user_ids(self.lab.pk)
        self.assertEqual(result, [self.leader.pk, self.other_leader.pk])
        self.assertEqual(len(queries), 1)
        sql = queries[0]["sql"].lstrip().upper()
        self.assertTrue(sql.startswith("SELECT "), sql)
        self.assertNotIn("FOR UPDATE", sql)
        with CaptureQueriesContext(connection) as evaluation_queries:
            self.assertEqual(list(result), result)
        self.assertEqual(len(evaluation_queries), 0)
        after = {model: list(model.objects.order_by("pk").values()) for model in models}
        self.assertEqual(after, before)

    def test_recipient_database_exception_is_not_converted_to_an_empty_list(self):
        failure = OperationalError("database unavailable")

        def fail_query(execute, sql, params, many, context):
            raise failure

        with connection.execute_wrapper(fail_query):
            with self.assertRaises(OperationalError) as caught:
                get_effective_leader_user_ids(self.lab.pk)
        self.assertIs(caught.exception, failure)
