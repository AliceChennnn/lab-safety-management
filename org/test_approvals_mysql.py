"""ORG 授权契约测试。业务对象、Session、状态转换和审计由各 workflow 集成测试覆盖。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from unittest import SkipTest

from django.db import connection, connections
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from common.exceptions import AccessDenied, ResourceNotFound
from common.models import SystemWriteLock
from common.transactions import business_transaction, lock_users
from org.models import Lab, LabMembership
from org.permissions import (
    ReviewAction,
    SoleLeaderAction,
    is_sole_leader_exception_applicable,
    require_cross_approval,
)


class ApprovalMySQLTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        if connection.vendor != "mysql" or connection.mysql_is_mariadb:
            raise SkipTest("ORG 交叉审批测试需要真实 MySQL。")
        super().setUpClass()

    def setUp(self):
        SystemWriteLock.objects.get_or_create(pk=1)
        self.outsider = User.objects.create_user(username="outside-leader")
        self.leader = User.objects.create_user(username="leader")
        self.member = User.objects.create_user(username="member")
        self.lab = Lab.objects.create(name="Materials", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Optics", created_by=self.outsider)
        self.leadership = LabMembership.objects.create(
            user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER
        )
        self.membership = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.outside_leadership = LabMembership.objects.create(
            user=self.outsider, lab=self.other_lab, role=LabMembership.Role.LEADER
        )

    @contextmanager
    def locked(self):
        with business_transaction():
            lock_users(user_ids=(self.outsider.pk, self.leader.pk, self.member.pk))
            yield

    def review(self, action, reviewer, **subject):
        return require_cross_approval(
            lab_id=self.lab.pk, reviewer_user_id=reviewer.pk, action=action, **subject
        )

    def exception_applies(self, action, actor, **subject):
        return is_sole_leader_exception_applicable(
            lab_id=self.lab.pk, actor_user_id=actor.pk, action=action, **subject
        )

    def set_member_role(self, role):
        LabMembership.objects.filter(pk=self.membership.pk).update(role=role)

    def test_sole_leader_can_use_each_prescribed_direct_action_for_self(self):
        with self.locked():
            for action in (
                SoleLeaderAction.SUBMIT_MANUAL_RESERVATION, SoleLeaderAction.SUBMIT_LEAVE,
                SoleLeaderAction.GRANT_QUALIFICATION, SoleLeaderAction.REGRANT_QUALIFICATION,
            ):
                with self.subTest(action=action):
                    self.assertTrue(self.exception_applies(
                        action, self.leader, beneficiary_membership_id=self.leadership.pk
                    ))
                    self.assertFalse(self.exception_applies(
                        action, self.leader, beneficiary_membership_id=self.membership.pk
                    ))
                    self.assertFalse(self.exception_applies(
                        action, self.member, beneficiary_membership_id=self.membership.pk
                    ))
            for action in (
                SoleLeaderAction.CHANGE_POLICY, SoleLeaderAction.CREATE_NO_QUALIFICATION_CATEGORY,
                SoleLeaderAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
            ):
                with self.subTest(action=action):
                    self.assertTrue(self.exception_applies(
                        action, self.leader, requester_user_id=self.leader.pk
                    ))

    def test_two_leaders_compare_reviewer_with_beneficiary_or_policy_requester(self):
        with self.locked():
            self.set_member_role(LabMembership.Role.LEADER)
            for action in ReviewAction:
                if action in (
                    ReviewAction.POLICY_CHANGE, ReviewAction.CREATE_NO_QUALIFICATION_CATEGORY,
                    ReviewAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
                ):
                    subject = {"requester_user_id": self.leader.pk}
                else:
                    subject = {"beneficiary_membership_id": self.leadership.pk}
                with self.subTest(action=action):
                    self.assertIsNone(self.review(action, self.member, **subject))
                    with self.assertRaises(AccessDenied):
                        self.review(action, self.leader, **subject)
            self.assertFalse(self.exception_applies(
                SoleLeaderAction.CHANGE_POLICY, self.leader, requester_user_id=self.leader.pk
            ))

    def test_disabled_second_leader_prevents_exception_and_cannot_review(self):
        subject = {"beneficiary_membership_id": self.leadership.pk}
        with self.locked():
            self.set_member_role(LabMembership.Role.LEADER)
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            self.assertFalse(self.exception_applies(
                SoleLeaderAction.SUBMIT_LEAVE, self.leader, **subject
            ))
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.LEAVE, self.member, **subject)
            User.objects.filter(pk=self.leader.pk).update(is_active=False)
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.LEAVE, self.leader, **subject)

    def test_login_lock_preserves_counts_and_current_org_role(self):
        with self.locked():
            self.set_member_role(LabMembership.Role.LEADER)
            User.objects.filter(pk=self.member.pk).update(
                locked_until=timezone.now() + timedelta(minutes=5)
            )
            subject = {"beneficiary_membership_id": self.leadership.pk}
            self.assertFalse(self.exception_applies(
                SoleLeaderAction.SUBMIT_LEAVE, self.leader, **subject
            ))
            self.assertIsNone(self.review(ReviewAction.LEAVE, self.member, **subject))
            LabMembership.objects.filter(pk=self.leadership.pk).update(role=LabMembership.Role.MEMBER)
            self.assertTrue(self.exception_applies(
                SoleLeaderAction.SUBMIT_LEAVE, self.member, beneficiary_membership_id=self.membership.pk
            ))

    def test_pending_review_still_requires_another_leader_after_a_committed_demotion(self):
        # 保存的仅是人工审批入口及标识。C 的集成测试须从真实旧待审预约派发该入口。
        subject = {"beneficiary_membership_id": self.leadership.pk}
        with self.locked():
            self.set_member_role(LabMembership.Role.LEADER)
            self.assertIsNone(self.review(ReviewAction.RESERVATION, self.member, **subject))

        def demote_on_another_connection():
            try:
                with business_transaction():
                    lock_users(user_ids=(self.member.pk,))
                    self.set_member_role(LabMembership.Role.MEMBER)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(demote_on_another_connection).result()
        with self.locked():
            with self.assertRaises(AccessDenied):
                self.review(ReviewAction.RESERVATION, self.member, **subject)
            with self.assertRaises(AccessDenied):
                self.review(ReviewAction.RESERVATION, self.leader, **subject)
            self.assertTrue(self.exception_applies(
                SoleLeaderAction.SUBMIT_MANUAL_RESERVATION, self.leader, **subject
            ))

    def test_history_and_rejoin_do_not_reauthorize_an_old_membership(self):
        subject = {"beneficiary_membership_id": self.membership.pk}
        with self.locked():
            self.assertIsNone(self.review(ReviewAction.LEAVE, self.leader, **subject))
            LabMembership.objects.filter(pk=self.membership.pk).update(
                status=LabMembership.Status.ENDED, active_marker=None, ended_at=timezone.now()
            )
            with self.assertRaises(ResourceNotFound):
                self.review(
                    ReviewAction.LEAVE, self.member, beneficiary_membership_id=self.leadership.pk
                )
            LabMembership.objects.create(user=self.member, lab=self.lab)
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.LEAVE, self.leader, **subject)

    def test_reviewer_and_both_kinds_of_subject_are_lab_scoped(self):
        with self.locked():
            with self.assertRaises(ResourceNotFound):
                self.review(
                    ReviewAction.LEAVE, self.outsider, beneficiary_membership_id=self.membership.pk
                )
            with self.assertRaises(ResourceNotFound):
                self.review(
                    ReviewAction.LEAVE, self.leader,
                    beneficiary_membership_id=self.outside_leadership.pk,
                )
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.POLICY_CHANGE, self.leader, requester_user_id=self.outsider.pk)
            with self.assertRaises(AccessDenied):
                self.review(ReviewAction.POLICY_CHANGE, self.leader, requester_user_id=self.member.pk)
            with self.assertRaises(ResourceNotFound):
                self.exception_applies(
                    SoleLeaderAction.CHANGE_POLICY, self.outsider, requester_user_id=self.outsider.pk
                )

    def test_abnormal_admin_leadership_grants_no_authority_and_blocks_exception(self):
        with self.locked():
            self.set_member_role(LabMembership.Role.LEADER)
            User.objects.filter(pk=self.member.pk).update(account_type=User.AccountType.ADMIN)
            subject = {"beneficiary_membership_id": self.leadership.pk}
            self.assertFalse(self.exception_applies(
                SoleLeaderAction.SUBMIT_LEAVE, self.leader, **subject
            ))
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.LEAVE, self.member, **subject)
            with self.assertRaises(ResourceNotFound):
                self.review(ReviewAction.POLICY_CHANGE, self.leader, requester_user_id=self.member.pk)

    def test_archive_revokes_both_paths(self):
        with self.locked():
            Lab.objects.filter(pk=self.lab.pk).update(
                status=Lab.Status.ARCHIVED, archived_at=timezone.now()
            )
            with self.assertRaises(ResourceNotFound):
                self.review(
                    ReviewAction.LEAVE, self.leader, beneficiary_membership_id=self.membership.pk
                )
            with self.assertRaises(ResourceNotFound):
                self.exception_applies(
                    SoleLeaderAction.CHANGE_POLICY, self.leader, requester_user_id=self.leader.pk
                )

    def test_authorization_only_issues_reads_inside_callers_transaction(self):
        with self.locked(), CaptureQueriesContext(connection) as queries:
            result = self.review(
                ReviewAction.LEAVE, self.leader, beneficiary_membership_id=self.membership.pk
            )
            self.assertIsNone(result)
            self.assertTrue(self.exception_applies(
                SoleLeaderAction.CHANGE_POLICY, self.leader, requester_user_id=self.leader.pk
            ))
            with self.assertRaises(AccessDenied):
                self.review(ReviewAction.POLICY_CHANGE, self.leader, requester_user_id=self.leader.pk)
        self.assertTrue(queries)
        for query in queries:
            sql = query["sql"].lstrip().upper()
            self.assertTrue(sql.startswith("SELECT "), sql)
            self.assertNotIn("FOR UPDATE", sql)
