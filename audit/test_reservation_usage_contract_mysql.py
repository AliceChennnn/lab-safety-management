"""B04/P04 C07/C09 audit contracts: manual reservation and usage events.

Runs on the project's real MySQL/InnoDB test base because successful audit
writes participate in the caller transaction. Business workflows, object
binding and notification coordination are C's responsibility and are not
re-tested here.
"""
from unittest.mock import patch

from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import record_denial, record_event


class ReservationUsageAuditTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create(username="leader")
        self.member_user = User.objects.create(username="member")
        self.lab = Lab.objects.create(name="Lab", created_by=self.user)
        now = timezone.now()
        self.leader = OperationContext(
            self.user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            now, "ru-audit", "ru-audit", None)
        self.member = OperationContext(
            self.member_user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            now, "ru-audit", "ru-audit", None)
        self.system = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk,
            now, "ru-audit", "ru-audit", None)

    def write(self, *, ctx, action, target_type, target_id=42, reason_code=None,
              before_data=None, after_data):
        return record_event(
            ctx=ctx, action=action, target_type=target_type, target_id=target_id,
            result=Result.SUCCESS, reason_code=reason_code,
            before_data=before_data, after_data=after_data)

    # ---- C07 reservation happy paths ------------------------------------

    def test_submitted_accepts_manual_pending_and_auto_sole_leader_approved(self):
        with business_transaction():
            for ctx, method, status in (
                (self.member, "MANUAL", "PENDING"),
                (self.leader, "AUTO", "APPROVED"),
                (self.leader, "SOLE_LEADER", "APPROVED"),
            ):
                row = self.write(
                    ctx=ctx, action="RESERVATION_SUBMITTED", target_type="RESERVATION",
                    target_id=10 + len(AuditLog.objects.all()),
                    after_data={"status": status, "approval_method": method})
                self.assertEqual((row.target_type, row.actor_role, row.reason_code),
                                 ("RESERVATION", ctx.actor_role, ""))

    def test_approved_and_rejected_transitions(self):
        with business_transaction():
            approved = self.write(
                ctx=self.leader, action="RESERVATION_APPROVED", target_type="RESERVATION",
                target_id=11, before_data={"status": "PENDING"},
                after_data={"status": "APPROVED"})
            rejected = self.write(
                ctx=self.leader, action="RESERVATION_REJECTED", target_type="RESERVATION",
                target_id=12, before_data={"status": "PENDING"},
                after_data={"status": "REJECTED"})
        self.assertEqual((approved.before_data, approved.after_data),
                         ({"status": "PENDING"}, {"status": "APPROVED"}))
        self.assertEqual(rejected.after_data, {"status": "REJECTED"})

    def test_cancellation_reasons_and_leave_contract_coexist(self):
        with business_transaction():
            cases = (
                (self.member, "OWNER_CANCELLED", 21),
                (self.leader, "OWNER_CANCELLED", 22),
                (self.leader, "LEADER_CANCELLED", 23),
                (self.leader, "LEAVE_APPROVED", 24),
            )
            for ctx, reason, target_id in cases:
                row = self.write(
                    ctx=ctx, action="RESERVATION_CANCELLED", target_type="RESERVATION",
                    target_id=target_id, reason_code=reason,
                    before_data={"status": "APPROVED"}, after_data={"status": "CANCELLED"})
                self.assertEqual(row.reason_code, reason)

    # ---- C09 usage happy paths -------------------------------------------

    def test_owner_and_delegated_end_and_system_overdue(self):
        with business_transaction():
            started = self.write(
                ctx=self.member, action="USAGE_STARTED", target_type="USAGE_RECORD",
                target_id=31, after_data={"start_condition": "NORMAL"})
            ended = self.write(
                ctx=self.member, action="USAGE_ENDED", target_type="USAGE_RECORD",
                target_id=31,
                after_data={"end_condition": "NORMAL", "end_method": "OWNER"})
            fault_end = self.write(
                ctx=self.leader, action="USAGE_ENDED_BY_LEADER", target_type="USAGE_RECORD",
                target_id=32,
                after_data={"end_condition": "FAULT", "end_method": "LEADER"})
            overdue = self.write(
                ctx=self.system, action="USAGE_OVERDUE", target_type="USAGE_RECORD",
                target_id=33, after_data={"anomaly_type": "OVERDUE"})
        self.assertEqual(started.actor_role, ActorRole.MEMBER)
        self.assertEqual((ended.action, ended.after_data["end_method"]),
                         ("USAGE_ENDED", "OWNER"))
        self.assertEqual(fault_end.actor_role, ActorRole.LEADER)
        self.assertEqual((overdue.actor_id, overdue.actor_role, overdue.reason_code),
                         (None, ActorRole.SYSTEM, ""))

    # ---- reservation security negatives ---------------------------------

    def test_submission_rejects_bad_combo_role_fields_and_target(self):
        with business_transaction():
            bad = [
                (self.member, {"status": "PENDING", "approval_method": "AUTO"}),
                (self.member, {"status": "APPROVED", "approval_method": "MANUAL"}),
                (self.member, {"status": "REJECTED", "approval_method": "MANUAL"}),
                (self.member, {"status": "PENDING"}),
                (self.member, {"status": "PENDING", "approval_method": "MANUAL", "id": 1}),
            ]
            for ctx, after in bad:
                with self.subTest(after=after), self.assertRaises(ValueError):
                    self.write(ctx=ctx, action="RESERVATION_SUBMITTED",
                               target_type="RESERVATION", after_data=after)
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="RESERVATION_SUBMITTED",
                           target_type="RESERVATION", reason_code="X",
                           after_data={"status": "PENDING", "approval_method": "MANUAL"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.member, action="RESERVATION_APPROVED",
                           target_type="RESERVATION", before_data={"status": "PENDING"},
                           after_data={"status": "APPROVED"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="RESERVATION_APPROVED",
                           target_type="RESERVATION", before_data={"status": "APPROVED"},
                           after_data={"status": "APPROVED"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="RESERVATION_REJECTED",
                           target_type="RESERVATION", before_data={"status": "PENDING"},
                           after_data={"status": "REJECTED", "note": "private"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="RESERVATION_SUBMITTED",
                           target_type="EQUIPMENT",
                           after_data={"status": "PENDING", "approval_method": "MANUAL"})
        self.assertFalse(AuditLog.objects.exists())

    def test_cancel_rejects_reason_role_mismatch_and_state(self):
        with business_transaction():
            base = dict(action="RESERVATION_CANCELLED", target_type="RESERVATION",
                         before_data={"status": "PENDING"},
                         after_data={"status": "CANCELLED"})
            for ctx, reason in (
                (self.member, "LEADER_CANCELLED"),
                (self.member, "LEAVE_APPROVED"),
                (self.leader, "OWNER_CANCELLED_BY_FORCE"),
                (self.system, "LEAVE_APPROVED"),
            ):
                with self.subTest(reason=reason), self.assertRaises(ValueError):
                    self.write(ctx=ctx, reason_code=reason, **base)
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, reason_code="LEADER_CANCELLED",
                           action="RESERVATION_CANCELLED", target_type="RESERVATION",
                           before_data={"status": "CANCELLED"},
                           after_data={"status": "CANCELLED"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, reason_code="LEADER_CANCELLED",
                           action="RESERVATION_CANCELLED", target_type="RESERVATION",
                           before_data={"status": "PENDING"},
                           after_data={"status": "APPROVED"})
        self.assertFalse(AuditLog.objects.exists())

    # ---- usage security negatives ---------------------------------------

    def test_usage_rejects_method_condition_identity_and_extra_fields(self):
        with business_transaction():
            with self.assertRaises(ValueError):
                self.write(ctx=self.member, action="USAGE_STARTED",
                           target_type="USAGE_RECORD",
                           after_data={"start_condition": "FAULT"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.member, action="USAGE_ENDED_BY_LEADER",
                           target_type="USAGE_RECORD",
                           after_data={"end_condition": "NORMAL", "end_method": "LEADER"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="USAGE_ENDED",
                           target_type="USAGE_RECORD",
                           after_data={"end_condition": "NORMAL", "end_method": "LEADER"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="USAGE_ENDED_BY_LEADER",
                           target_type="USAGE_RECORD",
                           after_data={"end_condition": "NORMAL", "end_method": "OWNER"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="USAGE_ENDED_BY_LEADER",
                           target_type="USAGE_RECORD",
                           after_data={"end_condition": "BROKEN", "end_method": "LEADER"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="USAGE_ENDED_BY_LEADER",
                           target_type="USAGE_RECORD", reason_code="WHY",
                           after_data={"end_condition": "NORMAL", "end_method": "LEADER"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.leader, action="USAGE_OVERDUE",
                           target_type="USAGE_RECORD",
                           after_data={"anomaly_type": "OVERDUE"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.system, action="USAGE_OVERDUE",
                           target_type="USAGE_RECORD",
                           after_data={"anomaly_type": "EQUIPMENT_FAULT"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.system, action="USAGE_OVERDUE",
                           target_type="RESERVATION",
                           after_data={"anomaly_type": "OVERDUE"})
            with self.assertRaises(ValueError):
                self.write(ctx=self.member, action="USAGE_STARTED",
                           target_type="USAGE_RECORD",
                           after_data={"start_condition": "NORMAL", "remark": "x"})
        self.assertFalse(AuditLog.objects.exists())

    # ---- independent business denial/failure records --------------------

    def denial_context(self):
        return DeniedAuditContext(
            self.member_user.pk, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
            timezone.now(), "ru-denial", None)

    def test_c_user_actions_accept_confirmed_denial_and_failure(self):
        cases = (
            ("RESERVATION_SUBMITTED", "RESERVATION", Result.DENIED, "RESERVATION_CONFLICT", None),
            ("RESERVATION_APPROVED", "RESERVATION", Result.DENIED, "STATE_CONFLICT", 41),
            ("RESERVATION_REJECTED", "RESERVATION", Result.DENIED, "STATE_CONFLICT", 42),
            ("RESERVATION_CANCELLED", "RESERVATION", Result.DENIED, "STATE_CONFLICT", 43),
            ("USAGE_STARTED", "USAGE_RECORD", Result.DENIED, "RESERVATION_CONFLICT", None),
            ("USAGE_ENDED", "USAGE_RECORD", Result.DENIED, "STATE_CONFLICT", 51),
            ("USAGE_ENDED_BY_LEADER", "USAGE_RECORD", Result.FAILED, "SERVICE_UNAVAILABLE", 52),
            ("FAULT_REPORTED", "FAULT_REPORT", Result.DENIED, "INVALID_INPUT", None),
        )
        for action, target_type, result, reason, target_id in cases:
            with self.subTest(action=action, result=result):
                row = record_denial(
                    ctx=self.denial_context(), action=action, result=result,
                    reason_code=reason, target_type=target_type if target_id else None,
                    target_id=target_id)
                self.assertEqual((row.scope, row.lab_id, row.result, row.reason_code),
                                 (Scope.PLATFORM, None, result, reason))
                self.assertIsNone(row.before_data)
                self.assertIsNone(row.after_data)

    def test_denial_contract_rejects_system_side_effects_bad_reasons_and_targets(self):
        ctx = self.denial_context()
        for action, target_type in (
            ("RESERVATION_EXPIRED", "RESERVATION"),
            ("USAGE_OVERDUE", "USAGE_RECORD"),
            ("USAGE_ANOMALY_MARKED", "USAGE_RECORD"),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                record_denial(ctx=ctx, action=action, result=Result.DENIED,
                              reason_code="STATE_CONFLICT")

        with self.assertRaises(ValueError):
            record_denial(ctx=ctx, action="RESERVATION_SUBMITTED", result=Result.DENIED,
                          reason_code="LEADER_CANCELLED")
        with self.assertRaises(ValueError):
            record_denial(ctx=ctx, action="USAGE_STARTED", result=Result.FAILED,
                          reason_code="POST_COMMIT_ERROR")
        with self.assertRaises(ValueError):
            record_denial(ctx=self.member, action="USAGE_STARTED", result=Result.DENIED,
                          reason_code="STATE_CONFLICT")
        with self.assertRaises(ValueError):
            record_denial(ctx=ctx, action="FAULT_REPORTED", result=Result.DENIED,
                          reason_code="STATE_CONFLICT", target_type="FAULT_REPORT", target_id=9)
        with self.assertRaises(ValueError):
            record_denial(ctx=ctx, action="RESERVATION_APPROVED", result=Result.DENIED,
                          reason_code="STATE_CONFLICT", target_type="USAGE_RECORD", target_id=9)
        for action, target_type in (
            ("RESERVATION_SUBMITTED", "RESERVATION"),
            ("USAGE_STARTED", "USAGE_RECORD"),
            ("FAULT_REPORTED", "FAULT_REPORT"),
        ):
            for reason in ("AUTH_REQUIRED", "PERMISSION_DENIED"):
                kwargs = {} if action == "FAULT_REPORTED" else {
                    "target_type": target_type, "target_id": 9,
                }
                with self.subTest(action=action, reason=reason), self.assertRaises(ValueError):
                    record_denial(ctx=ctx, action=action, result=Result.DENIED,
                                  reason_code=reason, **kwargs)

    def test_record_event_does_not_write_unsuccessful_c_events(self):
        with self.assertRaises(ValueError):
            record_event(
                ctx=self.denial_context(), action="RESERVATION_APPROVED",
                target_type="RESERVATION", target_id=61, result=Result.DENIED,
                reason_code="STATE_CONFLICT", before_data=None, after_data=None)
        self.assertFalse(AuditLog.objects.exists())

    # ---- transaction propagation ----------------------------------------

    def test_audit_write_failure_propagates_and_rolls_back(self):
        with self.assertRaises(RuntimeError), business_transaction():
            with patch.object(AuditLog.objects, "create", side_effect=RuntimeError("storage down")):
                self.write(
                    ctx=self.member, action="USAGE_STARTED", target_type="USAGE_RECORD",
                    target_id=99, after_data={"start_condition": "NORMAL"})
        self.assertFalse(AuditLog.objects.exists())
