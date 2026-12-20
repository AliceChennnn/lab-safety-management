from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from accounts.models import User
from common.exceptions import InvalidInput, ResourceNotFound
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from leave.models import LeaveRequest
from org.models import Lab, LabMembership
from qualification.models import Qualification
from tests.mysql import MySQLTransactionTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .recommendations import recommend_for_blocked_start, recommend_for_reservation_conflict
from .selectors import has_reservation_conflict
from .validation import SLOT_DURATION, START_GRACE_PERIOD


class RecommendationMySQLTests(MySQLTransactionTestCase):
    start = datetime(2027, 1, 12, 10, tzinfo=UTC)
    end = start + 2 * SLOT_DURATION

    def setUp(self):
        self.user = User.objects.create_user(username="booking-owner")
        self.operator = User.objects.create_user(username="previous-operator")
        self.lab = Lab.objects.create(name="Optics", created_by=self.user)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        self.other = LabMembership.objects.create(user=self.operator, lab=self.lab)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Scopes", requires_qualification=False)
        self.source = self.device("source")
        self.spare = self.device("spare", location="West bench")
        self.booking = self.book(self.source)
        self.slot = ReservationSlot.objects.create(reservation=self.booking, equipment=self.source, slot_start=self.start)
        self.scope = {"user_id": self.user.pk, "lab_id": self.lab.pk}

    def device(self, name, **overrides):
        return Equipment.objects.create(**{
            "name": name, "asset_code": name, "lab": self.lab, "category": self.category, **overrides,
        })

    def book(self, device, **overrides):
        return Reservation.objects.create(**{
            "membership": self.member, "equipment": device, "start_at": self.start, "end_at": self.end,
            "effective_end_at": self.end, "status": Reservation.Status.APPROVED,
            "approval_method": Reservation.ApprovalMethod.AUTO, "lab_name_snapshot": self.lab.name,
            "equipment_name_snapshot": device.name, **overrides,
        })

    def occupy(self, device):
        booking = self.book(device, membership=self.other, start_at=self.start - SLOT_DURATION,
                            end_at=self.start, effective_end_at=self.start, status=Reservation.Status.IN_USE)
        usage = UsageRecord.objects.create(reservation=booking, started_at=booking.start_at, start_condition="NORMAL")
        return ActiveUsage.objects.create(equipment=device, usage=usage)

    def for_booking(self, **overrides):
        return recommend_for_reservation_conflict(**{
            **self.scope, "equipment_id": self.source.pk, "start_at": self.start, "end_at": self.end,
            "now": self.start - SLOT_DURATION, **overrides,
        })

    def for_start(self, **overrides):
        return recommend_for_blocked_start(**{
            **self.scope, "reservation_id": self.booking.pk, "now": self.start + timedelta(minutes=1), **overrides,
        })

    def test_only_same_lab_category_open_without_fault_or_slot_conflict(self):
        other_lab = Lab.objects.create(name="Different lab", created_by=self.user)
        foreign_category = EquipmentCategory.objects.create(lab=other_lab, name="Scopes")
        self.device("foreign", lab=other_lab, category=foreign_category)
        self.device("bad binding", lab=other_lab)
        different = EquipmentCategory.objects.create(lab=self.lab, name="Meters")
        self.device("other category", category=different)
        self.device("closed", booking_open=False)
        self.device("archived", booking_open=False, status=Equipment.Status.ARCHIVED)
        faulty = self.device("open fault")
        report = FaultReport.objects.create(equipment=faulty, reporter=self.other, description="private",
                                            occurrence_stage=FaultReport.OccurrenceStage.OTHER)
        ActiveFault.objects.create(fault=report, equipment=faulty)
        taken = self.device("taken")
        ReservationSlot.objects.create(reservation=self.book(taken), equipment=taken, slot_start=self.start)
        self.book(self.spare, membership=self.other, approval_method=Reservation.ApprovalMethod.MANUAL,
                  status=Reservation.Status.PENDING)
        rows = self.for_booking()
        self.assertEqual([(item.equipment_id, item.name, item.location, item.approval_mode,
                           item.start_at, item.end_at) for item in rows],
                         [(self.spare.pk, "spare", "West bench", "AUTO", self.start, self.end)])
        self.slot.delete()
        self.assertEqual(self.for_booking(), [])

    def test_requires_current_membership_and_bound_equipment_or_owned_reservation(self):
        foreign = Lab.objects.create(name="Another", created_by=self.user)
        LabMembership.objects.create(lab=foreign, user=self.user)
        with self.assertRaises(ResourceNotFound):
            self.for_booking(lab_id=foreign.pk)
        with self.assertRaises(ResourceNotFound):
            self.for_start(user_id=self.operator.pk)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        for lookup in (self.for_booking, self.for_start):
            with self.subTest(lookup=lookup.__name__), self.assertRaises(ResourceNotFound):
                lookup()

    def test_original_interval_qualification_and_approved_leave_apply_to_all_candidates(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
        self.assertEqual(self.for_booking(), [])
        grant = Qualification.objects.create(
            membership=self.member, category=self.category, granted_by=self.operator,
            trainer="Trainer", training_date=self.start.date(), training_evidence="private",
            training_version=1, valid_from=self.start - timedelta(days=1), expires_at=self.end - SLOT_DURATION,
            lab_name_snapshot=self.lab.name, category_name_snapshot=self.category.name,
        )
        self.assertEqual(self.for_booking(), [])
        Qualification.objects.filter(pk=grant.pk).update(expires_at=self.end)
        self.assertEqual([item.equipment_id for item in self.for_booking()], [self.spare.pk])
        LeaveRequest.objects.create(membership=self.member, start_at=self.start, end_at=self.end,
                                   effective_end_at=self.end, status=LeaveRequest.Status.APPROVED,
                                   approval_method="MANUAL", lab_name_snapshot=self.lab.name)
        self.assertEqual(self.for_booking(), [])

    def test_manual_mode_requires_other_effective_reviewer_or_real_sole_leader_exception(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode="MANUAL")
        self.assertEqual(self.for_booking(), [])
        LabMembership.objects.filter(pk=self.other.pk).update(role="LEADER")
        self.assertEqual([item.approval_mode for item in self.for_booking()], ["MANUAL"])
        LabMembership.objects.filter(pk=self.other.pk).update(role="MEMBER")
        LabMembership.objects.filter(pk=self.member.pk).update(role="LEADER")
        self.assertEqual([item.approval_mode for item in self.for_booking()], ["MANUAL"])

    def test_category_reassignment_during_lookup_cannot_recommend_under_another_policy(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
        exempt = EquipmentCategory.objects.create(lab=self.lab, name="Exempt", requires_qualification=False)

        def reassign_after_conflict_check(**kwargs):
            occupied = has_reservation_conflict(**kwargs)
            Equipment.objects.filter(pk=self.source.pk).update(category=exempt, policy_version=2)
            return occupied

        with patch("reservation.recommendations.has_reservation_conflict", side_effect=reassign_after_conflict_check):
            self.assertEqual(self.for_booking(), [])

    def test_blocked_start_requires_real_occupation_and_an_explicit_legal_remaining_interval(self):
        chosen = {"start_at": self.start + SLOT_DURATION, "end_at": self.end}
        self.assertEqual(self.for_start(**chosen), [])
        marker = self.occupy(self.source)
        self.assertEqual(self.for_start(), [])
        rows = self.for_start(**chosen)
        self.assertEqual([(item.equipment_id, item.start_at, item.end_at) for item in rows],
                         [(self.spare.pk, chosen["start_at"], self.end)])
        self.assertEqual(self.for_start(start_at=self.start, end_at=self.end), [])
        self.assertEqual(self.for_start(start_at=chosen["start_at"], end_at=self.end + SLOT_DURATION), [])
        self.assertEqual(self.for_start(now=self.start + START_GRACE_PERIOD, **chosen), [])
        Reservation.objects.filter(pk=self.booking.pk).update(status=Reservation.Status.CANCELLED)
        self.assertEqual(self.for_start(**chosen), [])
        self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
        self.assertTrue(ReservationSlot.objects.filter(pk=self.slot.pk).exists())
        self.assertEqual(Reservation.objects.count(), 2)

    def test_current_occupation_allows_future_booking_but_does_not_offer_another_occupied_device_to_start(self):
        held = self.occupy(self.spare)
        User.objects.filter(pk=self.operator.pk).update(is_active=False)
        UsageRecord.objects.filter(pk=held.usage_id).update(
            authorization_ended_at=self.start - timedelta(minutes=5), authorization_end_reason="ACCOUNT_DISABLED",
        )
        future = self.for_booking(now=self.start - timedelta(minutes=1))
        self.assertEqual([item.equipment_id for item in future], [self.spare.pk])
        self.occupy(self.source)
        self.assertEqual(self.for_start(now=self.start), [])
        self.assertTrue(ActiveUsage.objects.filter(pk=held.pk).exists())

    def test_fault_without_marker_and_both_sides_of_mismatched_marker_are_not_recommended(self):
        FaultReport.objects.create(
            equipment=self.device("unmarked report"), reporter=self.other, description="pending check",
            occurrence_stage=FaultReport.OccurrenceStage.OTHER,
        )
        # A stale marker on the wrong device must also exclude its report's device,
        # even though the report is closed and both devices otherwise look bookable.
        closed = FaultReport.objects.create(
            equipment=self.device("resolved report"), reporter=self.other, description="repaired",
            occurrence_stage=FaultReport.OccurrenceStage.OTHER, status=FaultReport.Status.RESOLVED,
            closed_by=self.operator, closed_at=self.start - SLOT_DURATION,
        )
        ActiveFault.objects.create(equipment=self.device("wrong marker device"), fault=closed)
        self.occupy(self.source)
        for rows in (self.for_booking(), self.for_start(now=self.start)):
            self.assertEqual([r.equipment_id for r in rows], [self.spare.pk])

    def test_missing_marker_does_not_make_an_unfinished_device_a_start_alternative(self):
        self.occupy(self.source)
        marker = self.occupy(self.spare)
        unfinished_booking = marker.usage.reservation
        marker.delete()
        self.assertEqual(self.for_start(now=self.start), [])
        Reservation.objects.filter(pk=unfinished_booking.pk).update(status=Reservation.Status.COMPLETED)
        self.assertEqual(self.for_start(now=self.start), [])
        dangling = self.device("in use without record")
        self.book(dangling, status=Reservation.Status.IN_USE)
        self.assertEqual(self.for_start(now=self.start), [])

    def test_marker_on_the_wrong_device_for_a_finished_usage_cannot_imply_free(self):
        marker_device = self.device("mismatched")
        marker = self.occupy(self.spare)
        usage = marker.usage
        UsageRecord.objects.filter(pk=usage.pk).update(ended_at=self.start)
        Reservation.objects.filter(pk=usage.reservation_id).update(status=Reservation.Status.COMPLETED)
        ActiveUsage.objects.filter(pk=marker.pk).update(equipment=marker_device)
        self.occupy(self.source)
        self.assertCountEqual([row.equipment_id for row in self.for_booking()], [self.spare.pk, marker_device.pk])
        self.assertEqual(self.for_start(now=self.start), [])

    def test_reservation_lookup_validates_time_and_limits_suggestions_after_exclusions(self):
        with self.assertRaises(InvalidInput):
            self.for_booking(start_at=self.start + timedelta(minutes=1))
        with self.assertRaises(InvalidInput):
            self.for_booking(now=self.start - timedelta(days=14))
        for n in range(8):
            self.device(f"alternative-{n}")
        self.assertEqual([item.name for item in self.for_booking()], [f"alternative-{n}" for n in range(5)])
