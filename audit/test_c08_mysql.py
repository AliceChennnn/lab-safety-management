from dataclasses import replace
from enum import StrEnum

from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import AnonymousAuditContext, DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_savepoint, business_transaction
from equipment.models import Equipment, EquipmentCategory
from equipment.services import mark_equipment_suspected_fault
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class C08AuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(AuditLog, Equipment)
        self.reporter = User.objects.create(username="reporter")
        self.lab = Lab.objects.create(name="Lab", created_by=self.reporter)
        LabMembership.objects.create(lab=self.lab, user=self.reporter)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Category")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="AUDIT-1", name="Device",
        )
        self.ctx = OperationContext(
            self.reporter.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            timezone.now(), "c08-request", "c08-event", "192.0.2.1",
        )
        # Polymorphic targets are supplied by the owning workflow after object binding.
        self.fault = {
            "ctx": self.ctx, "action": Action.FAULT_REPORTED, "result": Result.SUCCESS,
            "target_type": "FAULT_REPORT", "target_id": 101,
            "after_data": {"status": "REPORTED", "occurrence_stage": "BEFORE"},
        }
        self.anomaly = {
            "ctx": self.ctx, "action": Action.USAGE_ANOMALY_MARKED, "result": Result.SUCCESS,
            "target_type": "USAGE_RECORD", "target_id": 202,
            "after_data": {"anomaly_type": "EQUIPMENT_FAULT"},
        }

    def test_success_preserves_reporter_and_distinct_affected_usage_target(self):
        with business_transaction():
            fault = record_event(**self.fault)
            anomaly = record_event(**self.anomaly)
        for log, event in ((fault, self.fault), (anomaly, self.anomaly)):
            log.refresh_from_db()
            self.assertEqual(log.action, event["action"])
            self.assertEqual(log.actor_id, self.reporter.pk)
            self.assertEqual(log.actor_role, ActorRole.MEMBER)
            self.assertEqual((log.scope, log.lab_id), (Scope.LAB, self.lab.pk))
            self.assertEqual((log.target_type, log.target_id), (event["target_type"], event["target_id"]))
            self.assertEqual((log.request_id, log.occurred_at), (self.ctx.request_id, self.ctx.now))
            self.assertEqual(log.source_ip, self.ctx.source_ip)
            self.assertIsNone(log.before_data)
            self.assertEqual(log.after_data, event["after_data"])
            self.assertEqual((log.result, log.reason_code, log.detail), (Result.SUCCESS, "", ""))
        self.assertNotEqual(fault.event_id, anomaly.event_id)

    def test_leader_and_all_fault_stages(self):
        class Stage(StrEnum):
            BEFORE = "BEFORE"

        leader = replace(self.ctx, actor_role=ActorRole.LEADER)
        with business_transaction():
            for stage in ("BEFORE", "DURING", "AFTER", "OTHER", Stage.BEFORE):
                log = record_event(**(self.fault | {
                    "ctx": leader, "after_data": {"status": "REPORTED", "occurrence_stage": stage},
                }))
                self.assertEqual(log.actor_role, ActorRole.LEADER)
        self.assertEqual(AuditLog.objects.count(), 5)

    def test_rejects_incorrect_identity_scope_or_reason(self):
        invalid = (
            {"ctx": replace(self.ctx, scope=Scope.PLATFORM, lab_id=None)},
            {"ctx": replace(self.ctx, actor_role=ActorRole.BUSINESS_USER)},
            {"ctx": replace(self.ctx, actor_role=ActorRole.PLATFORM_ADMIN)},
            {"ctx": AnonymousAuditContext(self.ctx.now, self.ctx.request_id, None)},
            {"ctx": DeniedAuditContext(
                self.reporter.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
                self.ctx.now, self.ctx.request_id, None,
            )},
            {"reason_code": "STATE_CONFLICT"},
        )
        for event in (self.fault, self.anomaly):
            for changes in invalid:
                with self.subTest(action=event["action"], changes=changes), self.assertRaises(ValueError):
                    record_event(**(event | changes))
        self.assertFalse(AuditLog.objects.exists())

    def test_rejects_wrong_or_invalid_targets(self):
        for event in (self.fault, self.anomaly):
            for changes in (
                {"target_type": "USER"}, {"target_type": None, "target_id": None},
                {"target_id": True}, {"target_id": 0}, {"target_id": 2**63},
                {"target_id": "101"},
            ):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    record_event(**(event | changes))

    def test_rejects_unapproved_snapshot_fields_and_values(self):
        for event, payloads in (
            (self.fault, (
                {}, {"status": "CONFIRMED", "occurrence_stage": "BEFORE"},
                {"status": "REPORTED", "occurrence_stage": "before"},
                {"status": "REPORTED", "occurrence_stage": []},
                self.fault["after_data"] | {"description": "private"},
                self.fault["after_data"] | {"equipment_id": self.equipment.pk},
            )),
            (self.anomaly, (
                {}, {"anomaly_type": "OVERDUE"},
                self.anomaly["after_data"] | {"usage_id": 202},
                self.anomaly["after_data"] | {"detail": "private"},
            )),
        ):
            for after in (None, [], *payloads):
                with self.subTest(action=event["action"], after=after), self.assertRaises(ValueError):
                    record_event(**(event | {"after_data": after}))
            with self.assertRaises(ValueError):
                record_event(**event, before_data={})
        self.assertFalse(AuditLog.objects.exists())

    def test_requires_public_business_transaction(self):
        for event in (self.fault, self.anomaly):
            with self.assertRaises(TransactionManagementError):
                record_event(**event)
            with transaction.atomic(), self.assertRaises(TransactionManagementError):
                record_event(**event)
        self.assertFalse(AuditLog.objects.exists())

    def test_rejects_unsuccessful_results_without_reclassifying_them_as_success(self):
        denial = DeniedAuditContext(
            None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, self.ctx.now, self.ctx.request_id, None,
        )
        for event in (self.fault, self.anomaly):
            for result in (Result.DENIED, Result.FAILED):
                with self.subTest(action=event["action"], result=result):
                    with self.assertRaises(ValueError):
                        record_event(**(event | {"result": result}))
                    with self.assertRaises(ValueError):
                        record_denial(
                            ctx=denial, action=event["action"], result=result, reason_code="SERVICE_UNAVAILABLE",
                        )
        self.assertFalse(AuditLog.objects.exists())

    def test_success_audits_and_equipment_change_roll_back_together(self):
        with self.assertRaises(StateConflict), business_transaction(), business_savepoint():
            mark_equipment_suspected_fault(equipment_id=self.equipment.pk, ctx=self.ctx)
            record_event(**self.fault)
            record_event(**self.anomaly)
            raise StateConflict()
        self.equipment.refresh_from_db()
        self.assertEqual((self.equipment.status, self.equipment.booking_open), (Equipment.Status.AVAILABLE, True))
        self.assertFalse(AuditLog.objects.exists())

    def test_either_audit_insert_failure_rolls_back_business_and_prior_audit(self):
        missing_actor = replace(self.ctx, actor_id=2**63 - 1)
        for failed_action in (Action.FAULT_REPORTED, Action.USAGE_ANOMALY_MARKED):
            with self.subTest(failed_action=failed_action):
                with self.assertRaises(IntegrityError), business_transaction(), business_savepoint():
                    mark_equipment_suspected_fault(equipment_id=self.equipment.pk, ctx=self.ctx)
                    for event in (self.fault, self.anomaly):
                        ctx = missing_actor if event["action"] == failed_action else self.ctx
                        record_event(**(event | {"ctx": ctx}))
                self.equipment.refresh_from_db()
                self.assertTrue(self.equipment.booking_open)
                self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
                self.assertFalse(AuditLog.objects.exists())
