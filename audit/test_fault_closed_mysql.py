from dataclasses import replace

from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_savepoint, business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class FaultClosedAuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.leader = User.objects.create(username="fault-closed-leader")
        self.admin = User.objects.create(
            username="fault-closed-admin", account_type=User.AccountType.ADMIN,
        )
        self.lab = Lab.objects.create(name="Fault closed audit", created_by=self.leader)
        self.admin_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "fault-closed-request", "fault-closed-event", "192.0.2.10",
        )

    def payload(self, **changes):
        return dict(
            ctx=self.admin_ctx, action=Action.FAULT_CLOSED, target_type="FAULT_REPORT",
            target_id=42, result=Result.SUCCESS, reason_code="LAB_DISSOLVED",
            before_data={"status": "REPORTED"}, after_data={"status": "LAB_CLOSED"},
        ) | changes

    def test_success_records_exact_platform_admin_lab_dissolved_audit(self):
        with business_transaction():
            first = record_event(**self.payload())
            second = record_event(**self.payload(
                target_id=43, before_data={"status": "CONFIRMED"},
                ctx=replace(self.admin_ctx, request_id="other-request"),
            ))
        self.assertNotEqual(first.event_id, second.event_id)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(
            (first.action, first.actor_id, first.actor_role, first.scope, first.lab_id,
             first.target_type, first.target_id, first.result, first.reason_code,
             first.request_id, first.occurred_at, first.source_ip,
             first.before_data, first.after_data, first.detail),
            ("FAULT_CLOSED", self.admin.pk, "PLATFORM_ADMIN", "LAB", self.lab.pk,
             "FAULT_REPORT", 42, "SUCCESS", "LAB_DISSOLVED",
             "fault-closed-request", self.now, "192.0.2.10",
             {"status": "REPORTED"}, {"status": "LAB_CLOSED"}, ""),
        )
        self.assertEqual(
            (second.actor_id, second.target_id, second.before_data, second.after_data),
            (self.admin.pk, 43, {"status": "CONFIRMED"}, {"status": "LAB_CLOSED"}),
        )

    def test_invalid_identity_payload_target_and_denial_do_not_write(self):
        leader_ctx = replace(
            self.admin_ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER,
        )
        platform_ctx = replace(self.admin_ctx, scope=Scope.PLATFORM, lab_id=None)
        denial = DeniedAuditContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
            self.now, "deny-request", None,
        )
        invalid = (
            {"ctx": leader_ctx},
            {"ctx": platform_ctx},
            {"reason_code": None},
            {"reason_code": ""},
            {"reason_code": "REPAIRED"},
            {"target_type": "EQUIPMENT"},
            {"target_id": True},
            {"target_id": 0},
            {"result": Result.DENIED},
            {"result": Result.FAILED},
            {"before_data": None},
            {"before_data": {"status": "DISMISSED"}},
            {"before_data": {"status": "REPORTED", "closure_note": "private"}},
            {"after_data": {"status": "LAB_CLOSED", "closure_note": "private"}},
            {"after_data": {"status": "RESOLVED"}},
        )
        with business_transaction():
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    record_event(**self.payload(**change))
            with self.assertRaises(ValueError):
                record_denial(
                    ctx=denial, action=Action.FAULT_CLOSED, result=Result.DENIED,
                    reason_code="LAB_DISSOLVED", target_type="FAULT_REPORT", target_id=42,
                )
        self.assertFalse(AuditLog.objects.exists())

    def test_fault_lifecycle_and_reopen_actions_persist_exact_leader_snapshots(self):
        leader_ctx = replace(
            self.admin_ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER,
        )
        with business_transaction():
            confirmed = record_event(
                ctx=leader_ctx, action=Action.FAULT_CONFIRMED, target_type="FAULT_REPORT",
                target_id=51, result=Result.SUCCESS, reason_code=None,
                before_data={"status": "REPORTED"}, after_data={"status": "CONFIRMED"},
            )
            dismissed = record_event(
                ctx=leader_ctx, action=Action.FAULT_DISMISSED, target_type="FAULT_REPORT",
                target_id=52, result=Result.SUCCESS, reason_code="",
                before_data={"status": "REPORTED"}, after_data={"status": "DISMISSED"},
            )
            resolved = record_event(
                ctx=leader_ctx, action=Action.FAULT_RESOLVED, target_type="FAULT_REPORT",
                target_id=53, result=Result.SUCCESS, reason_code=None,
                before_data={"status": "CONFIRMED"}, after_data={"status": "RESOLVED"},
            )
            scrapped = record_event(
                ctx=leader_ctx, action=Action.FAULT_SCRAPPED, target_type="FAULT_REPORT",
                target_id=54, result=Result.SUCCESS, reason_code=None,
                before_data={"status": "CONFIRMED"}, after_data={"status": "SCRAPPED"},
            )
            reopened = record_event(
                ctx=leader_ctx, action=Action.EQUIPMENT_BOOKING_REOPENED, target_type="EQUIPMENT",
                target_id=61, result=Result.SUCCESS, reason_code=None,
                before_data={"booking_open": False}, after_data={"booking_open": True},
            )
        self.assertEqual(
            (confirmed.actor_id, confirmed.actor_role, confirmed.target_type, confirmed.target_id,
             confirmed.before_data, confirmed.after_data),
            (self.leader.pk, "LEADER", "FAULT_REPORT", 51,
             {"status": "REPORTED"}, {"status": "CONFIRMED"}),
        )
        self.assertEqual((dismissed.target_id, dismissed.before_data, dismissed.after_data),
                         (52, {"status": "REPORTED"}, {"status": "DISMISSED"}))
        self.assertEqual((resolved.target_id, resolved.before_data, resolved.after_data),
                         (53, {"status": "CONFIRMED"}, {"status": "RESOLVED"}))
        self.assertEqual((scrapped.target_id, scrapped.before_data, scrapped.after_data),
                         (54, {"status": "CONFIRMED"}, {"status": "SCRAPPED"}))
        self.assertEqual((reopened.target_type, reopened.target_id, reopened.before_data, reopened.after_data),
                         ("EQUIPMENT", 61, {"booking_open": False}, {"booking_open": True}))
        self.assertTrue(AuditLog.objects.filter(action=Action.FAULT_CONFIRMED).exists())

    def test_audit_participates_in_caller_savepoint_rollback(self):
        with business_transaction():
            record_event(**self.payload())
            with self.assertRaises(RuntimeError):
                with business_savepoint():
                    record_event(**self.payload(target_id=44))
                    raise RuntimeError("rollback fault close savepoint")
        self.assertEqual(
            list(AuditLog.objects.values_list("target_id", flat=True)),
            [42],
        )