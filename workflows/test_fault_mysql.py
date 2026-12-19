from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.exceptions import AccessDenied, AuthRequired, InvalidInput, ResourceNotFound
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice.models import Notification
from notice.services import NotificationContractError
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord

from . import fault as workflow
from .c_context import lab_operation


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class _FaultFixtures(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.actor = User.objects.create_user(username="reporter")
        self.lab = Lab.objects.create(name="Optics", created_by=self.actor)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.actor)
        self.leader = self.make_member("leader", LabMembership.Role.LEADER)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Microscopes")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, name="Microscope", asset_code="F-01",
        )
        self.ctx = self.login(self.actor)

    def make_member(self, username, role):
        user = User.objects.create_user(username=username)
        return LabMembership.objects.create(lab=self.lab, user=user, role=role)

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        result = authenticate_login(
            username=user.username, password=secret, expected_type=User.AccountType.BUSINESS,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, result.session_key, uuid4().hex, None)

    def make_reservation(self, membership, status):
        start_at = timezone.now() - timedelta(minutes=5)
        end_at = start_at + timedelta(minutes=30)
        return Reservation.objects.create(
            equipment=self.equipment, membership=membership, start_at=start_at, end_at=end_at,
            effective_end_at=end_at, status=status, approval_method=Reservation.ApprovalMethod.MANUAL,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )

    def make_active_usage(self, membership):
        reservation = self.make_reservation(membership, Reservation.Status.IN_USE)
        usage = UsageRecord.objects.create(
            reservation=reservation, started_at=reservation.start_at, start_condition="NORMAL",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        return usage

    def report(self, **overrides):
        params = {
            "request_ctx": self.ctx, "lab_id": self.lab.pk, "equipment_id": self.equipment.pk,
            "description": "Excess noise", "occurrence_stage": FaultReport.OccurrenceStage.OTHER,
        }
        return workflow.report_fault(**(params | overrides))

    def proxy_report(self, *, request_ctx, usage_id, delegated_usage_id, occurrence_stage):
        equipment_id = self.equipment.pk
        with lab_operation(
            request_ctx=request_ctx, lab_id=self.lab.pk,
            plan=lambda _: workflow.plan_fault_report(lab_id=self.lab.pk, equipment_id=equipment_id),
        ) as ctx:
            return workflow.report_fault_in_transaction(
                equipment_id=equipment_id, description="Detected during safe stop",
                occurrence_stage=occurrence_stage, ctx=ctx, usage_id=usage_id,
                delegated_usage_id=delegated_usage_id,
            )


class FirstFaultWorkflowMySQLTests(_FaultFixtures):
    def test_first_report_with_no_effective_leader_keeps_the_safety_writes(self):
        User.objects.filter(pk=self.leader.user_id).update(is_active=False)
        usage = self.make_active_usage(self.member)

        result = self.report()

        self.assertTrue(result.created)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
        self.assertFalse(self.equipment.booking_open)
        self.assertTrue(ActiveFault.objects.filter(fault=result.report).exists())
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="EQUIPMENT_FAULT").exists())
        self.assertTrue(AuditLog.objects.filter(
            action=Action.FAULT_REPORTED, result=Result.SUCCESS, target_id=result.report.pk,
        ).exists())
        self.assertEqual(
            list(Notification.objects.values_list("event_type", "recipient_id")),
            [("USAGE_ANOMALY_USER", self.actor.pk)],
        )

    def test_first_report_closes_booking_and_repeat_preserves_all_first_writes(self):
        pending = self.make_reservation(self.member, Reservation.Status.PENDING)
        result = self.report()
        duplicate = self.report(description="New description")

        self.assertTrue(result.created)
        self.assertFalse(duplicate.created)
        self.assertEqual(duplicate.report.pk, result.report.pk)
        self.assertEqual(duplicate.report.description, "Excess noise")
        self.assertEqual(duplicate.report.reporter_id, self.member.pk)
        self.assertEqual(ActiveFault.objects.get().fault_id, result.report.pk)
        self.assertEqual(FaultReport.objects.count(), 1)
        self.equipment.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(pending.status, Reservation.Status.PENDING)

        log = AuditLog.objects.get(action=Action.FAULT_REPORTED)
        self.assertEqual((log.actor_id, log.lab_id, log.target_id),
                         (self.actor.pk, self.lab.pk, result.report.pk))
        self.assertEqual(log.after_data, {"status": "REPORTED", "occurrence_stage": "OTHER"})
        alarm = Notification.objects.get()
        self.assertEqual((alarm.event_type, alarm.recipient_id, alarm.target_id),
                         ("FAULT_SUSPECTED", self.leader.user_id, result.report.pk))

    def test_active_owner_who_is_leader_receives_only_owner_anomaly_template(self):
        second_leader = self.make_member("second-leader", LabMembership.Role.LEADER)
        usage = self.make_active_usage(self.leader)
        self.report()

        anomaly = UsageAnomaly.objects.get(usage=usage)
        self.assertEqual(anomaly.anomaly_type, UsageAnomaly.Type.EQUIPMENT_FAULT)
        self.assertEqual(ActiveUsage.objects.get().usage_id, usage.pk)
        usage.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertEqual(usage.authorization_ended_at, anomaly.occurred_at)
        log = AuditLog.objects.get(action=Action.USAGE_ANOMALY_MARKED)
        self.assertEqual((log.actor_id, log.target_id), (self.actor.pk, usage.pk))
        self.assertCountEqual(
            Notification.objects.filter(target_type="USAGE_RECORD").values_list("recipient_id", "event_type"),
            [(self.leader.user_id, "USAGE_ANOMALY_USER"), (second_leader.user_id, "USAGE_ANOMALY_LEADER")],
        )

    def test_anomaly_already_recorded_creates_no_duplicate_anomaly_side_effects(self):
        usage = self.make_active_usage(self.member)
        UsageAnomaly.objects.create(
            usage=usage, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT, occurred_at=usage.started_at,
        )
        self.report()
        self.assertEqual(UsageAnomaly.objects.filter(usage=usage).count(), 1)
        self.assertFalse(AuditLog.objects.filter(action=Action.USAGE_ANOMALY_MARKED).exists())
        self.assertFalse(Notification.objects.filter(target_type="USAGE_RECORD").exists())
        self.assertEqual(Notification.objects.get().event_type, "FAULT_SUSPECTED")

    def test_failure_of_required_notice_rolls_back_entire_report(self):
        usage = self.make_active_usage(self.member)
        write_notices = workflow.notice.create_notifications

        def fail_last_notice(**kwargs):
            if kwargs["event_type"] == "FAULT_SUSPECTED":
                raise NotificationContractError("test failure")
            return write_notices(**kwargs)

        with patch.object(workflow.notice, "create_notifications", side_effect=fail_last_notice):
            with self.assertRaises(NotificationContractError):
                self.report()
        self.equipment.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertTrue(self.equipment.booking_open)
        self.assertIsNone(usage.authorization_ended_at)
        self.assertEqual(ActiveUsage.objects.get().usage_id, usage.pk)
        for model in (FaultReport, ActiveFault, UsageAnomaly, Notification):
            self.assertFalse(model.objects.exists())
        self.assertFalse(AuditLog.objects.filter(
            action__in=(Action.FAULT_REPORTED, Action.USAGE_ANOMALY_MARKED),
            result=Result.SUCCESS,
        ).exists())

    def test_proxy_association_requires_exact_active_usage_and_current_leader(self):
        usage = self.make_active_usage(self.member)
        leader_ctx = self.login(self.leader.user)
        params = {
            "request_ctx": leader_ctx, "usage_id": usage.pk, "delegated_usage_id": usage.pk,
            "occurrence_stage": FaultReport.OccurrenceStage.AFTER,
        }
        with self.assertRaises(AccessDenied):
            self.proxy_report(**(params | {"request_ctx": self.ctx}))
        with self.assertRaises(InvalidInput):
            self.proxy_report(**(params | {"occurrence_stage": FaultReport.OccurrenceStage.BEFORE}))
        with self.assertRaises(ResourceNotFound):
            self.proxy_report(**(params | {"usage_id": usage.pk + 1, "delegated_usage_id": usage.pk + 1}))
        self.assertFalse(FaultReport.objects.exists())

        result = self.proxy_report(**params)
        self.assertEqual((result.report.reporter_id, result.report.usage_id), (self.leader.pk, usage.pk))
        self.assertEqual(ActiveUsage.objects.get().usage_id, usage.pk)
        self.assertEqual(AuditLog.objects.get(action=Action.USAGE_ANOMALY_MARKED).actor_id, self.leader.user_id)

    def test_revoked_session_cannot_create_report_or_close_booking(self):
        Session.objects.filter(pk=self.ctx.session_key).delete()
        with self.assertRaises(AuthRequired):
            self.report()
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)
        self.assertFalse(FaultReport.objects.exists())
