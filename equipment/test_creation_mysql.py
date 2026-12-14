from dataclasses import replace
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from . import services
from .models import Equipment, EquipmentCategory, EquipmentPolicyRequest


class CreationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create(username="creator")
        self.lab = Lab.objects.create(name="Lab", created_by=self.user)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab, role="LEADER")
        self.ctx = OperationContext(
            self.user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, timezone.now(), "create", "create", None,
        )
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Open", requires_qualification=False, policy_version=7,
        )

    def second(self, active=True):
        user = User.objects.create(username="second", is_active=active)
        LabMembership.objects.create(user=user, lab=self.lab, role="LEADER")
        return replace(self.ctx, actor_id=user.pk)

    def create(self, **kwargs):
        values = dict(ctx=self.ctx, name="New", requires_qualification=False, reason="New lab")
        return services.create_category(**(values | kwargs))

    def add(self, **kwargs):
        values = dict(ctx=self.ctx, category_id=self.category.pk, name="New", asset_code="A1", reason="New lab")
        return services.add_equipment(**(values | kwargs))

    def approve(self, req, ctx):
        return services.approve_creation_request(ctx=ctx, request_id=req.pk)

    def test_qualified_category_and_equipment_are_direct_even_with_two_leaders(self):
        self.second()
        with business_transaction():
            category = self.create(requires_qualification=True, training_requirement="Training")
            equipment = self.add(category_id=category.pk, model="X")
        self.assertEqual(category.approval_mode, "AUTO")
        self.assertEqual(category.training_requirement, "Training")
        self.assertEqual((equipment.category_id, equipment.lab_id, equipment.model), (category.pk, self.lab.pk, "X"))
        self.assertEqual((equipment.status, equipment.booking_open), ("AVAILABLE", True))
        self.assertFalse(EquipmentPolicyRequest.objects.exists())

    def test_sole_leader_direct_both(self):
        with business_transaction():
            category = self.create(approval_mode="MANUAL")
            equipment = self.add(category_id=category.pk)
        self.assertFalse(category.requires_qualification)
        self.assertEqual(category.approval_mode, "MANUAL")
        self.assertTrue(Equipment.objects.filter(pk=equipment.pk, category=category).exists())
        self.assertFalse(EquipmentPolicyRequest.objects.exists())

    def test_disabled_second_leader_still_counts_and_old_request_never_self_approved(self):
        other = self.second(active=False)
        with business_transaction():
            request = self.add()
            self.assertEqual(request.status, "PENDING")
            LabMembership.objects.filter(user_id=other.actor_id).update(role="MEMBER")
            with self.assertRaises(AccessDenied):
                self.approve(request, self.ctx)
        self.assertFalse(Equipment.objects.exists())

    def test_cross_approval_creates_only_once(self):
        other = self.second()
        with business_transaction():
            category = self.create(approval_mode="MANUAL")
            item = self.add(location="Room")
            self.assertEqual(item.expected_category_version, 7)
            self.assertEqual(category.requested_by_id, self.user.pk)
            self.assertFalse(EquipmentCategory.objects.filter(name="New").exists())
            self.assertFalse(Equipment.objects.exists())
            for request in (category, item):
                self.assertIsNone(request.target_id)
                with self.assertRaises(AccessDenied):
                    self.approve(request, self.ctx)
                result = self.approve(request, other)
                self.assertEqual(result.status, "APPROVED")
                request.refresh_from_db()
                self.assertEqual((request.reviewed_by_id, request.reviewed_at), (other.actor_id, other.now))
                with self.assertRaises(StateConflict):
                    self.approve(request, other)
        self.assertEqual(EquipmentCategory.objects.get(pk=category.target_id).approval_mode, "MANUAL")
        self.assertEqual(Equipment.objects.get(pk=item.target_id).location, "Room")

    def test_rejection_requires_other_leader_and_reason(self):
        other = self.second()
        with business_transaction():
            req = self.create()
            for actor, reason, error in [(self.ctx, "No", AccessDenied), (other, " ", InvalidInput)]:
                with self.assertRaises(error):
                    services.reject_creation_request(ctx=actor, request_id=req.pk, reason=reason)
            services.reject_creation_request(ctx=other, request_id=req.pk, reason="No")
            with self.assertRaises(StateConflict):
                self.approve(req, other)
        req.refresh_from_db()
        self.assertEqual((req.status, req.review_reason, req.target_id), ("REJECTED", "No", None))

    def test_stale_category_or_lost_qualification_exemption_invalidates(self):
        other = self.second()
        with business_transaction():
            first = self.add()
            EquipmentCategory.objects.filter(pk=self.category.pk).update(policy_version=8)
            self.assertEqual(self.approve(first, other).status, "INVALIDATED")
            second = self.add()
            EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
            self.assertEqual(self.approve(second, other).status, "INVALIDATED")
        self.assertFalse(Equipment.objects.exists())

    def test_loss_of_authority_invalidates_even_after_restoration(self):
        other = self.second()
        with business_transaction():
            req = self.add()
            self.member.role = "MEMBER"
            self.member.save()
            self.assertEqual(self.approve(req, other).status, "INVALIDATED")
            self.member.role = "LEADER"
            self.member.save()
            with self.assertRaises(StateConflict):
                self.approve(req, other)

    def test_revocation_hook_invalidates_only_lost_requester(self):
        other = self.second()
        with business_transaction():
            first = self.create()
            second = self.add(ctx=other)
            self.user.is_active = False
            self.user.save()
            services.invalidate_creation_requests(lab_id=self.lab.pk, requester_user_id=self.user.pk)
            self.user.is_active = True
            self.user.save()
            with self.assertRaises(StateConflict):
                self.approve(first, other)
        second.refresh_from_db()
        self.assertEqual(second.status, "PENDING")

    def test_asset_exact_comparison_and_archived_conflict(self):
        with business_transaction():
            item = self.add()
            Equipment.objects.filter(pk=item.pk).update(status="ARCHIVED", booking_open=False)
            with self.assertRaises(StateConflict):
                self.add()
            self.add(asset_code="a1")
            self.add(asset_code="Á1")
        self.assertEqual(Equipment.objects.count(), 3)

    def test_asset_taken_after_submission_preserves_pending(self):
        other = self.second()
        with business_transaction():
            req = self.add()
            Equipment.objects.create(lab=self.lab, category=self.category, asset_code="A1", name="Taken")
            with self.assertRaises(StateConflict):
                self.approve(req, other)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

    def test_invalid_inputs(self):
        with business_transaction():
            for value in [" A", "A ", "", "A" * 65, 1]:
                with self.assertRaises(InvalidInput):
                    self.add(asset_code=value)
            for args in (dict(requires_qualification=0), dict(name=" "), dict(reason=" "),
                         dict(approval_mode="auto"), dict(training_requirement="x" * 2001)):
                with self.assertRaises(InvalidInput):
                    self.create(**args)
        self.assertFalse(Equipment.objects.exists())

    def test_scope_and_current_leader_required(self):
        other = self.second()
        lab = Lab.objects.create(name="Elsewhere", created_by=self.user)
        foreign = EquipmentCategory.objects.create(name="Other", lab=lab)
        with business_transaction():
            with self.assertRaises(ResourceNotFound):
                self.add(category_id=foreign.pk)
            req = self.add()
            LabMembership.objects.create(user_id=other.actor_id, lab=lab, role="LEADER")
            with self.assertRaises(ResourceNotFound):
                self.approve(req, replace(other, lab_id=lab.pk))
            LabMembership.objects.filter(user_id=other.actor_id).update(role="MEMBER")
            with self.assertRaises(AccessDenied):
                self.approve(req, other)
            with self.assertRaises(AccessDenied):
                self.create(ctx=other)

    def test_stored_changes_are_revalidated(self):
        other = self.second()
        with business_transaction():
            req = self.add()
            for fields in ({"booking_open": False}, {"asset_code": " "}, {"category_id": True}):
                EquipmentPolicyRequest.objects.filter(pk=req.pk).update(
                    proposed_changes=req.proposed_changes | fields,
                )
                with self.assertRaises(InvalidInput):
                    self.approve(req, other)
        self.assertFalse(Equipment.objects.exists())

    def test_savepoint_rollback_keeps_outer_work(self):
        other = self.second()
        with business_transaction():
            req = self.add()
            with patch.object(EquipmentPolicyRequest, "save", side_effect=IntegrityError()), self.assertRaises(
                IntegrityError
            ):
                self.approve(req, other)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.assertFalse(Equipment.objects.exists())

    def test_public_transaction_and_outer_rollback(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.create()
        with self.assertRaises(StateConflict), business_transaction():
            self.add()
            raise StateConflict()
        self.assertFalse(Equipment.objects.exists())

    def test_database_rejects_invalid_request_shape(self):
        self.second()
        with business_transaction():
            req = self.create()
            for changes in (dict(status="approved"), dict(target_type="EQUIPMENT"), dict(request_type="OTHER"),
                            dict(status="APPROVED"), dict(expected_category_version=3)):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    EquipmentPolicyRequest.objects.filter(pk=req.pk).update(**changes)

    def test_reject_none_never_takes_approval_path(self):
        other = self.second()
        with business_transaction():
            req = self.add()
            with self.assertRaises(InvalidInput):
                services.reject_creation_request(ctx=other, request_id=req.pk, reason=None)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.assertFalse(Equipment.objects.exists())

    def test_different_lab_can_reuse_code(self):
        foreign = Lab.objects.create(name="Other lab", created_by=self.user)
        category = EquipmentCategory.objects.create(lab=foreign, name="Other")
        Equipment.objects.create(lab=foreign, category=category, asset_code="A1", name="Other")
        with business_transaction():
            item = self.add()
        self.assertEqual(item.lab_id, self.lab.pk)

    def test_category_payload_cannot_change_policy_or_internal_fields(self):
        other = self.second()
        with business_transaction():
            req = self.create()
            for changes in ({"requires_qualification": True}, {"policy_version": 3}, {"approval_mode": "manual"}):
                EquipmentPolicyRequest.objects.filter(pk=req.pk).update(
                    proposed_changes=req.proposed_changes | changes,
                )
                with self.assertRaises(InvalidInput):
                    self.approve(req, other)
        self.assertFalse(EquipmentCategory.objects.filter(name="New").exists())

    def test_active_requester_cannot_be_invalidated_by_hook(self):
        self.second()
        with business_transaction():
            req = self.create()
            count = services.invalidate_creation_requests(lab_id=self.lab.pk, requester_user_id=self.user.pk)
        self.assertEqual(count, 0)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
