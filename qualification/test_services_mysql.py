from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Qualification, QualificationRequest
from .selectors import require_qualification_for_interval
from .services import (
    approve_qualification_request,
    grant_qualification,
    reject_qualification_request,
    submit_qualification_request,
)


class QualificationServiceMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.member = User.objects.create(username="member")
        self.leader = User.objects.create(username="leader")
        self.lab = Lab.objects.create(name="Lab", created_by=self.leader)
        self.beneficiary = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.leadership = LabMembership.objects.create(user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Trained category")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="Q-1", name="Device",
        )
        self.member_ctx = OperationContext(
            self.member.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "qual-request", "qual-event", None,
        )
        self.leader_ctx = replace(self.member_ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER)
        self.training = {
            "trainer": "Trainer", "training_date": timezone.localdate(self.now),
            "training_evidence": "Offline training confirmed",
        }

    def submit(self, **changes):
        return submit_qualification_request(**{
            "ctx": self.member_ctx, "category_id": self.category.pk, **self.training, **changes,
        })

    def grant(self, **changes):
        return grant_qualification(**{
            "ctx": self.leader_ctx, "category_id": self.category.pk,
            "beneficiary_membership_id": self.beneficiary.pk, **self.training, **changes,
        })

    def test_application_and_approval_persist_trusted_metadata_and_enable_booking(self):
        end = self.now + timedelta(hours=2)
        with business_transaction():
            request = self.submit(requested_expires_at=end)
        self.assertEqual(request.requested_by_id, self.member.pk)
        self.assertEqual(request.expected_training_version, self.category.training_version)
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)
        with business_transaction():
            approved = approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        request.refresh_from_db()
        grant = request.granted_qualification
        self.assertEqual(approved.pk, request.pk)
        self.assertEqual(request.status, QualificationRequest.Status.APPROVED)
        self.assertEqual(request.reviewed_by_id, self.leader.pk)
        self.assertEqual(grant.membership_id, self.beneficiary.pk)
        self.assertEqual(grant.granted_by_id, self.leader.pk)
        self.assertEqual((grant.valid_from, grant.granted_at), (self.now, self.now))
        self.assertEqual(grant.expires_at, end)
        self.assertEqual((grant.lab_name_snapshot, grant.category_name_snapshot), (self.lab.name, self.category.name))
        require_qualification_for_interval(
            membership_id=self.beneficiary.pk, equipment_id=self.equipment.pk,
            start_at=self.now, end_at=end, now=self.now,
        )

    def test_direct_permanent_grant_to_another_member_by_sole_leader(self):
        with business_transaction():
            grant = self.grant()
        self.assertIsNone(grant.expires_at)
        self.assertEqual(grant.training_version, self.category.training_version)
        self.assertFalse(QualificationRequest.objects.exists())

    def test_sole_formal_and_effective_leader_can_grant_self(self):
        with business_transaction():
            grant = self.grant(beneficiary_membership_id=self.leadership.pk)
        self.assertEqual(grant.membership_id, self.leadership.pk)
        self.assertEqual(grant.granted_by_id, self.leader.pk)

    def test_disabled_second_formal_leader_still_prevents_self_grant(self):
        second = User.objects.create(username="disabled-leader", is_active=False)
        LabMembership.objects.create(user=second, lab=self.lab, role=LabMembership.Role.LEADER)
        with business_transaction(), self.assertRaises(AccessDenied):
            self.grant(beneficiary_membership_id=self.leadership.pk)
        self.assertFalse(Qualification.objects.exists())

    def test_pending_self_application_never_uses_sole_leader_exception(self):
        with business_transaction():
            request = self.submit(ctx=self.leader_ctx)
        with business_transaction(), self.assertRaises(AccessDenied):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)

    def test_manual_rejection_is_terminal_without_grant(self):
        with business_transaction():
            request = self.submit()
            reject_qualification_request(ctx=self.leader_ctx, request_id=request.pk, review_reason="Confirm training")
        request.refresh_from_db()
        self.assertEqual(request.status, QualificationRequest.Status.REJECTED)
        self.assertEqual(request.reviewed_by_id, self.leader.pk)
        self.assertFalse(Qualification.objects.exists())
        with business_transaction(), self.assertRaises(StateConflict):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)

    def test_training_version_changes_cannot_approve_stale_request(self):
        with business_transaction():
            request = self.submit()
        self.category.training_version += 1
        self.category.save(update_fields=["training_version"])
        with business_transaction(), self.assertRaises(StateConflict):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)
        self.assertFalse(Qualification.objects.exists())

    def test_rejoining_does_not_authorize_an_old_membership_application(self):
        with business_transaction():
            request = self.submit()
        self.beneficiary.status = LabMembership.Status.ENDED
        self.beneficiary.active_marker = None
        self.beneficiary.save(update_fields=["status", "active_marker"])
        new_membership = LabMembership.objects.create(user=self.member, lab=self.lab)
        with business_transaction(), self.assertRaises(ResourceNotFound):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.beneficiary_membership_id, self.beneficiary.pk)
        self.assertNotEqual(request.beneficiary_membership_id, new_membership.pk)
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)
        self.assertFalse(Qualification.objects.exists())

    def test_multiple_leaders_can_grant_to_another_member(self):
        second = User.objects.create(username="second-leader")
        LabMembership.objects.create(user=second, lab=self.lab, role=LabMembership.Role.LEADER)
        with business_transaction():
            grant = self.grant(expires_at=self.now + timedelta(days=1))
        self.assertEqual(grant.membership_id, self.beneficiary.pk)
        self.assertEqual(grant.granted_by_id, self.leader.pk)

    def test_approval_revalidates_stored_training_and_expiry(self):
        with business_transaction():
            request = self.submit()
        for changes in (
            {"trainer": " "}, {"training_evidence": "x" * 501},
            {"training_date": timezone.localdate(self.now) + timedelta(days=1)},
            {"requested_expires_at": self.now},
        ):
            with self.subTest(changes=changes):
                QualificationRequest.objects.filter(pk=request.pk).update(**self.training, requested_expires_at=None)
                QualificationRequest.objects.filter(pk=request.pk).update(**changes)
                with business_transaction(), self.assertRaises(StateConflict):
                    approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        self.assertFalse(Qualification.objects.exists())

    def test_first_grant_entry_preserves_existing_history_and_duplicate_requests(self):
        with business_transaction():
            self.submit()
        with business_transaction(), self.assertRaises(StateConflict):
            self.submit()
        with business_transaction():
            grant = self.grant()
        with business_transaction(), self.assertRaises(StateConflict):
            self.grant()
        grant.status = Qualification.Status.EXPIRED
        grant.active_marker = None
        grant.save(update_fields=["status", "active_marker"])
        with business_transaction(), self.assertRaises(StateConflict):
            self.grant()
        self.assertEqual(Qualification.objects.count(), 1)
        grant.refresh_from_db()
        self.assertEqual(grant.status, Qualification.Status.EXPIRED)

    def test_current_member_and_actual_role_are_revalidated(self):
        for changes in ({"ctx": self.member_ctx}, {"ctx": replace(self.leader_ctx, scope=Scope.PLATFORM, lab_id=None)}):
            with self.subTest(changes=changes), business_transaction(), self.assertRaises(AccessDenied):
                self.grant(**changes)
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.grant()
        self.member.is_active = True
        self.member.save(update_fields=["is_active"])
        self.leadership.role = LabMembership.Role.MEMBER
        self.leadership.save(update_fields=["role"])
        with business_transaction(), self.assertRaises(AccessDenied):
            self.grant()

    def test_cross_lab_targets_never_receive_grants(self):
        foreign_lab = Lab.objects.create(name="Foreign", created_by=self.leader)
        foreign = EquipmentCategory.objects.create(lab=foreign_lab, name="Foreign category")
        foreign_member = LabMembership.objects.create(user=self.member, lab=foreign_lab)
        for changes in ({"category_id": foreign.pk}, {"beneficiary_membership_id": foreign_member.pk}):
            with self.subTest(changes=changes), business_transaction(), self.assertRaises(ResourceNotFound):
                self.grant(**changes)
        request = QualificationRequest.objects.create(
            requested_by=self.member, beneficiary_membership=foreign_member, category=foreign,
            expected_training_version=1, **self.training,
        )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)

    def test_invalid_input_and_exempt_category_rejected(self):
        for changes in (
            {"trainer": ""}, {"training_evidence": "x" * 501},
            {"expires_at": self.now}, {"expires_at": self.now.replace(tzinfo=None)},
            {"training_date": self.now}, {"category_id": True},
        ):
            with self.subTest(changes=changes), business_transaction(), self.assertRaises(InvalidInput):
                self.grant(**changes)
        self.category.requires_qualification = False
        self.category.save(update_fields=["requires_qualification"])
        with business_transaction(), self.assertRaises(StateConflict):
            self.grant()

    def test_public_transaction_required_and_outer_rollback_preserves_state(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.submit()
        with self.assertRaises(StateConflict), business_transaction():
            self.grant()
            raise StateConflict()
        self.assertFalse(Qualification.objects.exists())

    def test_request_update_failure_rolls_back_approved_grant(self):
        with business_transaction():
            request = self.submit()
        with (
            patch.object(QualificationRequest, "save", side_effect=IntegrityError("injected update failure")),
            self.assertRaises(IntegrityError), business_transaction(),
        ):
            approve_qualification_request(ctx=self.leader_ctx, request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, QualificationRequest.Status.PENDING)
        self.assertIsNone(request.granted_qualification_id)
        self.assertFalse(Qualification.objects.exists())
