"""B04/P04 qualification audit contract, checked without database access."""
from datetime import UTC, datetime

from django.test import SimpleTestCase

from audit.models import Result
from audit.qualification_contract import QUAL_ACTIONS, target_for, validate_fields, validate_payload
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

_NOW = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)


def _operation(role=ActorRole.LEADER, scope=Scope.LAB, lab_id=7):
    return OperationContext(11, role, scope, lab_id, _NOW, "req", "event", None)


def _denial(scope=Scope.PLATFORM, lab_id=None):
    return DeniedAuditContext(11, ActorRole.BUSINESS_USER, scope, lab_id, _NOW, "req", None)


class QualificationAuditContractTests(SimpleTestCase):
    def test_action_set_and_targets_are_the_four_first_acquisition_events(self):
        self.assertEqual(QUAL_ACTIONS, {
            "QUALIFICATION_SUBMITTED", "QUALIFICATION_APPROVED",
            "QUALIFICATION_REJECTED", "QUALIFICATION_GRANTED",
        })
        self.assertEqual(target_for("QUALIFICATION_SUBMITTED"), "QUALIFICATION_REQUEST")
        self.assertEqual(target_for("QUALIFICATION_APPROVED"), "QUALIFICATION_REQUEST")
        self.assertEqual(target_for("QUALIFICATION_REJECTED"), "QUALIFICATION_REQUEST")
        self.assertEqual(target_for("QUALIFICATION_GRANTED"), "QUALIFICATION")
        for unsupported in ("QUALIFICATION_REVOKED", "LAB_JOIN_APPROVED", "USER"):
            with self.subTest(unsupported=unsupported), self.assertRaises(ValueError):
                target_for(unsupported)

    def test_success_requires_a_verified_lab_role(self):
        self.assertIsNone(validate_fields(_operation(), "QUALIFICATION_SUBMITTED", Result.SUCCESS, None, 3))
        for ctx, action in (
            (_operation(ActorRole.MEMBER), "QUALIFICATION_APPROVED"),
            (_operation(ActorRole.MEMBER), "QUALIFICATION_REJECTED"),
            (_operation(ActorRole.MEMBER), "QUALIFICATION_GRANTED"),
            (_operation(ActorRole.PLATFORM_ADMIN), "QUALIFICATION_SUBMITTED"),
            (_operation(scope=Scope.PLATFORM, lab_id=None), "QUALIFICATION_SUBMITTED"),
            (_denial(), "QUALIFICATION_SUBMITTED"),
        ):
            with self.subTest(action=action, ctx=ctx), self.assertRaises(ValueError):
                validate_fields(ctx, action, Result.SUCCESS, None, 3)
        with self.assertRaises(ValueError):
            validate_fields(_operation(), "QUALIFICATION_SUBMITTED", Result.SUCCESS, "STATE_CONFLICT", 3)

    def test_denial_requires_platform_scope_without_a_client_target(self):
        self.assertIsNone(validate_fields(_denial(), "QUALIFICATION_GRANTED", Result.DENIED,
                                          "PERMISSION_DENIED", None))
        self.assertIsNone(validate_fields(_denial(), "QUALIFICATION_APPROVED", Result.FAILED,
                                          "TRANSACTION_MANAGEMENT_ERROR", None))
        for kwargs in (
            dict(ctx=_denial(scope=Scope.LAB, lab_id=7), result=Result.DENIED, reason_code="PERMISSION_DENIED",
                 target_id=None),
            dict(ctx=_denial(), result=Result.DENIED, reason_code="PERMISSION_DENIED", target_id=3),
            dict(ctx=_denial(), result=Result.DENIED, reason_code="STATE_CONFLICT_ALT", target_id=None),
            dict(ctx=_denial(), result=Result.FAILED, reason_code="PERMISSION_DENIED", target_id=None),
            dict(ctx=_operation(), result=Result.DENIED, reason_code="PERMISSION_DENIED", target_id=None),
        ):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                validate_fields(kwargs["ctx"], "QUALIFICATION_APPROVED", kwargs["result"],
                                kwargs["reason_code"], kwargs["target_id"])

    def test_payload_whitelist_accepts_only_status_snapshots(self):
        self.assertIsNone(validate_payload("QUALIFICATION_SUBMITTED", None, {"status": "PENDING"}))
        self.assertIsNone(validate_payload("QUALIFICATION_APPROVED", {"status": "PENDING"},
                                           {"status": "APPROVED", "qualification_id": 4}))
        self.assertIsNone(validate_payload("QUALIFICATION_REJECTED", {"status": "PENDING"}, {"status": "REJECTED"}))
        self.assertIsNone(validate_payload("QUALIFICATION_GRANTED", None, {"status": "ACTIVE"}))

    def test_payload_whitelist_rejects_private_and_unexpected_fields(self):
        cases = (
            ("QUALIFICATION_SUBMITTED", None, {"status": "PENDING", "trainer": "x"}),
            ("QUALIFICATION_SUBMITTED", {"status": "PENDING"}, {"status": "PENDING"}),
            ("QUALIFICATION_APPROVED", {"status": "PENDING"}, {"status": "APPROVED"}),
            ("QUALIFICATION_APPROVED", {"status": "PENDING"},
             {"status": "APPROVED", "qualification_id": 4, "training_evidence": "x"}),
            ("QUALIFICATION_APPROVED", {"status": "PENDING"}, {"status": "APPROVED", "qualification_id": True}),
            ("QUALIFICATION_APPROVED", {"status": "PENDING"}, {"status": "APPROVED", "qualification_id": 0}),
            ("QUALIFICATION_APPROVED", {"status": "REJECTED"}, {"status": "APPROVED", "qualification_id": 4}),
            ("QUALIFICATION_REJECTED", {"status": "PENDING"}, {"status": "REJECTED", "review_reason": "private"}),
            ("QUALIFICATION_REJECTED", None, {"status": "REJECTED"}),
            ("QUALIFICATION_GRANTED", None, {"status": "ACTIVE", "expires_at": "2027-01-01"}),
            ("QUALIFICATION_REVOKED", None, {"status": "REVOKED"}),
        )
        for action, before, after in cases:
            with self.subTest(action=action, after=after), self.assertRaises(ValueError):
                validate_payload(action, before, after)