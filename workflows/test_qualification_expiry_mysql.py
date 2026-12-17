from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from accounts.models import User
from audit.models import AuditLog
from common.exceptions import ServiceUnavailable
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord

from . import qualification_expiry


class _ExpiryFixtures(BusinessMySQLTestCase):
    cutoff = datetime(2027, 1, 4, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Qualification, Reservation, ReservationSlot, UsageAnomaly, AuditLog, Notification)
        self.owner = User.objects.create_user(username="qual-due-owner")
        leader = User.objects.create_user(username="qual-due-leader")
        self.lab = Lab.objects.create(name="Main lab", created_by=leader)
        self.member = LabMembership.objects.create(user=self.owner, lab=self.lab)
        self.leader = LabMembership.objects.create(user=leader, lab=self.lab, role=LabMembership.Role.LEADER)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Optics")

    def grant(self, *, member=None, category=None, end=None, training_version=1):
        member = self.member if member is None else member
        category = self.category if category is None else category
        start = self.cutoff - timedelta(days=3)
        return Qualification.objects.create(
            membership=member, category=category, valid_from=start, expires_at=end,
            granted_by=self.leader.user, training_version=training_version, trainer="Trainer",
            training_date=start.date(), training_evidence="Record", category_name_snapshot=category.name,
            lab_name_snapshot=member.lab.name,
        )

    def equipment(self, code, category=None):
        category = self.category if category is None else category
        return Equipment.objects.create(lab=category.lab, category=category, name=code, asset_code=code)

    def booking(self, device, status, start, end, *, member=None, slot=False):
        member = self.member if member is None else member
        row = Reservation.objects.create(
            membership=member, equipment=device, status=status, approval_method="MANUAL",
            start_at=start, end_at=end, effective_end_at=end, lab_name_snapshot=member.lab.name,
            equipment_name_snapshot=device.name,
        )
        if slot:
            ReservationSlot.objects.create(reservation=row, equipment=device, slot_start=start)
        return row

    def run_expiry(self, now, *ids):
        with patch.object(qualification_expiry.timezone, "now", return_value=now):
            return qualification_expiry.process_due_qualifications(lab_id=self.lab.pk, qualification_ids=ids)


