from uuid import uuid4
from dataclasses import replace
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.db.transaction import TransactionManagementError
from django.db.utils import OperationalError
from django.utils import timezone
from datetime import timedelta

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit import services as audit
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, CommitOutcomeUnknown, InvalidInput, PostCommitError, ResourceNotFound, StateConflict,
)
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageRecord
from tests.mysql import BusinessMySQLTestCase

from . import equipment_policy as workflow


class EquipmentPolicyWorkflowTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.actor = User.objects.create_user(username="policy-leader")
        self.lab = Lab.objects.create(name="PolicyLab", created_by=self.actor)
        self.membership = LabMembership.objects.create(user=self.actor, lab=self.lab, role="LEADER")
        self.req_ctx = self.login(self.actor)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Cat", requires_qualification=True,
            approval_mode="AUTO", training_requirement="Old", policy_version=1, training_version=1,
        )

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        login = authenticate_login(
            username=user.username, password=secret, expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def test_sole_leader_direct_policy_change_audits_once_and_bumps_version(self):
        result = workflow.submit_policy_change(
            request_ctx=self.req_ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="manual",
        )
        self.assertTrue(result.changed)
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version,
                          self.category.last_policy_change_reason), ("MANUAL", 2, "manual"))
        log = AuditLog.objects.get(request_id=self.req_ctx.request_id)
        self.assertEqual((log.action, log.target_type, log.target_id, log.before_data, log.after_data),
                         ("EQUIPMENT_POLICY_CHANGED", "EQUIPMENT_CATEGORY", self.category.pk,
                          {"policy_version": 1, "approval_mode": "AUTO"},
                          {"policy_version": 2, "approval_mode": "MANUAL", "approval_method": "SOLE_LEADER"}))

    def test_unauthorized_session_and_cross_lab_do_not_trigger_natural_expiry(self):
        now = timezone.now()
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="A1")
        booking = Reservation.objects.create(
            membership=self.membership, equipment=equipment, start_at=now - timedelta(minutes=1),
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1),
            status="PENDING", approval_method="MANUAL", lab_name_snapshot="PolicyLab",
            equipment_name_snapshot="E",
        )
        member = User.objects.create_user(username="ordinary-member")
        LabMembership.objects.create(user=member, lab=self.lab)
        member_ctx = self.login(member)
        with self.assertRaises(AccessDenied):
            workflow.submit_policy_change(
                request_ctx=member_ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="no authority",
            )
        booking.refresh_from_db()
        self.assertEqual(booking.status, "PENDING")
        other_actor = User.objects.create_user(username="other-leader")
        other_lab = Lab.objects.create(name="OtherLab", created_by=other_actor)
        LabMembership.objects.create(user=other_actor, lab=other_lab, role="LEADER")
        other_category = EquipmentCategory.objects.create(lab=other_lab, name="OtherCat")
        self.req_ctx = replace(self.req_ctx, request_id=uuid4().hex)
        with self.assertRaises(ResourceNotFound):
            workflow.submit_policy_change(
                request_ctx=self.req_ctx, lab_id=other_lab.pk,
                kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="stolen target",
            )
        booking.refresh_from_db()
        self.assertEqual(booking.status, "PENDING")
        self.assertFalse(other_category.policy_version != 1)

    def test_invalid_session_does_not_expire_or_change_policy(self):
        now = timezone.now()
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="IS1")
        booking = Reservation.objects.create(
            membership=self.membership, equipment=equipment, start_at=now - timedelta(minutes=1),
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1),
            status="PENDING", approval_method="MANUAL", lab_name_snapshot="PolicyLab",
            equipment_name_snapshot="E",
        )
        Session.objects.filter(pk=self.req_ctx.session_key).update(
            expire_date=now - timedelta(days=1),
        )
        with self.assertRaises(Exception):
            workflow.submit_policy_change(
                request_ctx=self.req_ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="expired session",
            )
        booking.refresh_from_db()
        self.category.refresh_from_db()
        self.assertEqual(booking.status, "PENDING")
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("AUTO", 1))

    def test_authority_change_after_preflight_is_revalidated(self):
        def demote(*args, **kwargs):
            LabMembership.objects.filter(pk=self.membership.pk).update(role="MEMBER")
        with patch.object(workflow, "_pre_expire", side_effect=demote):
            with self.assertRaises(AccessDenied):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="MANUAL", reason="lost leadership",
                )
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("AUTO", 1))

    def test_later_batch_audit_failure_rolls_back_all_batches(self):
        now = timezone.now()
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="RF1")
        Reservation.objects.bulk_create([
            Reservation(
                membership=self.membership, equipment=equipment,
                start_at=now + timedelta(hours=2, minutes=i),
                end_at=now + timedelta(hours=3, minutes=i),
                effective_end_at=now + timedelta(hours=3, minutes=i), status="PENDING",
                approval_method="MANUAL", lab_name_snapshot="PolicyLab",
                equipment_name_snapshot="E",
            )
            for i in range(101)
        ])
        original = workflow.audit.record_event
        count = {"value": 0}

        def fail_on_101(*args, **kwargs):
            count["value"] += 1
            if count["value"] == 101:
                raise RuntimeError("later batch audit failure")
            return original(*args, **kwargs)

        with patch.object(workflow.audit, "record_event", side_effect=fail_on_101):
            with self.assertRaises(RuntimeError):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_TRAINING", target_id=self.category.pk,
                    value="New training", reason="rollback all batches",
                )
        self.category.refresh_from_db()
        self.assertEqual(self.category.training_version, 1)
        self.assertEqual(Reservation.objects.filter(status="PENDING").count(), 101)
        self.assertFalse(AuditLog.objects.filter(action="RESERVATION_CANCELLED").exists())

    def test_independent_expiry_survives_rejected_business_change(self):
        now = timezone.now()
        expires = now - timedelta(minutes=1)
        qualification = Qualification.objects.create(
            membership=self.membership, category=self.category,
            status="ACTIVE", active_marker=1, valid_from=now - timedelta(days=5),
            expires_at=expires, granted_by=self.actor, granted_at=now - timedelta(days=5),
            trainer="Trainer", training_date=(now - timedelta(days=5)).date(),
            training_evidence="evidence", training_version=1,
            lab_name_snapshot="PolicyLab", category_name_snapshot="Cat",
        )
        with patch.object(workflow.policy, "submit_policy_change", side_effect=StateConflict("rejected")):
            with self.assertRaises(StateConflict):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="MANUAL", reason="business rejection",
                )
        qualification.refresh_from_db()
        self.category.refresh_from_db()
        self.assertEqual((qualification.status, qualification.invalidated_reason), ("EXPIRED", "EXPIRED"))
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("AUTO", 1))
        self.assertTrue(AuditLog.objects.filter(
            action="QUALIFICATION_EXPIRED", result="SUCCESS",
            actor_id__isnull=True, actor_role="SYSTEM", scope="LAB", lab_id=self.lab.pk,
            target_type="QUALIFICATION", target_id=qualification.pk,
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_POLICY_CHANGED", result="DENIED",
            reason_code="STATE_CONFLICT", actor_id=self.actor.pk, actor_role="BUSINESS_USER",
            scope="PLATFORM", lab_id__isnull=True, target_id__isnull=True,
        ).exists())

    def test_more_than_100_active_usages_are_reevaluated_in_batches(self):
        now = timezone.now()
        Equipment.objects.bulk_create([
            Equipment(lab=self.lab, category=self.category, name=f"E{i}", asset_code=f"U{i}")
            for i in range(101)
        ])
        equipments = list(Equipment.objects.filter(lab=self.lab).order_by("pk"))
        Reservation.objects.bulk_create([
            Reservation(
                membership=self.membership, equipment=equipment, start_at=now - timedelta(minutes=5),
                end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1),
                status="IN_USE", approval_method="AUTO", lab_name_snapshot="PolicyLab",
                equipment_name_snapshot=equipment.name,
            )
            for equipment in equipments
        ])
        bookings = list(Reservation.objects.filter(equipment__in=equipments).order_by("pk"))
        UsageRecord.objects.bulk_create([
            UsageRecord(reservation=booking, started_at=now - timedelta(minutes=5),
                        start_condition="NORMAL")
            for booking in bookings
        ])
        usages = list(UsageRecord.objects.filter(reservation__in=bookings).order_by("pk"))
        ActiveUsage.objects.bulk_create([
            ActiveUsage(equipment=usage.reservation.equipment, usage=usage) for usage in usages
        ])
        calls = []

        def capture(**kwargs):
            calls.append(list(kwargs["usage_ids"]))
            return []

        with patch.object(workflow, "mark_usage_anomalies_with_events", side_effect=capture):
            workflow.submit_policy_change(
                request_ctx=self.req_ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_TRAINING", target_id=self.category.pk,
                value="New training", reason="usage re-eval",
            )
        self.assertEqual([len(call) for call in calls], [100, 1])
        self.assertEqual(set(calls[0] + calls[1]), {usage.pk for usage in usages})
        self.assertEqual(ActiveUsage.objects.filter(equipment__in=equipments).count(), 101)

    def test_multi_leader_approval_binds_real_request_and_writes_both_audits(self):
        reviewer = User.objects.create_user(username="policy-reviewer")
        LabMembership.objects.create(user=reviewer, lab=self.lab, role="LEADER")
        submitted = workflow.submit_policy_change(
            request_ctx=self.req_ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="manual review",
        )
        request = submitted.request
        self.assertEqual(request.status, "PENDING")
        reviewer_ctx = self.login(reviewer)
        with self.assertRaises(AccessDenied):
            workflow.approve_policy_change(
                request_ctx=self.req_ctx, lab_id=self.lab.pk, request_id=request.pk,
            )
        result = workflow.approve_policy_change(
            request_ctx=reviewer_ctx, lab_id=self.lab.pk, request_id=request.pk,
        )
        self.assertTrue(result.changed)
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version,
                          self.category.last_policy_change_reason), ("MANUAL", 2, "manual review"))
        actions = set(AuditLog.objects.filter(
            action__in=("EQUIPMENT_POLICY_APPROVED", "EQUIPMENT_POLICY_CHANGED"),
        ).values_list("action", flat=True))
        self.assertEqual(actions, {"EQUIPMENT_POLICY_APPROVED", "EQUIPMENT_POLICY_CHANGED"})
        changed_log = AuditLog.objects.get(
            request_id=reviewer_ctx.request_id, action="EQUIPMENT_POLICY_CHANGED",
        )
        self.assertEqual(
            (changed_log.before_data, changed_log.after_data),
            ({"policy_version": 1, "approval_mode": "AUTO"},
             {"policy_version": 2, "approval_mode": "MANUAL", "approval_method": "MANUAL"}),
        )

    def test_stale_policy_approval_by_leader_invalidates_request_and_writes_leader_audit(self):
        reviewer = User.objects.create_user(username="policy-stale-reviewer")
        LabMembership.objects.create(user=reviewer, lab=self.lab, role="LEADER")
        submitted = workflow.submit_policy_change(
            request_ctx=self.req_ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="manual review",
        )
        request = submitted.request
        EquipmentCategory.objects.filter(pk=self.category.pk).update(policy_version=2)
        reviewer_ctx = self.login(reviewer)
        result = workflow.approve_policy_change(
            request_ctx=reviewer_ctx, lab_id=self.lab.pk, request_id=request.pk,
        )
        request.refresh_from_db()
        self.assertFalse(result.changed)
        self.assertEqual(request.status, "INVALIDATED")
        log = AuditLog.objects.get(
            request_id=reviewer_ctx.request_id, action="EQUIPMENT_POLICY_INVALIDATED",
            target_type="EQUIPMENT_POLICY_REQUEST", target_id=request.pk,
        )
        self.assertEqual(
            (log.actor_id, log.actor_role, log.scope, log.lab_id, log.result, log.reason_code,
             log.before_data, log.after_data),
            (reviewer.pk, "LEADER", "LAB", self.lab.pk, "SUCCESS", "",
             {"status": "PENDING"}, {"status": "INVALIDATED"}),
        )
        self.assertFalse(AuditLog.objects.filter(
            request_id=reviewer_ctx.request_id, action="EQUIPMENT_POLICY_CHANGED",
        ).exists())

    def test_pagination_later_page_expiry_and_more_than_100_policy_cancellations(self):
        now = timezone.now()
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="PAGE")
        rows = [
            Reservation(
                membership=self.membership, equipment=equipment,
                start_at=now + timedelta(hours=1, minutes=i), end_at=now + timedelta(hours=2, minutes=i),
                effective_end_at=now + timedelta(hours=2, minutes=i), status="PENDING",
                approval_method="MANUAL", lab_name_snapshot="PolicyLab", equipment_name_snapshot="E",
            )
            for i in range(100)
        ]
        rows.append(Reservation(
            membership=self.membership, equipment=equipment, start_at=now - timedelta(minutes=1),
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1),
            status="PENDING", approval_method="MANUAL", lab_name_snapshot="PolicyLab",
            equipment_name_snapshot="E",
        ))
        Reservation.objects.bulk_create(rows)
        all_ids = list(Reservation.objects.filter(equipment=equipment).values_list("pk", flat=True))
        due_pk = Reservation.objects.get(equipment=equipment, start_at__lt=now).pk
        result = workflow.submit_policy_change(
            request_ctx=self.req_ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_TRAINING", target_id=self.category.pk,
            value="New training requirement", reason="substantive change",
        )
        self.assertTrue(result.changed)
        statuses = dict(Reservation.objects.filter(pk__in=all_ids)
                        .values_list("pk", "status"))
        self.assertEqual(statuses.pop(due_pk), "EXPIRED")
        self.assertEqual(set(statuses.values()), {"CANCELLED"})
        self.assertEqual(len(statuses), 100)
        self.assertEqual(AuditLog.objects.filter(action="RESERVATION_CANCELLED").count(), 100)

    def test_archive_workflow_audits_ordinary_archive(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="A1")
        now = timezone.now()
        booking = Reservation.objects.create(
            membership=self.membership, equipment=equipment,
            start_at=now + timedelta(hours=1), end_at=now + timedelta(hours=2),
            effective_end_at=now + timedelta(hours=2), status="APPROVED",
            approval_method="AUTO", lab_name_snapshot="PolicyLab", equipment_name_snapshot="E",
        )
        result = workflow.archive_equipment(
            request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk,
        )
        equipment.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(booking.status, "CANCELLED")
        self.assertEqual(booking.cancel_reason, "EQUIPMENT_ARCHIVED")
        self.assertEqual(booking.cancelled_by_id, self.actor.pk)
        self.assertEqual((equipment.status, equipment.booking_open), ("ARCHIVED", False))
        log = AuditLog.objects.get(request_id=self.req_ctx.request_id, action="EQUIPMENT_ARCHIVED")
        self.assertEqual((log.action, log.target_type, log.target_id, log.before_data, log.after_data),
                         ("EQUIPMENT_ARCHIVED", "EQUIPMENT", equipment.pk,
                          {"status": "AVAILABLE"}, {"status": "ARCHIVED", "booking_open": False}))
        cancel_log = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="RESERVATION_CANCELLED",
        )
        self.assertEqual(
            (cancel_log.actor_id, cancel_log.actor_role, cancel_log.scope, cancel_log.lab_id,
             cancel_log.target_type, cancel_log.target_id, cancel_log.reason_code,
             cancel_log.before_data, cancel_log.after_data),
            (self.actor.pk, "LEADER", "LAB", self.lab.pk, "RESERVATION", booking.pk,
             "EQUIPMENT_ARCHIVED", {"status": "APPROVED"}, {"status": "CANCELLED"}),
        )

    def test_archive_required_notification_failure_rolls_back_archive_and_cancellation(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E2", asset_code="A2")
        now = timezone.now()
        booking = Reservation.objects.create(
            membership=self.membership, equipment=equipment,
            start_at=now + timedelta(hours=1), end_at=now + timedelta(hours=2),
            effective_end_at=now + timedelta(hours=2), status="APPROVED",
            approval_method="AUTO", lab_name_snapshot="PolicyLab", equipment_name_snapshot="E2",
        )
        with patch.object(workflow, "_notify", side_effect=RuntimeError("injected notice failure")):
            with self.assertRaises(RuntimeError):
                workflow.archive_equipment(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk,
                )
        equipment.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual((equipment.status, equipment.booking_open), ("AVAILABLE", True))
        self.assertEqual(booking.status, "APPROVED")
        self.assertEqual(booking.cancel_reason, "")
        self.assertFalse(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id,
            action__in=("EQUIPMENT_ARCHIVED", "RESERVATION_CANCELLED"), result="SUCCESS",
        ).exists())
        failure = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_ARCHIVED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("SERVICE_UNAVAILABLE", self.actor.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def _expiring_qualification(self, expires_at, *, training_version=1):
        now = timezone.now()
        return Qualification.objects.create(
            membership=self.membership, category=self.category,
            status="ACTIVE", active_marker=1, valid_from=now - timedelta(days=5),
            expires_at=expires_at, granted_by=self.actor,
            granted_at=now - timedelta(days=5), trainer="Trainer",
            training_date=(now - timedelta(days=5)).date(), training_evidence="evidence",
            training_version=training_version, lab_name_snapshot=self.lab.name,
            category_name_snapshot=self.category.name,
        )

    def _booking(self, equipment, start_at, *, status="PENDING"):
        return Reservation.objects.create(
            membership=self.membership, equipment=equipment,
            start_at=start_at, end_at=start_at + timedelta(hours=1),
            effective_end_at=start_at + timedelta(hours=1), status=status,
            approval_method="MANUAL" if status == "PENDING" else "AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=equipment.name,
        )

    def test_sole_leader_reason_validation_and_persistence(self):
        for bad in ("", "  ", "x" * 501, None):
            ctx = replace(self.req_ctx, request_id=uuid4().hex)
            with self.assertRaises(InvalidInput):
                workflow.submit_policy_change(
                    request_ctx=ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="MANUAL", reason=bad,
                )
            log = AuditLog.objects.get(request_id=ctx.request_id)
            self.assertEqual((log.action, log.result, log.reason_code, log.target_id),
                             ("EQUIPMENT_POLICY_CHANGED", "DENIED", "INVALID_INPUT", None))
        ctx = replace(self.req_ctx, request_id=uuid4().hex)
        result = workflow.submit_policy_change(
            request_ctx=ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="  update mode  ",
        )
        self.assertTrue(result.changed)
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version,
                          self.category.last_policy_change_reason),
                         ("MANUAL", 2, "update mode"))

    def test_five_policy_change_snapshot_whitelists_and_approval_methods(self):
        def run(kind, target_id, value, reason):
            ctx = replace(self.req_ctx, request_id=uuid4().hex)
            result = workflow.submit_policy_change(
                request_ctx=ctx, lab_id=self.lab.pk, kind=kind, target_id=target_id,
                value=value, reason=reason,
            )
            self.assertTrue(result.changed)
            log = AuditLog.objects.get(request_id=ctx.request_id, action="EQUIPMENT_POLICY_CHANGED")
            return log

        log = run("CHANGE_CATEGORY_APPROVAL_MODE", self.category.pk, "MANUAL", "mode")
        self.assertEqual((log.before_data, log.after_data),
                         ({"policy_version": 1, "approval_mode": "AUTO"},
                          {"policy_version": 2, "approval_mode": "MANUAL", "approval_method": "SOLE_LEADER"}))
        log = run("CHANGE_CATEGORY_QUALIFICATION", self.category.pk, False, "qualification")
        self.assertEqual((log.before_data, log.after_data),
                         ({"policy_version": 2, "requires_qualification": True},
                          {"policy_version": 3, "requires_qualification": False,
                           "approval_method": "SOLE_LEADER"}))
        log = run("CHANGE_CATEGORY_TRAINING", self.category.pk, "New", "training")
        self.assertEqual((log.before_data, log.after_data),
                         ({"policy_version": 3, "training_version": 1, "training_requirement": "Old"},
                          {"policy_version": 4, "training_version": 2, "training_requirement": "New",
                           "approval_method": "SOLE_LEADER"}))
        other = EquipmentCategory.objects.create(lab=self.lab, name="Other", policy_version=1)
        equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, name="E", asset_code="SNAP", model="M1",
            policy_version=1,
        )
        log = run("CHANGE_EQUIPMENT_MODEL", equipment.pk, "M2", "model")
        self.assertEqual((log.before_data, log.after_data),
                         ({"policy_version": 1, "model": "M1"},
                          {"policy_version": 2, "model": "M2", "approval_method": "SOLE_LEADER"}))
        log = run("CHANGE_EQUIPMENT_CATEGORY", equipment.pk, other.pk, "category")
        self.assertEqual((log.before_data, log.after_data),
                         ({"policy_version": 2, "category_id": self.category.pk},
                          {"policy_version": 3, "category_id": other.pk,
                           "approval_method": "SOLE_LEADER"}))
        equipment.refresh_from_db()
        self.assertEqual(equipment.last_policy_change_reason, "category")

    def test_policy_changed_audit_rejects_bad_snapshots_extra_fields_and_roles(self):
        from common.transactions import business_transaction

        ctx = OperationContext(
            self.actor.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            timezone.now(), uuid4().hex, uuid4().hex, None,
        )
        before = {"policy_version": 1, "approval_mode": "AUTO"}
        after = {"policy_version": 2, "approval_mode": "MANUAL", "approval_method": "SOLE_LEADER"}
        event = dict(
            ctx=ctx, action="EQUIPMENT_POLICY_CHANGED", result="SUCCESS",
            target_type="EQUIPMENT_CATEGORY", target_id=self.category.pk,
            before_data=before, after_data=after,
        )
        valid_training = event | {
            "before_data": {"policy_version": 1, "training_version": 1, "training_requirement": "Old"},
            "after_data": {"policy_version": 2, "training_version": 2,
                           "training_requirement": "New", "approval_method": "SOLE_LEADER"},
        }
        invalid = (
            {"before_data": before | {"reason": "free text"}},
            {"after_data": after | {"reason": "free text"}},
            {"after_data": after | {"approval_method": "AUTO"}},
            {"after_data": after | {"password": "secret"}},
            {"before_data": {"policy_version": 1}},
            {"before_data": {"policy_version": 1, "approval_mode": "AUTO", "training_version": 1}},
            {"after_data": {"policy_version": 1, "approval_mode": "MANUAL", "approval_method": "SOLE_LEADER"}},
            {"after_data": {"policy_version": 2, "approval_mode": "AUTO", "approval_method": "SOLE_LEADER"}},
            {"before_data": {"policy_version": 1, "training_requirement": "Old"},
             "after_data": {"policy_version": 2, "training_requirement": "New",
                            "approval_method": "SOLE_LEADER"}},
            {"ctx": replace(ctx, actor_role=ActorRole.MEMBER)},
            {"target_type": "USER", "target_id": self.actor.pk},
        )
        with business_transaction():
            audit.record_event(**event)
            audit.record_event(**valid_training)
            for change in invalid:
                with self.assertRaises(ValueError):
                    audit.record_event(**(event | change))
        self.assertEqual(AuditLog.objects.filter(
            request_id=ctx.request_id, action="EQUIPMENT_POLICY_CHANGED", result="SUCCESS",
        ).count(), 2)

    def test_policy_change_audit_failure_rolls_back_and_records_failure(self):
        with patch.object(workflow.audit, "record_event", side_effect=RuntimeError("audit down")):
            with self.assertRaises(RuntimeError):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="MANUAL", reason="must roll back",
                )
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version,
                          self.category.last_policy_change_reason), ("AUTO", 1, ""))
        failure = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_POLICY_CHANGED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("SERVICE_UNAVAILABLE", self.actor.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_policy_final_lock_time_materializes_new_due_qualification_and_reservation(self):
        base = timezone.now()
        decision = base + timedelta(seconds=10)
        qualification = self._expiring_qualification(base + timedelta(seconds=5))
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="DUE1")
        booking = self._booking(equipment, base + timedelta(seconds=5))
        clock = {"now": base}
        original_lock = workflow._lock_scope

        def lock_then_advance(*args, **kwargs):
            locked = original_lock(*args, **kwargs)
            clock["now"] = decision
            return locked

        with patch.object(workflow.timezone, "now", side_effect=lambda: clock["now"]), \
             patch.object(workflow, "_lock_scope", side_effect=lock_then_advance):
            result = workflow.submit_policy_change(
                request_ctx=self.req_ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_TRAINING", target_id=self.category.pk,
                value="New training", reason="decision time",
            )
        self.assertTrue(result.changed)
        qualification.refresh_from_db()
        booking.refresh_from_db()
        self.category.refresh_from_db()
        self.assertEqual((qualification.status, qualification.invalidated_reason), ("EXPIRED", "EXPIRED"))
        self.assertEqual(booking.status, "EXPIRED")
        self.assertEqual((self.category.training_version, self.category.training_requirement), (2, "New training"))
        self.assertEqual(AuditLog.objects.filter(
            action="QUALIFICATION_EXPIRED", result="SUCCESS",
            actor_role="SYSTEM", scope="LAB", lab_id=self.lab.pk, target_id=qualification.pk,
        ).count(), 1)
        self.assertEqual(AuditLog.objects.filter(
            action="RESERVATION_EXPIRED", result="SUCCESS",
            actor_role="SYSTEM", scope="LAB", lab_id=self.lab.pk, target_id=booking.pk,
        ).count(), 1)
        self.assertFalse(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id, action="QUALIFICATION_INVALIDATED",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id, action="RESERVATION_CANCELLED",
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.actor, event_type="QUALIFICATION_EXPIRED", target_id=qualification.pk,
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.actor, event_type="RESERVATION_EXPIRED", target_id=booking.pk,
        ).exists())

    def test_archive_final_lock_time_expires_due_but_cancels_future_reservations(self):
        base = timezone.now()
        decision = base + timedelta(seconds=10)
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="ARC1")
        due = self._booking(equipment, base + timedelta(seconds=5))
        future = self._booking(equipment, decision + timedelta(hours=1), status="APPROVED")
        clock = {"now": base}
        original_lock = workflow._lock_scope

        def lock_then_advance(*args, **kwargs):
            locked = original_lock(*args, **kwargs)
            clock["now"] = decision
            return locked

        with patch.object(workflow.timezone, "now", side_effect=lambda: clock["now"]), \
             patch.object(workflow, "_lock_scope", side_effect=lock_then_advance):
            workflow.archive_equipment(request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk)
        due.refresh_from_db()
        future.refresh_from_db()
        equipment.refresh_from_db()
        self.assertEqual(equipment.status, "ARCHIVED")
        self.assertEqual(due.status, "EXPIRED")
        self.assertEqual((future.status, future.cancel_reason), ("CANCELLED", "EQUIPMENT_ARCHIVED"))
        self.assertTrue(AuditLog.objects.filter(
            action="RESERVATION_EXPIRED", result="SUCCESS",
            actor_role="SYSTEM", scope="LAB", lab_id=self.lab.pk, target_id=due.pk,
        ).exists())
        cancel = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="RESERVATION_CANCELLED", result="SUCCESS",
        )
        self.assertEqual((cancel.target_id, cancel.reason_code), (future.pk, "EQUIPMENT_ARCHIVED"))

    def test_archive_business_rejection_preserves_due_reservation_and_records_denial(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="ARC2")
        due = self._booking(equipment, timezone.now() - timedelta(minutes=1))
        with patch.object(workflow.services, "archive_equipment", side_effect=StateConflict("rejected")):
            with self.assertRaises(StateConflict):
                workflow.archive_equipment(request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk)
        due.refresh_from_db()
        equipment.refresh_from_db()
        self.assertEqual((equipment.status, equipment.booking_open), ("AVAILABLE", True))
        self.assertEqual(due.status, "EXPIRED")
        self.assertTrue(AuditLog.objects.filter(
            action="RESERVATION_EXPIRED", result="SUCCESS",
            actor_role="SYSTEM", scope="LAB", lab_id=self.lab.pk, target_id=due.pk,
        ).exists())
        denial = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_ARCHIVED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role, denial.scope,
                          denial.lab_id, denial.target_id),
                         ("STATE_CONFLICT", self.actor.pk, "BUSINESS_USER", "PLATFORM", None, None))

    def test_policy_delegated_denials_record_independent_actor_audits(self):
        ctx = replace(self.req_ctx, request_id=uuid4().hex)
        with self.assertRaises(StateConflict):
            workflow.submit_policy_change(
                request_ctx=ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="AUTO", reason="no actual change",
            )
        denial = AuditLog.objects.get(
            request_id=ctx.request_id, action="EQUIPMENT_POLICY_CHANGED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role, denial.scope,
                          denial.lab_id, denial.target_type, denial.target_id),
                         ("STATE_CONFLICT", self.actor.pk, "BUSINESS_USER", "PLATFORM",
                          None, "", None))
        reviewer = User.objects.create_user(username="policy-denial-reviewer")
        LabMembership.objects.create(user=reviewer, lab=self.lab, role="LEADER")
        submitted = workflow.submit_policy_change(
            request_ctx=ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="needs review",
        )
        reviewer_ctx = self.login(reviewer)
        for call, action_code in (
            (lambda rc: workflow.approve_policy_change(
                request_ctx=rc, lab_id=self.lab.pk, request_id=submitted.request.pk,
            ), "EQUIPMENT_POLICY_APPROVED"),
            (lambda rc: workflow.reject_policy_change(
                request_ctx=rc, lab_id=self.lab.pk, request_id=submitted.request.pk, reason="no",
            ), "EQUIPMENT_POLICY_REJECTED"),
        ):
            denial_ctx = replace(reviewer_ctx, request_id=uuid4().hex)
            with patch.object(workflow.policy, "review_policy_change", side_effect=StateConflict("delegated")):
                with self.assertRaises(StateConflict):
                    call(denial_ctx)
            denial = AuditLog.objects.get(
                request_id=denial_ctx.request_id, action=action_code, result="DENIED",
            )
            self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role,
                              denial.scope, denial.lab_id, denial.target_id),
                             ("STATE_CONFLICT", reviewer.pk, "BUSINESS_USER", "PLATFORM", None, None))
        submitted.request.refresh_from_db()
        self.assertEqual(submitted.request.status, "PENDING")

    def test_policy_confirmed_rollback_classifies_transaction_management_error(self):
        with patch.object(workflow.audit, "record_event", side_effect=TransactionManagementError("injected")):
            with self.assertRaises(TransactionManagementError):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="MANUAL", reason="tme rollback",
                )
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("AUTO", 1))
        failure = AuditLog.objects.get(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_POLICY_CHANGED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("TRANSACTION_MANAGEMENT_ERROR", self.actor.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_policy_ambiguous_commit_keeps_only_success_audit(self):
        commit = connection.commit

        def lose_ack():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with patch.object(connection, "commit", side_effect=lose_ack), \
             self.assertLogs("common.transactions", "ERROR"), \
             self.assertRaises(CommitOutcomeUnknown):
            workflow.submit_policy_change(
                request_ctx=self.req_ctx, lab_id=self.lab.pk,
                kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                value="MANUAL", reason="unknown commit",
            )
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("MANUAL", 2))
        logs = list(AuditLog.objects.filter(request_id=self.req_ctx.request_id))
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0].action, logs[0].result), ("EQUIPMENT_POLICY_CHANGED", "SUCCESS"))

    def test_archive_post_commit_error_does_not_record_failure(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="PC1")
        write = workflow.audit.record_event

        def callback():
            raise RuntimeError("injected post-commit failure")

        def record(**kwargs):
            transaction.on_commit(callback)
            return write(**kwargs)

        with patch.object(workflow.audit, "record_event", side_effect=record), \
             self.assertRaises(PostCommitError):
            workflow.archive_equipment(request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk)
        equipment.refresh_from_db()
        self.assertEqual(equipment.status, "ARCHIVED")
        self.assertTrue(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_ARCHIVED", result="SUCCESS",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            request_id=self.req_ctx.request_id, action="EQUIPMENT_ARCHIVED", result="FAILED",
        ).exists())

    def test_independent_denial_audit_failure_keeps_original_refusal(self):
        with patch.object(workflow.audit, "record_denial", side_effect=RuntimeError("denial audit down")):
            with self.assertRaises(StateConflict):
                workflow.submit_policy_change(
                    request_ctx=self.req_ctx, lab_id=self.lab.pk,
                    kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
                    value="AUTO", reason="same value",
                )
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("AUTO", 1))