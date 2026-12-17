from datetime import timedelta

from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import ResourceNotFound
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows import fault as workflow
from workflows.c_context import lab_operation

from .models import FaultReport
from .selectors import get_fault_dismissal_recipient_ids, get_fault_dismissal_subject_ids


class FaultDismissalRecipientsMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        user = User.objects.create_user(username="leader")
        self.lab = Lab.objects.create(name="Lab", created_by=user)
        self.leader = LabMembership.objects.create(user=user, lab=self.lab, role=LabMembership.Role.LEADER)
        self.reporter = self.member("reporter")
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Tools")
        self.equipment = self.device("D-01")
        self.now = timezone.now()

    def member(self, username):
        return LabMembership.objects.create(user=User.objects.create_user(username=username), lab=self.lab)

    def device(self, code):
        return Equipment.objects.create(lab=self.lab, category=self.category, name=code, asset_code=code)

    def session(self, membership, request_id):
        user = membership.user
        session = SessionStore()
        session.update(dict(user_id=user.pk, session_version=user.session_version,
                            last_activity_at=timezone.now().isoformat()))
        session.create()
        return RequestContext(user.pk, session.session_key, request_id, None)

    def reservation(self, membership, status, start, *, equipment=None):
        equipment = self.equipment if equipment is None else equipment
        end = start + timedelta(hours=1)
        return Reservation.objects.create(
            membership=membership, equipment=equipment, status=status, start_at=start, end_at=end,
            effective_end_at=end, approval_method=Reservation.ApprovalMethod.MANUAL,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=equipment.name,
        )

    def usage(self, membership, *, equipment=None, active=True):
        equipment = self.equipment if equipment is None else equipment
        row = self.reservation(
            membership, Reservation.Status.IN_USE if active else Reservation.Status.COMPLETED,
            self.now - timedelta(minutes=30), equipment=equipment,
        )
        usage = UsageRecord.objects.create(
            reservation=row, started_at=row.start_at, start_condition="NORMAL",
            ended_at=None if active else self.now,
        )
        if active:
            ActiveUsage.objects.create(equipment=equipment, usage=usage)
        return usage

    def recipients(self, fault, *, now):
        with business_transaction(lab_ids=(self.lab.pk,), request_id="resolve-test"):
            return get_fault_dismissal_recipient_ids(lab_id=self.lab.pk, fault_id=fault.pk, now=now)

    def add_other_audited_anomaly(self, *, usage, report, request_id):
        with business_transaction(lab_ids=(self.lab.pk,), request_id=request_id):
            UsageAnomaly.objects.create(usage=usage, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
                                        occurred_at=report.reported_at, detected_at=report.reported_at)
            record_event(
                ctx=OperationContext(
                    self.reporter.user_id, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
                    report.reported_at, request_id, f"usage:{usage.pk}:fault-test", None,
                ),
                action=Action.USAGE_ANOMALY_MARKED, target_type="USAGE_RECORD", target_id=usage.pk,
                result=Result.SUCCESS, after_data={"anomaly_type": UsageAnomaly.Type.EQUIPMENT_FAULT},
            )

    def test_first_report_anomaly_and_current_unstarted_owners_are_exact(self):
        active = self.member("actual-occupation")
        pending = self.member("pending")
        approved = self.member("approved")
        past = self.member("past")
        other_request = self.member("other-report")
        other_device = self.member("other-device")
        second_device = self.device("D-02")
        self.usage(active)
        fault = workflow.report_fault(
            request_ctx=self.session(self.reporter, "report-one"), lab_id=self.lab.pk,
            equipment_id=self.equipment.pk, description="Excess noise",
            occurrence_stage=FaultReport.OccurrenceStage.OTHER,
        ).report
        self.assertIsNone(fault.usage_id)
        self.assertTrue(AuditLog.objects.filter(action=Action.USAGE_ANOMALY_MARKED, request_id="report-one").exists())
        self.add_other_audited_anomaly(usage=self.usage(other_request, active=False),
                                       report=fault, request_id="another-request")
        self.add_other_audited_anomaly(usage=self.usage(other_device, equipment=second_device, active=False),
                                       report=fault, request_id="report-one")
        decision = fault.reported_at + timedelta(minutes=2)
        self.reservation(pending, Reservation.Status.PENDING, decision + timedelta(minutes=30))
        self.reservation(approved, Reservation.Status.APPROVED, decision - timedelta(minutes=14))
        self.reservation(past, Reservation.Status.PENDING, decision)
        self.reservation(past, Reservation.Status.APPROVED, decision - timedelta(minutes=15))
        self.reservation(past, Reservation.Status.CANCELLED, decision + timedelta(hours=1))
        self.reservation(other_device, Reservation.Status.PENDING, decision + timedelta(minutes=30),
                         equipment=second_device)
        self.reservation(active, Reservation.Status.PENDING, decision + timedelta(minutes=60))

        expected = tuple(sorted(member.user_id for member in (self.reporter, active, pending, approved)))
        self.assertEqual(self.recipients(fault, now=decision), expected)
        self.assertEqual(get_fault_dismissal_subject_ids(lab_id=self.lab.pk, fault_id=fault.pk),
                         tuple(sorted((self.reporter.user_id, active.user_id))))
        other_lab = Lab.objects.create(name="Outside", created_by=self.leader.user)
        with self.assertRaises(ResourceNotFound):
            get_fault_dismissal_recipient_ids(lab_id=other_lab.pk, fault_id=fault.pk, now=decision)

    def test_explicit_usage_link_remains_when_preexisting_anomaly_was_not_marked_by_report(self):
        owner = self.member("linked-occupation")
        usage = self.usage(owner)
        UsageAnomaly.objects.create(
            usage=usage, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
            detected_at=self.now, occurred_at=usage.started_at,
        )
        with lab_operation(
            request_ctx=self.session(self.leader, "linked-report"), lab_id=self.lab.pk,
            plan=lambda _: workflow.plan_fault_report(lab_id=self.lab.pk, equipment_id=self.equipment.pk),
        ) as ctx:
            fault = workflow.report_fault_in_transaction(
                equipment_id=self.equipment.pk, description="Detected during safe stop",
                occurrence_stage=FaultReport.OccurrenceStage.AFTER, ctx=ctx,
                usage_id=usage.pk, delegated_usage_id=usage.pk,
            ).report
        self.assertFalse(AuditLog.objects.filter(action=Action.USAGE_ANOMALY_MARKED, request_id="linked-report").exists())
        self.assertEqual(fault.usage_id, usage.pk)
        self.assertEqual(self.recipients(fault, now=timezone.now()),
                         tuple(sorted((self.leader.user_id, owner.user_id))))
