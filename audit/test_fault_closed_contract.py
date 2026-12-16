"""FAULT_CLOSED audit contract, checked without database access."""
from datetime import UTC, datetime

from django.test import SimpleTestCase

from audit.fault_contract import FAULT_ACTIONS, target_for, validate_fault_fields, validate_fault_payload
from audit.models import Result
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

_NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)


def _ctx(role=ActorRole.PLATFORM_ADMIN, scope=Scope.LAB, lab_id=7, actor_id=11):
    return OperationContext(actor_id, role, scope, lab_id, _NOW, "req", "event", None)


class FaultClosedAuditContractTests(SimpleTestCase):
    def test_action_set_and_target(self):
        self.assertEqual(FAULT_ACTIONS, {"FAULT_CLOSED"})
        self.assertEqual(target_for("FAULT_CLOSED"), "FAULT_REPORT")
        for unsupported in ("FAULT_REPORTED", "FAULT_CONFIRMED", "EQUIPMENT_STATUS_CHANGED"):
            with self.subTest(unsupported=unsupported), self.assertRaises(ValueError):
                target_for(unsupported)

    def test_success_requires_platform_admin_lab_scope_reason_and_real_target(self):
        self.assertIsNone(validate_fault_fields(_ctx(), "FAULT_CLOSED", Result.SUCCESS, "LAB_DISSOLVED", 42))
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
            (_ctx(), "FAULT_CONFIRMED", Result.SUCCESS, "LAB_DISSOLVED", 42),
        )
        for ctx, action, result, reason, target in invalid:
            with self.subTest(ctx=ctx, action=action, result=result, reason=reason, target=target):
                with self.assertRaises(ValueError):
                    validate_fault_fields(ctx, action, result, reason, target)

    def test_payload_accepts_only_strict_open_to_lab_closed_status_snapshots(self):
        for before in ({"status": "REPORTED"}, {"status": "CONFIRMED"}):
            self.assertIsNone(validate_fault_payload("FAULT_CLOSED", before, {"status": "LAB_CLOSED"}))

        invalid_payloads = (
            (None, {"status": "LAB_CLOSED"}),
            ({"status": "LAB_CLOSED"}, {"status": "LAB_CLOSED"}),
            ({"status": "DISMISSED"}, {"status": "LAB_CLOSED"}),
            ({"status": "RESOLVED"}, {"status": "LAB_CLOSED"}),
            ({"status": "REPORTED", "closure_note": "private"}, {"status": "LAB_CLOSED"}),
            ({"status": "CONFIRMED", "fault_id": 42}, {"status": "LAB_CLOSED"}),
            ({"status": "REPORTED"}, {"status": "RESOLVED"}),
            ({"status": "REPORTED"}, {"status": "LAB_CLOSED", "closure_note": "解散关闭"}),
            ({"status": "REPORTED"}, {"status": "LAB_CLOSED", "fault_id": 42}),
            ({"status": "REPORTED"}, None),
            ({"status": "REPORTED"}, "LAB_CLOSED"),
        )
        for before, after in invalid_payloads:
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                validate_fault_payload("FAULT_CLOSED", before, after)
        with self.assertRaises(ValueError):
            validate_fault_payload("FAULT_CONFIRMED", {"status": "REPORTED"}, {"status": "LAB_CLOSED"})