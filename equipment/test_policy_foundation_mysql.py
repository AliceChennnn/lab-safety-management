from dataclasses import replace
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, StateConflict
from common.transactions import business_transaction, lock_users
from org.models import Lab, LabMembership
from qualification.lifecycle import (
    CategoryQualificationChanges, invalidate_category_qualifications,
)
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from . import services
from .lifecycle import invalidate_ended_membership_requests
from .models import Equipment, EquipmentCategory, EquipmentPolicyRequest


class PolicyFoundationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.user = User.objects.create(username="foundation-member")
        self.leader = User.objects.create(username="foundation-leader")
        self.lab = Lab.objects.create(name="foundation", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.ctx = OperationContext(self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
                                    timezone.now(), "req", "event", None)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Cat", requires_qualification=True,
            training_requirement="Old training", policy_version=3, training_version=2,
        )

    def policy_request(self, kind="CHANGE_CATEGORY_TRAINING", **kwargs):
        values = dict(
            lab=self.lab, request_type=kind, requested_by=self.user,
            target_type="CATEGORY", target_id=self.category.pk,
            expected_policy_version=3, expected_training_version=2,
            proposed_changes={"training_requirement": "New training"},
            reason="change", created_at=timezone.now(),
        )
        return EquipmentPolicyRequest.objects.create(**(values | kwargs))

    def test_policy_request_types_constraints_and_training_version_binding(self):
        request = self.policy_request()
        self.assertEqual((request.request_type, request.expected_policy_version,
                          request.expected_training_version, request.status),
                         ("CHANGE_CATEGORY_TRAINING", 3, 2, "PENDING"))
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="E1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.policy_request(kind="CHANGE_EQUIPMENT_CATEGORY", expected_policy_version=None)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.policy_request(kind="CHANGE_EQUIPMENT_MODEL", target_type="EQUIPMENT", target_id=equipment.pk,
                                expected_training_version=None, status="APPROVED",
                                reviewed_by=self.user, reviewed_at=self.now, review_reason="")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.policy_request(status="REJECTED", reviewed_by=self.leader, reviewed_at=self.now,
                                review_reason="")

    def test_creation_requests_remain_compatible(self):
        second = User.objects.create(username="second-leader")
        LabMembership.objects.create(user=second, lab=self.lab, role="LEADER")
        with business_transaction():
            category = services.create_category(
                ctx=self.ctx, name="Exempt", requires_qualification=False, reason="new",
            )
            self.assertIsInstance(category, EquipmentPolicyRequest)
            self.assertEqual(category.expected_category_version, None)
            self.assertEqual(category.request_type, "CREATE_NO_QUALIFICATION_CATEGORY")
        with business_transaction():
            approved = services.approve_creation_request(
                ctx=replace(self.ctx, actor_id=second.pk), request_id=category.pk,
            )
        self.assertEqual((approved.status, approved.target_type), ("APPROVED", "CATEGORY"))
        self.assertTrue(EquipmentCategory.objects.filter(pk=approved.target_id, name="Exempt").exists())

    def test_new_policy_kinds_invalidated_when_requester_ends_membership(self):
        old = self.policy_request()
        with business_transaction():
            lock_users(user_ids=[self.user.pk, self.leader.pk])
            now = timezone.now()
            self.member.status = LabMembership.Status.ENDED
            self.member.active_marker = None
            self.member.ended_at = now
            self.member.end_reason = "REMOVED"
            self.member.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))
            changed = invalidate_ended_membership_requests(
                ctx=replace(self.ctx, now=now), membership_id=self.member.pk,
            )
        self.assertEqual(changed, [old.pk])
        old.refresh_from_db()
        self.assertEqual(old.status, "INVALIDATED")
        with business_transaction():
            again = invalidate_ended_membership_requests(
                ctx=replace(self.ctx, now=now), membership_id=self.member.pk,
            )
        self.assertFalse(again)

    def test_archive_requires_available_state_and_no_actual_occupation(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="A1")
        reservation = Reservation.objects.create(
            membership=self.member, equipment=equipment,
            start_at=self.now, end_at=self.now + timedelta(hours=1),
            effective_end_at=self.now + timedelta(hours=1), status="IN_USE",
            approval_method="AUTO", lab_name_snapshot="foundation", equipment_name_snapshot="E",
        )
        usage = UsageRecord.objects.create(reservation=reservation, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=equipment, usage=usage)
        with business_transaction(), self.assertRaises(StateConflict):
            services.archive_equipment(ctx=self.ctx, equipment_id=equipment.pk)
        ActiveUsage.objects.all().delete()
        with business_transaction(), self.assertRaises(StateConflict):
            services.archive_equipment(ctx=self.ctx, equipment_id=equipment.pk)
        usage.delete()
        reservation.delete()
        with business_transaction():
            equipment.status = Equipment.Status.FAULTED
            equipment.booking_open = False
            equipment.save(update_fields=("status", "booking_open"))
        with business_transaction(), self.assertRaises(StateConflict):
            services.archive_equipment(ctx=self.ctx, equipment_id=equipment.pk)
        with business_transaction():
            equipment.status = Equipment.Status.AVAILABLE
            equipment.save(update_fields=("status",))
        with business_transaction(), self.assertRaises(AccessDenied):
            services.archive_equipment(ctx=OperationContext(
                self.user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk, self.now, "r", "e", None,
            ), equipment_id=equipment.pk)
        with business_transaction():
            pk = services.archive_equipment(ctx=self.ctx, equipment_id=equipment.pk)
        equipment.refresh_from_db()
        self.assertEqual((pk, equipment.status, equipment.booking_open), (equipment.pk, "ARCHIVED", False))
        with business_transaction(), self.assertRaises(StateConflict):
            services.archive_equipment(ctx=self.ctx, equipment_id=equipment.pk)

    def test_category_invalidation_skips_unmaterialized_due_and_keeps_history(self):
        category2 = EquipmentCategory.objects.create(lab=self.lab, name="Keep")
        active = Qualification.objects.create(
            membership=self.member, category=self.category, status="ACTIVE", active_marker=1,
            valid_from=self.now - timedelta(days=2), granted_by=self.leader,
            granted_at=self.now - timedelta(days=2), trainer="t", training_date=self.now.date(),
            training_evidence="ev", training_version=2, lab_name_snapshot="l", category_name_snapshot="c",
        )
        due_user = User.objects.create(username="due-user")
        due_member = LabMembership.objects.create(user=due_user, lab=self.lab)
        due = Qualification.objects.create(
            membership=due_member, category=self.category, status="ACTIVE", active_marker=1,
            valid_from=self.now - timedelta(days=2), expires_at=self.now,
            granted_by=self.leader, granted_at=self.now - timedelta(days=2), trainer="t",
            training_date=self.now.date(), training_evidence="ev", training_version=1,
            lab_name_snapshot="l", category_name_snapshot="c",
        )
        pending = QualificationRequest.objects.create(
            requested_by=self.user, beneficiary_membership=self.member, category=self.category,
            trainer="t", training_date=self.now.date(), training_evidence="ev",
            expected_training_version=2,
        )
        other = Qualification.objects.create(
            membership=self.member, category=category2, status="ACTIVE", active_marker=1,
            valid_from=self.now - timedelta(days=2), granted_by=self.leader,
            granted_at=self.now - timedelta(days=2), trainer="t", training_date=self.now.date(),
            training_evidence="ev", training_version=1, lab_name_snapshot="l", category_name_snapshot="c2",
        )
        with business_transaction(), self.assertRaises(StateConflict):
            invalidate_category_qualifications(ctx=self.ctx, category_id=self.category.pk)
        due.refresh_from_db()
        active.refresh_from_db()
        self.assertEqual((due.status, active.status), ("ACTIVE", "ACTIVE"))
        with business_transaction():
            due.status = "EXPIRED"
            due.active_marker = None
            due.invalidated_at = due.expires_at
            due.invalidated_reason = "EXPIRED"
            due.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
            changes = invalidate_category_qualifications(ctx=self.ctx, category_id=self.category.pk)
        self.assertEqual(changes, CategoryQualificationChanges(frozenset({active.pk}), frozenset({pending.pk})))
        for row in (due, active, pending, other):
            row.refresh_from_db()
        self.assertEqual((due.status, due.invalidated_reason), ("EXPIRED", "EXPIRED"))
        self.assertEqual((active.status, active.active_marker, active.invalidated_at,
                          active.invalidated_reason, active.training_version),
                         ("INVALIDATED", None, self.ctx.now, "POLICY_CHANGED", 2))
        self.assertEqual((pending.status, pending.invalidated_reason), ("INVALIDATED", "POLICY_CHANGED"))
        self.assertEqual(other.status, "ACTIVE")