class QualificationExpiryMySQLTests(_ExpiryFixtures):
    def test_only_exact_requested_scope_and_historical_membership(self):
        old = self.grant(end=self.cutoff)
        self.member.status, self.member.active_marker = LabMembership.Status.ENDED, None
        self.member.ended_at = self.cutoff - timedelta(days=1)
        self.member.save(update_fields=["status", "active_marker", "ended_at"])
        rejoined = LabMembership.objects.create(user=self.owner, lab=self.lab)
        permanent = self.grant(member=rejoined)
        booking = self.booking(self.equipment("present"), "APPROVED", self.cutoff + timedelta(hours=1),
                               self.cutoff + timedelta(hours=2), member=rejoined, slot=True)
        other_lab = Lab.objects.create(name="Different lab", created_by=self.leader.user)
        other_member = LabMembership.objects.create(user=self.owner, lab=other_lab)
        other_category = EquipmentCategory.objects.create(lab=other_lab, name="Other")
        foreign = self.grant(member=other_member, category=other_category, end=self.cutoff)
        malformed = self.grant(member=self.member, category=other_category, end=self.cutoff)

        self.assertEqual(self.run_expiry(self.cutoff - timedelta(microseconds=1), old.pk), [])
        self.assertEqual(self.run_expiry(self.cutoff, foreign.pk, old.pk, permanent.pk, malformed.pk, old.pk), [old.pk])
        self.assertEqual(self.run_expiry(self.cutoff, old.pk), [])
        for row in (old, foreign, permanent, malformed, booking):
            row.refresh_from_db()
        self.assertEqual((old.status, old.invalidated_at, old.active_marker), ("EXPIRED", self.cutoff, None))
        self.assertEqual((foreign.status, permanent.status, malformed.status, booking.status),
                         ("ACTIVE", "ACTIVE", "ACTIVE", "APPROVED"))
        self.assertTrue(booking.slots.exists())
        self.assertEqual(AuditLog.objects.get().action, "QUALIFICATION_EXPIRED")
        receipt = Notification.objects.get()
        self.assertEqual((receipt.recipient_id, receipt.event_key),
                         (self.owner.pk, f"qualification:{old.pk}:2:expired"))

    def test_cancellation_event_error_reverts_expiry_and_prior_reservation_expiry(self):
        grant = self.grant(end=self.cutoff)
        device = self.equipment("future")
        due_booking = self.booking(device, "APPROVED", self.cutoff - timedelta(minutes=15),
                                   self.cutoff + timedelta(minutes=15), slot=True)
        future_booking = self.booking(device, "APPROVED", self.cutoff + timedelta(minutes=45),
                                      self.cutoff + timedelta(minutes=75), slot=True)
        record_event = qualification_expiry.audit.record_event

        def fail_cancel(**fields):
            if fields["action"] == "RESERVATION_CANCELLED":
                self.assertTrue(AuditLog.objects.filter(action="QUALIFICATION_EXPIRED", target_id=grant.pk).exists())
                self.assertTrue(Notification.objects.filter(event_type="RESERVATION_EXPIRED", target_id=due_booking.pk).exists())
                current = Reservation.objects.get(pk=future_booking.pk)
                self.assertEqual((current.status, current.cancelled_by_id, current.cancel_reason),
                                 ("CANCELLED", None, "QUALIFICATION_EXPIRED"))
                self.assertFalse(current.slots.exists())
                raise ValueError("Injected cancellation audit error")
            return record_event(**fields)

        with (patch.object(qualification_expiry.audit, "record_event", side_effect=fail_cancel),
              self.assertRaisesRegex(ValueError, "Injected cancellation audit error")):
            self.run_expiry(self.cutoff, grant.pk)
        grant.refresh_from_db()
        due_booking.refresh_from_db()
        future_booking.refresh_from_db()
        self.assertEqual((grant.status, due_booking.status, future_booking.status), ("ACTIVE", "APPROVED", "APPROVED"))
        self.assertTrue(due_booking.slots.exists())
        self.assertTrue(future_booking.slots.exists())
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_usage_event_error_reverts_qualification_and_preserves_actual_usage(self):
        grant = self.grant(end=self.cutoff)
        device = self.equipment("running")
        booking = self.booking(device, "IN_USE", self.cutoff - timedelta(hours=1),
                               self.cutoff + timedelta(hours=1), slot=True)
        usage = UsageRecord.objects.create(reservation=booking, started_at=booking.start_at, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=device, usage=usage)
        record_event = qualification_expiry.audit.record_event

        def fail_usage(**fields):
            if fields["action"] == "USAGE_ANOMALY_MARKED":
                self.assertTrue(Notification.objects.filter(event_type="QUALIFICATION_EXPIRED", target_id=grant.pk).exists())
                self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="QUALIFICATION_LOST").exists())
                raise ValueError("Injected loss audit error")
            return record_event(**fields)

        with (patch.object(qualification_expiry.audit, "record_event", side_effect=fail_usage),
              self.assertRaisesRegex(ValueError, "Injected loss audit error")):
            self.run_expiry(self.cutoff, grant.pk)
        usage.refresh_from_db()
        grant.refresh_from_db()
        self.assertEqual(grant.status, "ACTIVE")
        self.assertIsNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertTrue(booking.slots.exists())
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_unexplained_usage_start_at_or_after_cutoff_rolls_back_expiry(self):
        grant = self.grant(end=self.cutoff)
        device = self.equipment("legacy-start")
        booking = self.booking(device, "IN_USE", self.cutoff, self.cutoff + timedelta(hours=1), slot=True)
        usage = UsageRecord.objects.create(reservation=booking, started_at=self.cutoff, start_condition="NORMAL")
        marker = ActiveUsage.objects.create(equipment=device, usage=usage)
        now = self.cutoff + timedelta(minutes=5)

        for started_at in (self.cutoff, self.cutoff + timedelta(microseconds=1)):
            with self.subTest(started_at=started_at):
                UsageRecord.objects.filter(pk=usage.pk).update(started_at=started_at)
                with self.assertRaises(ServiceUnavailable):
                    self.run_expiry(now, grant.pk)

                grant.refresh_from_db()
                usage.refresh_from_db()
                booking.refresh_from_db()
                self.assertEqual((grant.status, grant.active_marker, grant.invalidated_at), ("ACTIVE", 1, None))
                self.assertEqual((usage.started_at, usage.ended_at, usage.authorization_ended_at), (started_at, None, None))
                self.assertEqual(booking.status, "IN_USE")
                self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
                self.assertTrue(booking.slots.exists())
                self.assertFalse(UsageAnomaly.objects.exists())
                self.assertFalse(AuditLog.objects.exists())
                self.assertFalse(Notification.objects.exists())
