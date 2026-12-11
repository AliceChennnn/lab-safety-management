from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase

from common.exceptions import AccessDenied, InvalidInput
from org.models import LabMembership
from org.permissions import (
    ReviewAction,
    SoleLeaderAction,
    is_sole_leader_exception_applicable,
    require_cross_approval,
)


class ApprovalContractTests(SimpleTestCase):
    def test_each_entry_rejects_actions_from_the_other_phase_and_unknown_values(self):
        for check, actor_arg, other_phase in (
            (require_cross_approval, "reviewer_user_id", SoleLeaderAction),
            (is_sole_leader_exception_applicable, "actor_user_id", ReviewAction),
        ):
            for action in (*other_phase, None, "RESERVATION", [], 1):
                with self.subTest(entry=check.__name__, action=action), self.assertRaises(InvalidInput):
                    check(lab_id=1, **{actor_arg: 2}, beneficiary_membership_id=3, action=action)

    def test_actions_require_exactly_the_expected_subject_before_lookup(self):
        for check, actor_arg, actions, requester_actions in (
            (require_cross_approval, "reviewer_user_id", ReviewAction, {
                ReviewAction.POLICY_CHANGE, ReviewAction.CREATE_NO_QUALIFICATION_CATEGORY,
                ReviewAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
            }),
            (is_sole_leader_exception_applicable, "actor_user_id", SoleLeaderAction, {
                SoleLeaderAction.CHANGE_POLICY, SoleLeaderAction.CREATE_NO_QUALIFICATION_CATEGORY,
                SoleLeaderAction.ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY,
            }),
        ):
            for action in actions:
                wrong_subject = (
                    "beneficiary_membership_id" if action in requester_actions else "requester_user_id"
                )
                both_subjects = {"beneficiary_membership_id": 3, "requester_user_id": 2}
                for subjects in ({}, {wrong_subject: 3}, both_subjects):
                    with self.subTest(action=action, subjects=subjects), self.assertRaises(InvalidInput):
                        check(lab_id=1, **{actor_arg: 2}, action=action, **subjects)

    def test_ids_must_be_positive_bigint_primary_keys(self):
        for check, actor_arg, subject_arg, action in (
            (require_cross_approval, "reviewer_user_id",
             "requester_user_id", ReviewAction.POLICY_CHANGE),
            (is_sole_leader_exception_applicable, "actor_user_id", "beneficiary_membership_id",
             SoleLeaderAction.SUBMIT_LEAVE),
        ):
            ids = {"lab_id": 1, actor_arg: 2, subject_arg: 3}
            for field in ids:
                for invalid in (None, True, 0, -1, "3", 3.0, 2**63):
                    with self.subTest(field=field, value=invalid), self.assertRaises(InvalidInput):
                        check(**{**ids, field: invalid}, action=action)

    def test_manual_review_compares_user_ids_without_consulting_leader_counts(self):
        reviewer = LabMembership(user_id=7, role=LabMembership.Role.LEADER)
        with (
            patch("org.permissions.require_lab_leader", return_value=reviewer),
            patch("org.permissions._approval_subject_user_id", side_effect=[7, 8]),
        ):
            with self.assertRaises(AccessDenied):
                require_cross_approval(
                    lab_id=1, reviewer_user_id=7, beneficiary_membership_id=9,
                    action=ReviewAction.RESERVATION,
                )
            self.assertIsNone(require_cross_approval(
                lab_id=1, reviewer_user_id=7, beneficiary_membership_id=10,
                action=ReviewAction.RESERVATION,
            ))

    def test_both_counts_must_equal_one(self):
        leader = LabMembership(user_id=7, role=LabMembership.Role.LEADER)
        for formal, effective in ((1, 0), (0, 1), (2, 1), (1, 2), (1, 1)):
            with (
                self.subTest(formal=formal, effective=effective),
                patch("org.permissions.require_lab_member", return_value=leader),
                patch("org.permissions._approval_subject_user_id", return_value=7),
                patch("org.permissions.get_formal_leader_count", return_value=formal),
                patch("org.permissions.get_effective_leader_count", return_value=effective),
            ):
                self.assertIs(is_sole_leader_exception_applicable(
                    lab_id=1, actor_user_id=7, beneficiary_membership_id=9,
                    action=SoleLeaderAction.SUBMIT_MANUAL_RESERVATION,
                ), (formal, effective) == (1, 1))

    def test_database_failures_propagate_from_actor_and_both_subject_lookups(self):
        leader = LabMembership(user_id=7, role=LabMembership.Role.LEADER)
        failure = OperationalError("database unavailable")
        for check, actor_arg, action, subject in (
            (require_cross_approval, "reviewer_user_id", ReviewAction.LEAVE,
             {"beneficiary_membership_id": 9}),
            (require_cross_approval, "reviewer_user_id", ReviewAction.POLICY_CHANGE,
             {"requester_user_id": 8}),
            (is_sole_leader_exception_applicable, "actor_user_id", SoleLeaderAction.SUBMIT_LEAVE,
             {"beneficiary_membership_id": 9}),
        ):
            for reads in ([failure], [leader, failure]):
                with (
                    self.subTest(action=action, failed_read=len(reads)),
                    patch("django.db.models.QuerySet.get", side_effect=reads),
                    self.assertRaises(OperationalError) as caught,
                ):
                    check(lab_id=1, **{actor_arg: 7}, action=action, **subject)
                self.assertIs(caught.exception, failure)

    def test_database_failure_in_either_count_propagates(self):
        leader = LabMembership(user_id=7, role=LabMembership.Role.LEADER)
        failure = OperationalError("database unavailable")
        for counts in ([failure], [1, failure]):
            with (
                self.subTest(failed_count=len(counts)),
                patch("django.db.models.QuerySet.get", side_effect=[leader, 7]),
                patch("django.db.models.QuerySet.count", side_effect=counts),
                self.assertRaises(OperationalError) as caught,
            ):
                is_sole_leader_exception_applicable(
                    lab_id=1, actor_user_id=7, beneficiary_membership_id=9,
                    action=SoleLeaderAction.SUBMIT_LEAVE,
                )
            self.assertIs(caught.exception, failure)
