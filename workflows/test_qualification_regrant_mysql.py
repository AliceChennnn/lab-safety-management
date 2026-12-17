from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from common.context import RequestContext
from common.exceptions import AuthRequired, InvalidInput, StateConflict
from notice import services as notice_services
from notice.services import NotificationContractError
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from workflows.qualification_regrant import regrant_qualification, revoke_qualification


class QualificationRegrantWorkflowTests(BusinessMySQLTestCase):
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
        with patch("workflows.qualification_regrant.notice.create_notification") as sent:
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
        self.assertEqual(sent.call_count, 2)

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
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())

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
        real_create_notification = notice_services.create_notification
        def create_notification(**kwargs):
            if kwargs["event_type"] == "QUALIFICATION_REVOKED":
                return SimpleNamespace(recipient_id=kwargs["recipient_id"])
            return real_create_notification(**kwargs)
        with patch("workflows.qualification_regrant.notice.create_notification",
                   side_effect=create_notification):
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
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=row.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=due.pk).exists())
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())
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
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())
        self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=row.pk).exists())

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

    def test_extension_preserves_legal_booking_and_temporary_permanent_conversion(self):
        old = self.grant(expires_at=self.now + timedelta(days=30))
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=20),
            effective_end_at=self.now + timedelta(days=20), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        with patch("workflows.qualification_regrant.notice.create_notification"):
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
        with patch("workflows.qualification_regrant.notice.create_notification"):
            permanent = regrant_qualification(
                request_ctx=self.request_ctx, lab_id=self.lab.pk,
                beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                expires_at=None, **self.training,
            )
        extended.qualification.refresh_from_db()
        self.assertEqual(extended.qualification.status, "SUPERSEDED")
        self.assertIsNone(permanent.qualification.expires_at)
        self.assertEqual(permanent.qualification.status, "ACTIVE")

    def test_shortening_rolls_back_until_qualification_lost_contract_ready(self):
        old = self.grant()
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment,
            start_at=self.now + timedelta(days=1), end_at=self.now + timedelta(days=20),
            effective_end_at=self.now + timedelta(days=20), status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot="E",
        )
        with patch("workflows.qualification_regrant.notice.create_notification"):
            with self.assertRaises(InvalidInput):
                regrant_qualification(
                    request_ctx=self.request_ctx, lab_id=self.lab.pk,
                    beneficiary_membership_id=self.member.pk, category_id=self.category.pk,
                    expires_at=self.now + timedelta(days=10), **self.training,
                )
        old.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual((old.status, old.active_marker), ("ACTIVE", 1))
        self.assertEqual(booking.status, "APPROVED")
        self.assertEqual(Qualification.objects.count(), 1)

    def test_regrant_workflow_supersedes_history_and_writes_grant_audit(self):
        old = self.grant()
        with patch("workflows.qualification_regrant.notice.create_notification") as sent:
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
        self.assertEqual(sent.call_count, 1)