"""Fault lifecycle audit contract, checked without database access."""
from datetime import UTC, datetime

from django.test import SimpleTestCase

from audit.fault_contract import FAULT_ACTIONS, target_for, validate_fault_fields, validate_fault_payload
from audit.models import Result
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

_NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)


def _ctx(role=ActorRole.PLATFORM_ADMIN, scope=Scope.LAB, lab_id=7, actor_id=11):
    return OperationContext(actor_id, role, scope, lab_id, _NOW, "req", "event", None)


class FaultAuditContractTests(SimpleTestCase):
    def test_action_set_and_targets(self):
        self.assertEqual(
            FAULT_ACTIONS,
            {"FAULT_CLOSED", "FAULT_CONFIRMED", "FAULT_DISMISSED", "FAULT_RESOLVED",
             "FAULT_SCRAPPED", "EQUIPMENT_BOOKING_REOPENED"},
        )
        for action in FAULT_ACTIONS - {"EQUIPMENT_BOOKING_REOPENED"}:
            self.assertEqual(target_for(action), "FAULT_REPORT")
        self.assertEqual(target_for("EQUIPMENT_BOOKING_REOPENED"), "EQUIPMENT")
        for unsupported in ("FAULT_REPORTED", "EQUIPMENT_STATUS_CHANGED", "RESERVATION_CANCELLED"):
            with self.subTest(unsupported=unsupported), self.assertRaises(ValueError):
                target_for(unsupported)

    def test_success_requires_role_scope_reason_and_real_target(self):
        self.assertIsNone(validate_fault_fields(_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42))
        for action in ("FAULT_CONFIRMED", "FAULT_DISMISSED", "FAULT_RESOLVED",
                       "FAULT_SCRAPPED", "EQUIPMENT_BOOKING_REOPENED"):
            for reason in (None, ""):
                self.assertIsNone(validate_fault_fields(
                    _ctx(role=ActorRole.LEADER), action, Result.SUCCESS, reason, 42,
                ))
        invalid = (
            (_ctx(role=ActorRole.LEADER), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42),
            (_ctx(role=ActorRole.MEMBER), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42),
            (_ctx(scope=Scope.PLATFORM, lab_id=None), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, None, 42),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "", 42),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "REPAIRED", 42),
            (_ctx(), "FAULT_CLOSED", Result.DENIED, "LAB_DISSOLVED", 42),
            (_ctx(), "FAULT_CLOSED", Result.FAILED, "LAB_DISSOLVED", 42),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", None),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", True),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 0),
            (_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 2**63),
            (
                DeniedAuditContext(11, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None, _NOW, "req", None),
                "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42,
            ),
            (_ctx(role=ActorRole.PLATFORM_ADMIN), "FAULT_CONFIRMED", Result.SUCCESS, None, 42),
            (_ctx(role=ActorRole.MEMBER), "FAULT_RESOLVED", Result.SUCCESS, None, 42),
            (_ctx(role=ActorRole.LEADER), "FAULT_DISMISSED", Result.SUCCESS, "WRONG_REASON", 42),
            (_ctx(role=ActorRole.LEADER), "FAULT_SCRAPPED", Result.DENIED, None, 42),
            (_ctx(role=ActorRole.LEADER), "EQUIPMENT_BOOKING_REOPENED", Result.SUCCESS, "REOPENED", 42),
            (_ctx(role=ActorRole.LEADER), "EQUIPMENT_BOOKING_REOPENED", Result.SUCCESS, None, True),
            (_ctx(role=ActorRole.LEADER, scope=Scope.PLATFORM, lab_id=None),
             "EQUIPMENT_BOOKING_REOPENED", Result.SUCCESS, None, 42),
        )
        for ctx, action, result, reason, target in invalid:
            with self.subTest(ctx=ctx, action=action, result=result, reason=reason, target=target):
                with self.assertRaises(ValueError):
                    validate_fault_fields(ctx, action, result, reason, target)

    def test_independent_fault_refusal_requires_platform_business_identity_and_no_target(self):
        ctx = DeniedAuditContext(11, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, _NOW, "req", None)
        for action in ("FAULT_CONFIRMED", "FAULT_DISMISSED", "FAULT_RESOLVED", "FAULT_SCRAPPED",
                       "EQUIPMENT_BOOKING_REOPENED"):
            for result, reason in ((Result.DENIED, "STATE_CONFLICT"), (Result.FAILED, "SERVICE_UNAVAILABLE"),
                                   (Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR")):
                self.assertIsNone(validate_fault_fields(ctx, action, result, reason, None))
            for reason, target in (("STATE_CONFLICT", 42), ("PRIVATE_TEXT", None),
                                   ("COMMIT_OUTCOME_UNKNOWN", None)):
                with self.assertRaises(ValueError):
                    validate_fault_fields(ctx, action, Result.DENIED, reason, target)
        with self.assertRaises(ValueError):
            validate_fault_fields(ctx, "FAULT_CLOSED", Result.DENIED, "STATE_CONFLICT", None)

    def test_payload_accepts_only_strict_confirmed_transitions(self):
        self.assertIsNone(validate_fault_payload("FAULT_CLOSED", {"status": "REPORTED"}, {"status": "LAB_CLOSED"}))
        self.assertIsNone(validate_fault_payload("FAULT_CLOSED", {"status": "CONFIRMED"}, {"status": "LAB_CLOSED"}))
        valid = (
            ("FAULT_CONFIRMED", "REPORTED", "CONFIRMED"),
            ("FAULT_DISMISSED", "REPORTED", "DISMISSED"),
            ("FAULT_RESOLVED", "CONFIRMED", "RESOLVED"),
            ("FAULT_SCRAPPED", "CONFIRMED", "SCRAPPED"),
        )
        for action, old, new in valid:
            self.assertIsNone(validate_fault_payload(
                action, {"status": old}, {"status": new},
            ))
        self.assertIsNone(validate_fault_payload(
            "EQUIPMENT_BOOKING_REOPENED",
            {"booking_open": False}, {"booking_open": True},
        ))

        invalid_payloads = (
            ("FAULT_CLOSED", None, {"status": "LAB_CLOSED"}),
            ("FAULT_CLOSED", {"status": "LAB_CLOSED"}, {"status": "LAB_CLOSED"}),
            ("FAULT_CLOSED", {"status": "DISMISSED"}, {"status": "LAB_CLOSED"}),
            ("FAULT_CLOSED", {"status": "REPORTED", "closure_note": "private"}, {"status": "LAB_CLOSED"}),
            ("FAULT_CLOSED", {"status": "REPORTED"}, {"status": "LAB_CLOSED", "closure_note": "解散关闭"}),
            ("FAULT_CLOSED", {"status": "REPORTED"}, None),
            ("FAULT_CONFIRMED", {"status": "CONFIRMED"}, {"status": "CONFIRMED"}),
            ("FAULT_CONFIRMED", {"status": "REPORTED"}, {"status": "CONFIRMED", "note": "x"}),
            ("FAULT_DISMISSED", {"status": "CONFIRMED"}, {"status": "DISMISSED"}),
            ("FAULT_DISMISSED", {"status": "REPORTED"}, {"status": "DISMISSED", "note": "误报"}),
            ("FAULT_RESOLVED", {"status": "REPORTED"}, {"status": "RESOLVED"}),
            ("FAULT_SCRAPPED", {"status": "REPORTED"}, {"status": "SCRAPPED"}),
            ("FAULT_SCRAPPED", {"status": "CONFIRMED"}, {"status": "RESOLVED"}),
            ("EQUIPMENT_BOOKING_REOPENED", {"booking_open": True}, {"booking_open": True}),
            ("EQUIPMENT_BOOKING_REOPENED", {"booking_open": False}, {"booking_open": False}),
            ("EQUIPMENT_BOOKING_REOPENED", {"booking_open": 0}, {"booking_open": 1}),
            ("EQUIPMENT_BOOKING_REOPENED", {"booking_open": False, "fault_id": 42}, {"booking_open": True}),
            ("EQUIPMENT_BOOKING_REOPENED", None, {"booking_open": True}),
            ("EQUIPMENT_BOOKING_REOPENED", {"booking_open": False}, {"booking_open": True, "note": "x"}),
        )
        for action, before, after in invalid_payloads:
            with self.subTest(action=action, before=before, after=after), self.assertRaises(ValueError):
                validate_fault_payload(action, before, after)
        with self.assertRaises(ValueError):
            validate_fault_payload("FAULT_REPORTED", None, {"status": "REPORTED"})
