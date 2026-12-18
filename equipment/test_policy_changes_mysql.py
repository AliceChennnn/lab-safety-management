from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, StateConflict
from common.transactions import business_transaction
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from tests.mysql import BusinessMySQLTestCase

from . import policy
from .models import Equipment, EquipmentCategory


class PolicyChangeTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create(username="policy-user")
        self.leader = User.objects.create(username="policy-leader")
        self.lab = Lab.objects.create(name="policy", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        self.leader_membership = LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.now = timezone.now()
        self.ctx = OperationContext(self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
                                    self.now, "req", "event", None)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Cat", requires_qualification=True,
            approval_mode="AUTO", training_requirement="Old", policy_version=2, training_version=3,
        )

    def second_leader(self):
        user = User.objects.create(username="second-leader")
        LabMembership.objects.create(user=user, lab=self.lab, role="LEADER")
        return replace(self.ctx, actor_id=user.pk)

    def test_training_change_requires_cross_approval_and_invalidates_only_target_category(self):
        second = self.second_leader()
        active = Qualification.objects.create(
            membership=self.member, category=self.category, status="ACTIVE", active_marker=1,
            valid_from=self.now - timedelta(days=1), granted_by=self.leader,
            granted_at=self.now - timedelta(days=1), trainer="t", training_date=self.now.date(),
            training_evidence="e", training_version=3, lab_name_snapshot="l", category_name_snapshot="c",
        )
        pending = QualificationRequest.objects.create(
            requested_by=self.user, beneficiary_membership=self.member, category=self.category,
            trainer="t", training_date=self.now.date(), training_evidence="e", expected_training_version=3,
        )
        with business_transaction():
            result = policy.submit_policy_change(
                ctx=self.ctx, kind="CHANGE_CATEGORY_TRAINING", target_id=self.category.pk,
                value="New", reason="safety",
            )
            self.assertFalse(result.direct)
            self.assertEqual((result.request.status, result.request.expected_training_version), ("PENDING", 3))
            self.assertEqual((self.category.policy_version, self.category.training_version), (2, 3))
            with self.assertRaises(AccessDenied):
                policy.review_policy_change(ctx=self.ctx, request_id=result.request.pk)
            approved = policy.review_policy_change(ctx=second, request_id=result.request.pk)
            self.assertTrue(approved.changed)
            self.assertEqual(approved.qualification_ids, frozenset({active.pk}))
            self.assertEqual(approved.qualification_request_ids, frozenset({pending.pk}))
            with self.assertRaises(StateConflict):
                policy.review_policy_change(ctx=second, request_id=result.request.pk)
        self.category.refresh_from_db()
        self.assertEqual((self.category.training_requirement, self.category.policy_version,
                          self.category.training_version), ("New", 3, 4))
        active.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual((active.status, active.invalidated_reason, active.training_version),
                         ("INVALIDATED", "POLICY_CHANGED", 3))
        self.assertEqual((pending.status, pending.invalidated_reason), ("INVALIDATED", "POLICY_CHANGED"))

    def test_stale_version_invalidates_request_and_sole_leader_direct_change(self):
        second = self.second_leader()
        with business_transaction():
            submitted = policy.submit_policy_change(
                ctx=self.ctx, kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="manual review",
            )
            EquipmentCategory.objects.filter(pk=self.category.pk).update(policy_version=9)
            stale = policy.review_policy_change(ctx=second, request_id=submitted.request.pk)
            self.assertEqual(stale.request.status, "INVALIDATED")
            self.assertFalse(EquipmentCategory.objects.get(pk=self.category.pk).approval_mode == "MANUAL")
        LabMembership.objects.filter(user_id=second.actor_id).update(role="MEMBER")
        with business_transaction():
            direct = policy.submit_policy_change(
                ctx=self.ctx, kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="sole leader",
            )
            self.assertTrue(direct.direct)
            self.assertIsNone(direct.request)
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("MANUAL", 10))

    def test_equipment_category_and_model_changes_update_equipment_version(self):
        second = self.second_leader()
        other = EquipmentCategory.objects.create(lab=self.lab, name="Other", policy_version=5)
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E",
                                             asset_code="E-1", model="M1", policy_version=1)
        with business_transaction():
            request = policy.submit_policy_change(
                ctx=self.ctx, kind="CHANGE_EQUIPMENT_CATEGORY", target_id=equipment.pk,
                value=other.pk, reason="move",
            ).request
            self.assertEqual((request.expected_policy_version, request.expected_target_category_version), (1, 5))
            policy.review_policy_change(ctx=second, request_id=request.pk)
            model_request = policy.submit_policy_change(
                ctx=self.ctx, kind="CHANGE_EQUIPMENT_MODEL", target_id=equipment.pk,
                value="M2", reason="model safety",
            ).request
            policy.review_policy_change(ctx=second, request_id=model_request.pk)
        equipment.refresh_from_db()
        self.assertEqual((equipment.category_id, equipment.model, equipment.policy_version),
                         (other.pk, "M2", 3))