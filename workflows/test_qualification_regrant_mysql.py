from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.db.models import Q
from django.db.transaction import TransactionManagementError
from django.db.utils import OperationalError
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from common.context import RequestContext
from common.exceptions import AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError, StateConflict
from notice import services as notice_services
from notice.models import Notification
from notice.services import NotificationContractError
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows import qualification_regrant as workflow
from workflows.qualification_regrant import regrant_qualification as _regrant_qualification, revoke_qualification


def regrant_qualification(**kwargs):
    now = timezone.now()
    current = Qualification.objects.filter(
        membership_id=kwargs["beneficiary_membership_id"], category_id=kwargs["category_id"],
        status="ACTIVE", active_marker=1, valid_from__lte=now,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now)).values_list("pk", flat=True).first()
    version = EquipmentCategory.objects.filter(pk=kwargs["category_id"]).values_list("training_version", flat=True).first()
    return _regrant_qualification(expected_current_id=current, expected_training_version=version, **kwargs)


class QualificationRegrantWorkflowTests(BusinessMySQLTestCase):
    def test_regrant_inside_start_window_cancels_uncovered_booking(self):
        for expires in (None, self.now + timedelta(days=90)):
            with self.subTest(expires=expires):
                self.grant(expires_at=self.now + timedelta(days=30))
                start = self.now - timedelta(minutes=5)
                booking = Reservation.objects.create(
                    membership=self.member, equipment=self.equipment, start_at=start,
                    end_at=start + timedelta(hours=1), effective_end_at=start + timedelta(hours=1),
                    status="APPROVED", approval_method="AUTO", lab_name_snapshot=self.lab.name,
                    equipment_name_snapshot="E",
                )
                for offset in (0, 30):
                    ReservationSlot.objects.create(reservation=booking, equipment=self.equipment,
                                                   slot_start=start + timedelta(minutes=offset))
                regrant_qualification(request_ctx=self.request_ctx, lab_id=self.lab.pk,
                                      beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                                      expires_at=expires, **self.training)
                booking.refresh_from_db()
                self.assertEqual((booking.status, booking.cancel_reason), ("CANCELLED", "QUALIFICATION_LOST"))
                self.assertFalse(ReservationSlot.objects.filter(reservation=booking).exists())
                self.assertTrue(AuditLog.objects.filter(action="RESERVATION_CANCELLED", target_id=booking.pk,
                                                        reason_code="QUALIFICATION_LOST").exists())
                self.assertTrue(Notification.objects.filter(recipient=self.member_user,
                                                            event_key=f"reservation:{booking.pk}:1:cancelled").exists())
                Qualification.objects.filter(membership=self.member, category=self.category, status="ACTIVE").update(
                    status="SUPERSEDED", active_marker=None,
                )
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.password = uuid4().hex
        self.leader_user = User.objects.create_user(username="regrant-wf-leader", password=self.password)
        self.member_user = User.objects.create_user(username="regrant-wf-member")
        self.lab = Lab.objects.create(name="Regrant WF Lab", created_by=self.leader_user)
        self.member = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        self.leader = LabMembership.objects.create(
            user=self.leader_user, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Regrant WF category")
        self.equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="RG1")
        result = authenticate_login(
            username=self.leader_user.username, password=self.password,
            expected_type=User.AccountType.BUSINESS,
            request_ctx=LoginRequest(uuid4().hex, "192.0.2.60"),
        )
        self.session_key = result.session_key
        self.request_ctx = RequestContext(self.leader_user.pk, result.session_key, uuid4().hex, "192.0.2.60")
        self.training = {
            "trainer": "Trainer", "training_date": timezone.localdate(self.now),
            "training_evidence": "Offline training confirmed",
        }

    def grant(self, **changes):
        values = {
            "membership": self.member, "category": self.category,
            "valid_from": self.now - timedelta(days=1), "granted_by": self.leader_user,
            "granted_at": self.now - timedelta(days=1), "trainer": "Trainer",
            "training_date": timezone.localdate(self.now), "training_evidence": "evidence",
            "training_version": self.category.training_version,
            "lab_name_snapshot": self.lab.name, "category_name_snapshot": self.category.name,
            **changes,
        }
        return Qualification.objects.create(**values)

    def test_revoke_workflow_cancels_unstarted_reservations_and_writes_audit(self):
        row = self.grant()
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(hours=1), end_at=self.now + timedelta(hours=2),
            effective_end_at=self.now + timedelta(hours=2), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        result = revoke_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
        )
        self.assertTrue(result.changed)
        row.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual((row.status, row.invalidated_reason), ("REVOKED", "REVOKED"))
        self.assertEqual((booking.status, booking.cancel_reason), ("CANCELLED", "QUALIFICATION_REVOKED"))
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", target_id=row.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_CANCELLED", target_id=booking.pk).exists())
        self.assertEqual(
            set(Notification.objects.filter(recipient=self.member_user).values_list("event_key", flat=True)),
            {f"qualification:{row.pk}:2:revoked", f"reservation:{booking.pk}:1:cancelled"},
        )

    def test_revoke_formal_notice_contract_failure_rolls_back_business_change(self):
        row = self.grant()
        with patch("workflows.qualification_regrant.notice.create_notification",
                   side_effect=NotificationContractError("injected failure")):
            with self.assertRaises(NotificationContractError):
                revoke_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
                )
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker), ("ACTIVE", 1))
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", result="SUCCESS").exists())
        failure = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("SERVICE_UNAVAILABLE", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_revoke_expires_due_pending_reservation_before_qualification_cancellation(self):
        row = self.grant()
        due = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now - timedelta(minutes=1), end_at=self.now + timedelta(hours=1),
            effective_end_at=self.now + timedelta(hours=1), status="PENDING", approval_method="MANUAL",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        future = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(hours=2), end_at=self.now + timedelta(hours=3),
            effective_end_at=self.now + timedelta(hours=3), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        result = revoke_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
        )
        row.refresh_from_db()
        due.refresh_from_db()
        future.refresh_from_db()
        self.assertTrue(result.changed)
        self.assertEqual((row.status, row.invalidated_reason), ("REVOKED", "REVOKED"))
        self.assertEqual((due.status, due.cancel_reason), ("EXPIRED", ""))
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=due.pk).exists())
        self.assertFalse(AuditLog.objects.filter(
            action="RESERVATION_CANCELLED", target_id=due.pk,
        ).exists())
        self.assertEqual((future.status, future.cancel_reason), ("CANCELLED", "QUALIFICATION_REVOKED"))
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{row.pk}:2:revoked",
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"reservation:{due.pk}:1:expired",
        ).exists())
        self.assertFalse(Notification.objects.filter(
            recipient=self.member_user, event_key=f"reservation:{due.pk}:1:cancelled",
        ).exists())

    def test_regrant_expires_due_pending_reservation_without_marking_qualification_lost(self):
        old = self.grant()
        due = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now - timedelta(minutes=1), end_at=self.now + timedelta(hours=1),
            effective_end_at=self.now + timedelta(hours=1), status="PENDING", approval_method="MANUAL",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        result = regrant_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk,
            beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
            expires_at=self.now + timedelta(days=30), **self.training,
        )
        old.refresh_from_db()
        due.refresh_from_db()
        self.assertEqual((old.status, old.active_marker), ("SUPERSEDED", None))
        self.assertEqual(result.qualification.status, "ACTIVE")
        self.assertEqual((due.status, due.cancel_reason), ("EXPIRED", ""))
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=due.pk).exists())
        self.assertFalse(AuditLog.objects.filter(
            action="RESERVATION_CANCELLED", target_id=due.pk,
        ).exists())

    def test_natural_reservation_expiry_survives_rejected_qualification_revoke(self):
        expires = self.now - timedelta(minutes=1)
        row = self.grant(expires_at=expires)
        due = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now - timedelta(minutes=1), end_at=self.now + timedelta(hours=1),
            effective_end_at=self.now + timedelta(hours=1), status="PENDING", approval_method="MANUAL",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        with self.assertRaises(StateConflict):
            revoke_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
            )
        row.refresh_from_db()
        due.refresh_from_db()
        self.assertEqual((row.status, row.invalidated_reason), ("EXPIRED", "EXPIRED"))
        self.assertEqual((due.status, due.cancel_reason), ("EXPIRED", ""))
        self.assertTrue(AuditLog.objects.filter(
            action="QUALIFICATION_EXPIRED", target_id=row.pk, result="SUCCESS",
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action="RESERVATION_EXPIRED", target_id=due.pk, result="SUCCESS",
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{row.pk}:2:expired",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", result="SUCCESS").exists())
        denial = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role,
                          denial.scope, denial.lab_id, denial.target_id),
                         ("STATE_CONFLICT", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))
        self.assertFalse(AuditLog.objects.filter(action="RESERVATION_CANCELLED").exists())

    def test_independent_natural_expiry_survives_rejected_revoke(self):
        expires = self.now - timedelta(minutes=1)
        row = self.grant(expires_at=expires)
        with self.assertRaises(StateConflict):
            revoke_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
            )
        row.refresh_from_db()
        self.assertEqual((row.status, row.invalidated_at, row.invalidated_reason),
                         ("EXPIRED", expires, "EXPIRED"))
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", result="SUCCESS").exists())
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=row.pk).exists())
        self.assertTrue(AuditLog.objects.filter(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="DENIED",
            reason_code="STATE_CONFLICT",
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{row.pk}:2:expired",
        ).exists())

    def test_invalid_session_does_not_trigger_natural_expiry(self):
        expires = self.now - timedelta(minutes=1)
        row = self.grant(expires_at=expires)
        Session.objects.filter(pk=self.session_key).update(expire_date=self.now - timedelta(days=1))
        with self.assertRaises(AuthRequired):
            revoke_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
            )
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker), ("ACTIVE", 1))
        denial = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role,
                          denial.scope, denial.lab_id, denial.target_id),
                         ("AUTH_REQUIRED", None, "ANONYMOUS", "PLATFORM", None, None))

    def test_extension_preserves_legal_booking_and_temporary_permanent_conversion(self):
        old = self.grant(expires_at=self.now + timedelta(days=30))
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=20),
            effective_end_at=self.now + timedelta(days=20), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        extended = regrant_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk,
            beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
            expires_at=self.now + timedelta(days=90), **self.training,
        )
        booking.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(booking.status, "APPROVED")
        self.assertEqual((old.status, old.active_marker), ("SUPERSEDED", None))
        self.assertEqual(extended.qualification.status, "ACTIVE")
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{extended.qualification.pk}:1:granted",
        ).exists())
        permanent = regrant_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk,
            beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
            expires_at=None, **self.training,
        )
        extended.qualification.refresh_from_db()
        self.assertEqual(extended.qualification.status, "SUPERSEDED")
        self.assertIsNone(permanent.qualification.expires_at)
        self.assertEqual(permanent.qualification.status, "ACTIVE")

    def test_shortening_cancels_only_bookings_without_full_coverage(self):
        old = self.grant()
        kept = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=20),
            effective_end_at=self.now + timedelta(days=20), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        lost = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=40),
            effective_end_at=self.now + timedelta(days=40), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        result = regrant_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk,
            beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
            expires_at=self.now + timedelta(days=30), **self.training,
        )
        old.refresh_from_db()
        kept.refresh_from_db()
        lost.refresh_from_db()
        self.assertEqual((old.status, old.active_marker, old.invalidated_reason), ("SUPERSEDED", None, "SUPERSEDED"))
        self.assertEqual(result.qualification.status, "ACTIVE")
        self.assertEqual(kept.status, "APPROVED")
        self.assertEqual((lost.status, lost.cancel_reason), ("CANCELLED", "QUALIFICATION_LOST"))
        self.assertTrue(AuditLog.objects.filter(
            action="RESERVATION_CANCELLED", target_id=lost.pk, reason_code="QUALIFICATION_LOST",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(action="RESERVATION_CANCELLED", target_id=kept.pk).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{result.qualification.pk}:1:granted",
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"reservation:{lost.pk}:1:cancelled",
        ).exists())
        self.assertFalse(Notification.objects.filter(
            recipient=self.member_user, event_key=f"reservation:{kept.pk}:1:cancelled",
        ).exists())

    def test_shortening_notice_failure_rolls_back_grant_qualification_lost_and_cancellation(self):
        old = self.grant()
        lost = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=40),
            effective_end_at=self.now + timedelta(days=40), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        real_create_notification = notice_services.create_notification
        def fail_on_reservation_cancelled(**kwargs):
            if kwargs["event_type"] == "RESERVATION_CANCELLED":
                raise NotificationContractError("injected reservation notice failure")
            return real_create_notification(**kwargs)
        with patch("workflows.qualification_regrant.notice.create_notification",
                   side_effect=fail_on_reservation_cancelled):
            with self.assertRaises(NotificationContractError):
                regrant_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk,
                    beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                    expires_at=self.now + timedelta(days=30), **self.training,
                )
        old.refresh_from_db()
        lost.refresh_from_db()
        self.assertEqual((old.status, old.active_marker), ("ACTIVE", 1))
        self.assertEqual(Qualification.objects.count(), 1)
        self.assertEqual(lost.status, "APPROVED")
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_GRANTED", result="SUCCESS").exists())
        failure = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_GRANTED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("SERVICE_UNAVAILABLE", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))
        self.assertFalse(AuditLog.objects.filter(action="RESERVATION_CANCELLED", target_id=lost.pk).exists())
        self.assertFalse(Notification.objects.filter(event_type="QUALIFICATION_GRANTED").exists())

    def test_revoke_marks_actual_usage_anomaly_and_preserves_occupation(self):
        row = self.grant()
        start = self.now - timedelta(minutes=10)
        end = self.now + timedelta(hours=1)
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=start, end_at=end, effective_end_at=end, status="IN_USE", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        ReservationSlot.objects.create(reservation=booking, equipment=self.equipment, slot_start=start)
        usage = UsageRecord.objects.create(reservation=booking, started_at=start, start_condition="NORMAL")
        active = ActiveUsage.objects.create(usage=usage, equipment=self.equipment)
        result = revoke_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
        )
        booking.refresh_from_db()
        usage.refresh_from_db()
        self.assertTrue(result.changed)
        self.assertEqual(booking.status, "IN_USE")
        self.assertIsNone(usage.ended_at)
        self.assertEqual(usage.authorization_end_reason, "QUALIFICATION_LOST")
        self.assertTrue(ActiveUsage.objects.filter(pk=active.pk).exists())
        self.assertTrue(UsageAnomaly.objects.filter(
            usage=usage, anomaly_type="QUALIFICATION_LOST",
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action="USAGE_ANOMALY_MARKED", target_type="USAGE_RECORD", target_id=usage.pk,
        ).exists())
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_type="USAGE_ANOMALY_USER",
        ).exists())

    def test_regrant_workflow_supersedes_history_and_writes_grant_audit(self):
        old = self.grant()
        result = regrant_qualification(
            request_ctx=self.request_ctx, lab_id=self.lab.pk,
            beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
            expires_at=self.now + timedelta(days=30), **self.training,
        )
        old.refresh_from_db()
        new = result.qualification
        self.assertEqual(result.superseded_id, old.pk)
        self.assertEqual((old.status, old.active_marker, old.invalidated_reason), ("SUPERSEDED", None, "SUPERSEDED"))
        self.assertEqual((new.status, new.active_marker), ("ACTIVE", 1))
        self.assertEqual(new.training_version, self.category.training_version)
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_GRANTED", target_id=new.pk).exists())
        notifications = Notification.objects.filter(recipient=self.member_user)
        self.assertEqual(
            set(notifications.values_list("event_key", flat=True)),
            {f"qualification:{new.pk}:1:granted"},
        )
        self.assertFalse(notifications.filter(event_type="QUALIFICATION_REVOKED").exists())

    def test_final_lock_time_expires_qualification_before_revoke_and_records_denial(self):
        base = timezone.now()
        decision = base + timedelta(seconds=30)
        expires = base + timedelta(seconds=10)
        row = self.grant(expires_at=expires)
        with patch.object(workflow.timezone, "now", return_value=decision):
            with self.assertRaises(StateConflict):
                revoke_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
                )
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
                         ("EXPIRED", None, expires, "EXPIRED"))
        expired = AuditLog.objects.get(action="QUALIFICATION_EXPIRED", target_id=row.pk)
        self.assertEqual((expired.result, expired.actor_role, expired.actor_id,
                          expired.scope, expired.lab_id),
                         ("SUCCESS", "SYSTEM", None, "LAB", self.lab.pk))
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{row.pk}:2:expired",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", result="SUCCESS").exists())
        denial = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role,
                          denial.scope, denial.lab_id, denial.target_id),
                         ("STATE_CONFLICT", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_final_lock_time_expires_qualification_before_regrant_preserves_history(self):
        base = timezone.now()
        decision = base + timedelta(seconds=30)
        expires = base + timedelta(seconds=10)
        old = self.grant(expires_at=expires)
        with patch.object(workflow.timezone, "now", return_value=decision):
            result = regrant_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk,
                beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                expires_at=decision + timedelta(days=30), **self.training,
            )
        old.refresh_from_db()
        self.assertEqual((old.status, old.active_marker, old.invalidated_at, old.invalidated_reason),
                         ("EXPIRED", None, expires, "EXPIRED"))
        self.assertIsNone(result.superseded_id)
        self.assertEqual((result.qualification.status, result.qualification.active_marker), ("ACTIVE", 1))
        expiry_audit = AuditLog.objects.get(
            action="QUALIFICATION_EXPIRED", target_id=old.pk, result="SUCCESS",
        )
        self.assertEqual((expiry_audit.actor_role, expiry_audit.scope, expiry_audit.lab_id),
                         ("SYSTEM", "LAB", self.lab.pk))
        self.assertTrue(Notification.objects.filter(
            recipient=self.member_user, event_key=f"qualification:{old.pk}:2:expired",
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            request_id=self.request_ctx.request_id,
            action="QUALIFICATION_GRANTED", target_id=result.qualification.pk, result="SUCCESS",
        ).exists())

    def test_regrant_important_denial_records_independent_audit(self):
        with self.assertRaises(InvalidInput):
            regrant_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk,
                beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                expires_at=self.now - timedelta(seconds=1), **self.training,
            )
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_GRANTED", result="SUCCESS").exists())
        denial = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_GRANTED", result="DENIED",
        )
        self.assertEqual((denial.reason_code, denial.actor_id, denial.actor_role,
                          denial.scope, denial.lab_id, denial.target_id),
                         ("INVALID_INPUT", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_confirmed_rollback_classifies_transaction_management_error(self):
        row = self.grant()
        with patch.object(workflow.audit, "record_event",
                          side_effect=TransactionManagementError("injected")):
            with self.assertRaises(TransactionManagementError):
                revoke_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
                )
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker), ("ACTIVE", 1))
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED", result="SUCCESS").exists())
        failure = AuditLog.objects.get(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="FAILED",
        )
        self.assertEqual((failure.reason_code, failure.actor_id, failure.actor_role,
                          failure.scope, failure.lab_id, failure.target_id),
                         ("TRANSACTION_MANAGEMENT_ERROR", self.leader_user.pk, "BUSINESS_USER",
                          "PLATFORM", None, None))

    def test_regrant_ambiguous_commit_keeps_only_success_audit(self):
        commit = connection.commit

        def lose_ack():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with patch.object(connection, "commit", side_effect=lose_ack), \
             self.assertLogs("common.transactions", "ERROR"), \
             self.assertRaises(CommitOutcomeUnknown):
            regrant_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk,
                beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                expires_at=self.now + timedelta(days=30), **self.training,
            )
        self.assertEqual(Qualification.objects.get().status, "ACTIVE")
        logs = list(AuditLog.objects.filter(request_id=self.request_ctx.request_id))
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0].action, logs[0].result), ("QUALIFICATION_GRANTED", "SUCCESS"))

    def test_revoke_post_commit_error_does_not_record_failure(self):
        row = self.grant()
        write = workflow.audit.record_event

        def callback():
            raise RuntimeError("injected post-commit failure")

        def record(**kwargs):
            transaction.on_commit(callback)
            return write(**kwargs)

        with patch.object(workflow.audit, "record_event", side_effect=record), \
             self.assertRaises(PostCommitError):
            revoke_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
            )
        row.refresh_from_db()
        self.assertEqual(row.status, "REVOKED")
        self.assertTrue(AuditLog.objects.filter(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="SUCCESS",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            request_id=self.request_ctx.request_id, action="QUALIFICATION_REVOKED", result="FAILED",
        ).exists())

    def test_independent_denial_audit_failure_keeps_original_refusal(self):
        expires = self.now - timedelta(minutes=1)
        row = self.grant(expires_at=expires)
        with patch.object(workflow.audit, "record_denial", side_effect=RuntimeError("denial audit down")):
            with self.assertRaises(StateConflict):
                revoke_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk, qualification_id=row.pk,
                )
        row.refresh_from_db()
        self.assertEqual((row.status, row.invalidated_reason), ("EXPIRED", "EXPIRED"))
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=row.pk).exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())
