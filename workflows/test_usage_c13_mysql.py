from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import IntegrityError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit import services as audit
from audit.models import AuditLog, Result
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice import services as notice
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation
from reservation.services import allocate_reservation_slots
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows.usage import finish_usage, start_usage
from workflows.qualification_regrant import regrant_qualification
from workflows.qualification_expiry import process_due_qualifications


class C13UsageAuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(AuditLog, Notification, Reservation, UsageRecord, ActiveUsage, UsageAnomaly)
        anchor = timezone.now() + timedelta(hours=2)
        self.start_at = anchor.replace(minute=0, second=0, microsecond=0)
        self.end_at = self.start_at + timedelta(hours=2)
        self.password = uuid4().hex
        self.owner = User.objects.create_user(username="c13-usage-owner", password=self.password)
        self.leader = User.objects.create_user(username="c13-usage-leader", password=self.password)
        self.lab = Lab.objects.create(name="C13 Lab", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.leader_membership = LabMembership.objects.create(
            lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER,
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="C13 Category", training_version=3)
        self.device = Equipment.objects.create(
            lab=self.lab, category=self.category, name="C13 Device", asset_code="C13-USE",
        )
        Qualification.objects.create(
            membership=self.member, category=self.category,
            valid_from=self.start_at - timedelta(days=1), expires_at=self.end_at,
            granted_by=self.leader, trainer="Trainer", training_date=self.start_at.date(),
            training_evidence="Evidence", training_version=self.category.training_version,
            category_name_snapshot=self.category.name, lab_name_snapshot=self.lab.name,
        )
        self.reservation = Reservation.objects.create(
            pk=20_003, membership=self.member, equipment=self.device,
            status=Reservation.Status.APPROVED, approval_method=Reservation.ApprovalMethod.AUTO,
            start_at=self.start_at, end_at=self.end_at, effective_end_at=self.end_at,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.device.name,
        )
        ctx = OperationContext(
            actor_id=self.owner.pk, actor_role=ActorRole.MEMBER, scope=Scope.LAB, lab_id=self.lab.pk,
            now=self.start_at - timedelta(hours=1), request_id=uuid4().hex,
            event_key="c13-fixture", source_ip=None,
        )
        with business_transaction():
            allocate_reservation_slots(self.reservation.pk, ctx=ctx)

    def login(self, user, now):
        request_id = uuid4().hex
        source_ip = "192.0.2.27"
        with patch("django.utils.timezone.now", return_value=now):
            result = authenticate_login(
                username=user.username, password=self.password, expected_type=User.AccountType.BUSINESS,
                request_ctx=LoginRequest(request_id, source_ip),
            )
        self.assertIsNotNone(result.session_key)
        return RequestContext(user.pk, result.session_key, uuid4().hex, source_ip)

    def activity(self, request):
        session = Session.objects.get(session_key=request.session_key)
        return parse_datetime(session.get_decoded()["last_activity_at"])

    def start(self):
        login = self.login(self.owner, self.start_at - timedelta(minutes=2))
        with patch("django.utils.timezone.now", return_value=self.start_at):
            usage = start_usage(request_ctx=login, lab_id=self.lab.pk, reservation_id=self.reservation.pk)
        self.assertIsInstance(usage, UsageRecord)
        self.assertNotEqual(usage.pk, self.reservation.pk)
        self.assertEqual(self.activity(login), self.start_at)
        return usage, login

    def finish(self, usage, login, now, **values):
        args = {"condition": "NORMAL", "confirmed_stopped": True}
        args.update(values)
        with patch("django.utils.timezone.now", return_value=now):
            return finish_usage(request_ctx=login, lab_id=self.lab.pk, usage_id=usage.pk, **args)

    def assert_audit(self, *, action, usage, user, role, now, snapshot):
        row = AuditLog.objects.get(action=action)
        self.assertEqual((row.target_type, row.target_id), ("USAGE_RECORD", usage.pk))
        self.assertEqual((row.actor_id, row.actor_role), (user.pk if user else None, role))
        self.assertEqual((row.lab_id, row.scope, row.result), (self.lab.pk, Scope.LAB, Result.SUCCESS))
        self.assertEqual(row.occurred_at, now)
        self.assertIsNone(row.before_data)
        self.assertEqual(row.after_data, snapshot)
        self.assertEqual((row.reason_code, row.detail), ("", ""))
        if user is None:
            self.assertIsNone(row.source_ip)
        return row

    def test_real_session_start_and_owner_finish_are_audited_with_slot_cutoff(self):
        usage, owner_login = self.start()
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.IN_USE)
        self.assertEqual(ActiveUsage.objects.get(equipment=self.device).usage_id, usage.pk)
        self.assert_audit(
            action="USAGE_STARTED", usage=usage, user=self.owner, role=ActorRole.MEMBER,
            now=self.start_at, snapshot={"start_condition": "NORMAL"},
        )

        now = self.start_at + timedelta(minutes=17)
        finished = self.finish(usage, owner_login, now, remark="private owner remark")
        self.assertEqual((finished.ended_at, finished.ended_by_id), (now, self.owner.pk))
        self.assertEqual(finished.remark, "private owner remark")
        self.assertEqual(self.activity(owner_login), now)
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.COMPLETED)
        self.assertEqual((self.reservation.start_at, self.reservation.end_at), (self.start_at, self.end_at))
        self.assertEqual(self.reservation.effective_end_at, self.start_at + timedelta(minutes=30))
        self.assertEqual(list(self.reservation.slots.values_list("slot_start", flat=True)), [self.start_at])
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())
        self.assert_audit(
            action="USAGE_ENDED", usage=usage, user=self.owner, role=ActorRole.MEMBER, now=now,
            snapshot={"end_condition": "NORMAL", "end_method": "OWNER"},
        )

    def test_delegate_fault_end_uses_leader_attribution_and_keeps_private_text_out_of_audit(self):
        usage, _ = self.start()
        now = self.start_at + timedelta(minutes=12)
        leader_login = self.login(self.leader, now - timedelta(minutes=2))
        finished = self.finish(
            usage, leader_login, now, condition="FAULT", reason=" private leader reason ",
            remark="private leader remark", fault_description="private fault description",
        )
        self.assertEqual((finished.ended_by_id, finished.end_method), (self.leader.pk, UsageRecord.EndMethod.LEADER))
        self.assertEqual((finished.end_reason, finished.remark), ("private leader reason", "private leader remark"))
        self.assertEqual(self.activity(leader_login), now)
        report = FaultReport.objects.get(usage=usage, equipment=self.device)
        self.assertEqual(report.reporter_id, self.leader_membership.pk)
        self.assertEqual(report.occurrence_stage, FaultReport.OccurrenceStage.AFTER)
        self.assertTrue(ActiveFault.objects.filter(equipment=self.device, fault=report).exists())
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())
        self.device.refresh_from_db()
        self.assertEqual((self.device.status, self.device.booking_open), (Equipment.Status.SUSPECTED_FAULT, False))
        self.assert_audit(
            action="USAGE_ENDED_BY_LEADER", usage=usage, user=self.leader, role=ActorRole.LEADER, now=now,
            snapshot={"end_condition": "FAULT", "end_method": "LEADER"},
        )
        self.assert_audit(
            action="USAGE_ANOMALY_MARKED", usage=usage, user=self.leader, role=ActorRole.LEADER, now=now,
            snapshot={"anomaly_type": "EQUIPMENT_FAULT"},
        )
        report_audit = AuditLog.objects.get(action="FAULT_REPORTED")
        self.assertEqual((report_audit.target_id, report_audit.actor_id), (report.pk, self.leader.pk))
        self.assertIsNone(report_audit.before_data)
        self.assertEqual(report_audit.after_data, {"status": "REPORTED", "occurrence_stage": "AFTER"})

    def test_system_overdue_is_independent_idempotent_and_keeps_actual_occupation(self):
        Qualification.objects.filter(membership=self.member, category=self.category).update(
            expires_at=self.end_at + timedelta(days=1),
        )
        usage, _ = self.start()
        observed = self.end_at + timedelta(minutes=2)
        owner_login = self.login(self.owner, observed - timedelta(minutes=1))
        for now in (observed, observed + timedelta(minutes=1)):
            with self.assertRaises(StateConflict):
                self.finish(usage, owner_login, now, confirmed_stopped=False)
        self.assertEqual(self.activity(owner_login), observed - timedelta(minutes=1))
        usage.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertEqual((usage.authorization_ended_at, usage.authorization_end_reason), (self.end_at, "OVERDUE"))
        self.assertEqual(self.reservation.status, Reservation.Status.IN_USE)
        self.assertEqual(self.reservation.slots.count(), 4)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage, equipment=self.device).exists())
        anomaly = UsageAnomaly.objects.get(usage=usage)
        self.assertEqual(
            (anomaly.anomaly_type, anomaly.occurred_at, anomaly.detected_at),
            (UsageAnomaly.Type.OVERDUE, self.end_at, observed),
        )
        self.assert_audit(
            action="USAGE_OVERDUE", usage=usage, user=None, role=ActorRole.SYSTEM, now=observed,
            snapshot={"anomaly_type": "OVERDUE"},
        )
        event_key = f"usage_anomaly:{anomaly.pk}:1:overdue"
        self.assertCountEqual(
            Notification.objects.values_list("event_type", "recipient_id", "target_type", "target_id", "event_key"),
            [
                ("USAGE_ANOMALY_USER", self.owner.pk, "USAGE_RECORD", usage.pk, event_key),
                ("USAGE_ANOMALY_LEADER", self.leader.pk, "USAGE_RECORD", usage.pk, event_key),
            ],
        )
        self.assertFalse(AuditLog.objects.filter(
            action__in=("USAGE_ENDED", "USAGE_ENDED_BY_LEADER"),
            result=Result.SUCCESS,
        ).exists())

    def test_failed_finish_audit_rolls_back_fault_notice_and_stop_together(self):
        usage, _ = self.start()
        now = self.start_at + timedelta(minutes=12)
        leader_login = self.login(self.leader, now - timedelta(minutes=2))
        real_record_event = audit.record_event

        def failure(**values):
            if values["action"] == audit.Action.USAGE_ENDED_BY_LEADER:
                raise IntegrityError("C13 injected required end audit failure")
            return real_record_event(**values)

        with patch.object(audit, "record_event", side_effect=failure), self.assertRaisesRegex(IntegrityError, "end audit"):
            self.finish(
                usage, leader_login, now, condition="FAULT", reason="Confirmed stopped",
                fault_description="Casing damaged",
            )

        usage.refresh_from_db()
        self.reservation.refresh_from_db()
        self.device.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertIsNone(usage.authorization_ended_at)
        self.assertEqual(self.reservation.status, Reservation.Status.IN_USE)
        self.assertEqual(self.reservation.slots.count(), 4)
        self.assertEqual((self.device.status, self.device.booking_open), (Equipment.Status.AVAILABLE, True))
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(FaultReport.objects.exists())
        self.assertFalse(ActiveFault.objects.exists())
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(
            action__in=("FAULT_REPORTED", "USAGE_ANOMALY_MARKED", "USAGE_ENDED_BY_LEADER"),
            result=Result.SUCCESS,
        ).exists())
        self.assertEqual(self.activity(leader_login), now - timedelta(minutes=2))

    def test_failed_second_overdue_notification_rolls_back_first_notice_and_system_audit(self):
        Qualification.objects.filter(membership=self.member, category=self.category).update(
            expires_at=self.end_at + timedelta(days=1),
        )
        usage, _ = self.start()
        now = self.end_at + timedelta(minutes=1)
        owner_login = self.login(self.owner, now - timedelta(minutes=1))
        real_create_notifications = notice.create_notifications

        def failure(**values):
            if values["event_type"] == "USAGE_ANOMALY_LEADER":
                raise notice.NotificationContractError("C13 injected required leader notice failure")
            return real_create_notifications(**values)

        with (
            patch.object(notice, "create_notifications", side_effect=failure),
            self.assertRaisesRegex(notice.NotificationContractError, "leader notice"),
        ):
            self.finish(usage, owner_login, now, confirmed_stopped=False)

        usage.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertIsNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="USAGE_OVERDUE").exists())

    def _shorten_during_usage(self):
        usage, _ = self.start()
        grant = Qualification.objects.get(membership=self.member, category=self.category, status="ACTIVE")
        regrant_at = self.start_at + timedelta(minutes=5)
        cutoff = self.start_at + timedelta(minutes=15)
        login = self.login(self.leader, regrant_at - timedelta(minutes=1))
        with patch("django.utils.timezone.now", return_value=regrant_at):
            result = regrant_qualification(
                request_ctx=login, lab_id=self.lab.pk, beneficiary_membership_id=self.member.pk,
                category_id=self.category.pk, trainer="Trainer", training_date=regrant_at.date(),
                training_evidence="Evidence", expected_current_id=grant.pk,
                expected_training_version=self.category.training_version, expires_at=cutoff,
            )
        usage.refresh_from_db()
        self.assertIsNone(usage.authorization_ended_at)
        return usage, result.qualification, cutoff

    def test_finish_before_scheduler_materializes_real_qual_loss_and_keeps_earliest_cutoff(self):
        usage, grant, cutoff = self._shorten_during_usage()
        now = self.end_at + timedelta(minutes=1)
        login = self.login(self.owner, now - timedelta(minutes=1))
        finished = self.finish(usage, login, now)
        grant.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual((grant.status, grant.invalidated_at), ("EXPIRED", cutoff))
        self.assertEqual((finished.ended_at, finished.authorization_ended_at, finished.authorization_end_reason),
                         (now, cutoff, "QUALIFICATION_LOST"))
        self.assertEqual(self.reservation.status, "COMPLETED")
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertEqual(self.reservation.slots.count(), 4)
        anomaly = UsageAnomaly.objects.get(usage=usage, anomaly_type="QUALIFICATION_LOST")
        self.assertEqual((anomaly.occurred_at, anomaly.detected_at), (cutoff, now))
        self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="OVERDUE").exists())
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=grant.pk,
                                                 actor_role="SYSTEM", result="SUCCESS").count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="USAGE_ANOMALY_MARKED", target_id=usage.pk,
                                                 actor_role="SYSTEM", result="SUCCESS").count(), 1)
        self.assertCountEqual(Notification.objects.filter(
            event_key=f"usage_anomaly:{anomaly.pk}:1:qualification_lost",
        ).values_list("recipient_id", flat=True), [self.owner.pk, self.leader.pk])
        self.assertTrue(Notification.objects.filter(event_key=f"qualification:{grant.pk}:2:expired").exists())
        counts = AuditLog.objects.count(), Notification.objects.count(), UsageAnomaly.objects.count()
        self.assertEqual(process_due_qualifications(lab_id=self.lab.pk, qualification_ids=[grant.pk], now=now), [])
        self.assertEqual(counts, (AuditLog.objects.count(), Notification.objects.count(), UsageAnomaly.objects.count()))

    def test_finish_qualification_notification_failure_preserves_actual_occupation(self):
        usage, grant, cutoff = self._shorten_during_usage()
        now = cutoff + timedelta(minutes=1)
        login = self.login(self.leader, now - timedelta(minutes=1))
        create = notice.create_notifications

        def fail(**values):
            if values["event_type"] == "USAGE_ANOMALY_LEADER":
                raise notice.NotificationContractError("qualification loss notice failed")
            return create(**values)

        # The leader is the active recipient other than the usage owner.
        with patch.object(notice, "create_notifications", side_effect=fail), self.assertRaises(
            notice.NotificationContractError,
        ):
            self.finish(usage, login, now, reason="现场已停止")
        grant.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual(grant.status, "ACTIVE")
        self.assertIsNone(usage.ended_at)
        self.assertIsNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(UsageAnomaly.objects.filter(usage=usage).exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=grant.pk).exists())
        self.assertFalse(Notification.objects.filter(event_key=f"qualification:{grant.pk}:2:expired").exists())

    def test_refused_finish_materializes_due_qualification_without_releasing_occupation(self):
        usage, grant, cutoff = self._shorten_during_usage()
        now = cutoff + timedelta(minutes=1)
        login = self.login(self.owner, now - timedelta(minutes=1))
        with self.assertRaises(StateConflict):
            self.finish(usage, login, now, confirmed_stopped=False)
        grant.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual(grant.status, "EXPIRED")
        self.assertEqual(usage.authorization_ended_at, cutoff)
        self.assertIsNone(usage.ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="QUALIFICATION_LOST").exists())

    def test_delegate_finishes_after_qualification_cutoff_before_overdue(self):
        usage, grant, cutoff = self._shorten_during_usage()
        now = cutoff + timedelta(minutes=1)
        login = self.login(self.leader, now - timedelta(minutes=1))
        result = self.finish(usage, login, now, reason="现场已停止")
        grant.refresh_from_db()
        self.assertEqual((result.ended_at, result.ended_by_id, result.authorization_ended_at),
                         (now, self.leader.pk, cutoff))
        self.assertEqual(result.authorization_end_reason, "QUALIFICATION_LOST")
        self.assertEqual(grant.status, "EXPIRED")
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(UsageAnomaly.objects.filter(usage=usage, anomaly_type="OVERDUE").exists())
        self.assertEqual(AuditLog.objects.filter(action="USAGE_ENDED_BY_LEADER", result="SUCCESS",
                                                 target_id=usage.pk, actor_id=self.leader.pk).count(), 1)
