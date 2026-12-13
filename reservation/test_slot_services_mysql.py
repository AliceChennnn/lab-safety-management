from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.transaction import TransactionManagementError

from accounts.models import User
from common.context import system_context
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceConflict, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from usage.models import UsageRecord

from .models import Reservation, ReservationSlot
from .services import allocate_reservation_slots, release_reservation_slots
from .validation import SLOT_DURATION


class ReservationSlotServiceMySQLTests(BusinessMySQLTestCase):
    start = datetime(2027, 1, 6, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        user = User.objects.create_user(username="slot-owner")
        self.lab = Lab.objects.create(name="Optics", created_by=user)
        self.membership = LabMembership.objects.create(user=user, lab=self.lab)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Sensors")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, name="Meter", asset_code="M-01",
        )
        self.ctx = self.context_for(self.lab, now=self.start - SLOT_DURATION)

    def context_for(self, lab, *, now):
        return system_context(now=now, scope=Scope.LAB, lab_id=lab.pk, event_key="reservation:test")

    def reserve(self, **overrides):
        return Reservation.objects.create(
            **{
                "membership": self.membership,
                "equipment": self.equipment,
                "start_at": self.start,
                "end_at": self.start + 3 * SLOT_DURATION,
                "effective_end_at": self.start + 3 * SLOT_DURATION,
                "status": Reservation.Status.APPROVED,
                "approval_method": Reservation.ApprovalMethod.AUTO,
                "lab_name_snapshot": self.lab.name,
                "equipment_name_snapshot": self.equipment.name,
                **overrides,
            },
        )

    def test_allocates_ordered_persisted_slots_and_reuses_an_exact_allocation(self):
        reservation = self.reserve()
        with business_transaction():
            allocated = allocate_reservation_slots(reservation.pk, ctx=self.ctx)
            again = allocate_reservation_slots(reservation.pk, ctx=self.ctx)

        self.assertEqual(allocated, again)
        self.assertEqual(
            [slot.slot_start for slot in allocated],
            [self.start + offset * SLOT_DURATION for offset in range(3)],
        )
        self.assertTrue(all(slot.pk and slot.equipment_id == self.equipment.pk for slot in allocated))
        self.assertEqual(reservation.slots.count(), 3)

    def test_duplicate_slot_does_not_partially_allocate_or_break_the_outer_transaction(self):
        original = self.reserve()
        ReservationSlot.objects.create(
            reservation=original, equipment=self.equipment, slot_start=self.start + SLOT_DURATION,
        )
        new = self.reserve()
        with business_transaction():
            with self.assertRaises(ResourceConflict):
                allocate_reservation_slots(new.pk, ctx=self.ctx)
            self.assertFalse(new.slots.exists())
            self.assertEqual(original.slots.count(), 1)

    def test_rejects_a_partial_existing_allocation(self):
        reservation = self.reserve()
        ReservationSlot.objects.create(
            reservation=reservation, equipment=self.equipment, slot_start=self.start,
        )
        with self.assertRaises(ServiceUnavailable), business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=self.ctx)
        self.assertEqual(reservation.slots.count(), 1)

    def test_services_require_business_lock_and_scope_and_approved_status(self):
        reservation = self.reserve(status=Reservation.Status.PENDING)
        with transaction.atomic():
            for service in (allocate_reservation_slots, release_reservation_slots):
                with self.subTest(service=service), self.assertRaises(TransactionManagementError):
                    service(reservation.pk, ctx=self.ctx)
        other = Lab.objects.create(name="Other", created_by=self.membership.user)
        other_ctx = self.context_for(other, now=self.ctx.now)
        with business_transaction():
            for service in (allocate_reservation_slots, release_reservation_slots):
                with self.subTest(service=service), self.assertRaises(ResourceNotFound):
                    service(reservation.pk, ctx=other_ctx)
            with self.assertRaises(StateConflict):
                allocate_reservation_slots(reservation.pk, ctx=self.ctx)
        self.assertFalse(reservation.slots.exists())

    def test_terminal_release_is_idempotent_and_preserves_other_reservations(self):
        reservation = self.reserve()
        later_start = reservation.end_at
        later = self.reserve(
            start_at=later_start, end_at=later_start + SLOT_DURATION,
            effective_end_at=later_start + SLOT_DURATION,
        )
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=self.ctx)
            allocate_reservation_slots(later.pk, ctx=self.ctx)
            Reservation.objects.filter(pk=reservation.pk).update(status=Reservation.Status.CANCELLED)
            self.assertEqual(release_reservation_slots(reservation.pk, ctx=self.ctx), 3)
            self.assertEqual(release_reservation_slots(reservation.pk, ctx=self.ctx), 0)
        self.assertEqual(later.slots.count(), 1)

    def test_completion_releases_only_whole_slots_after_the_actual_stop(self):
        reservation = self.reserve()
        ended_at = self.start + timedelta(minutes=10)
        cutoff = self.start + SLOT_DURATION
        ctx = self.context_for(self.lab, now=ended_at)
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=self.ctx)
            Reservation.objects.filter(pk=reservation.pk).update(status=Reservation.Status.IN_USE)
            with self.assertRaises(StateConflict):
                release_reservation_slots(reservation.pk, from_at=cutoff, ctx=ctx)
            Reservation.objects.filter(pk=reservation.pk).update(
                status=Reservation.Status.COMPLETED, effective_end_at=cutoff,
            )
            UsageRecord.objects.create(
                reservation=reservation, started_at=self.start, ended_at=ended_at, start_condition="OK",
            )
            with self.assertRaises(InvalidInput):
                release_reservation_slots(reservation.pk, from_at=self.start, ctx=ctx)
            self.assertEqual(release_reservation_slots(reservation.pk, from_at=cutoff, ctx=ctx), 2)
            self.assertEqual(release_reservation_slots(reservation.pk, from_at=cutoff, ctx=ctx), 0)

        self.assertEqual(list(reservation.slots.values_list("slot_start", flat=True)), [self.start])

    def test_completion_without_confirmed_stop_does_not_release_slots(self):
        reservation = self.reserve()
        cutoff = self.start + SLOT_DURATION
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=self.ctx)
            Reservation.objects.filter(pk=reservation.pk).update(
                status=Reservation.Status.COMPLETED, effective_end_at=cutoff,
            )
        with self.assertRaises(ServiceUnavailable), business_transaction():
            release_reservation_slots(reservation.pk, from_at=cutoff, ctx=self.ctx)
        self.assertEqual(reservation.slots.count(), 3)

    def test_completion_accepts_the_equivalent_cutoff_in_a_repeated_local_hour(self):
        start = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
        end = start + 3 * SLOT_DURATION
        cutoff = start + 2 * SLOT_DURATION
        repeated_hour = cutoff.astimezone(ZoneInfo("America/New_York"))
        self.assertEqual(repeated_hour.fold, 1)
        reservation = self.reserve(start_at=start, end_at=end, effective_end_at=end)
        approval_ctx = self.context_for(self.lab, now=start - SLOT_DURATION)
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=approval_ctx)
            Reservation.objects.filter(pk=reservation.pk).update(
                status=Reservation.Status.COMPLETED, effective_end_at=cutoff,
            )
            UsageRecord.objects.create(
                reservation=reservation, started_at=start, ended_at=cutoff, start_condition="OK",
            )
            self.assertEqual(
                release_reservation_slots(
                    reservation.pk, from_at=repeated_hour, ctx=self.context_for(self.lab, now=cutoff),
                ),
                1,
            )
        self.assertEqual(
            list(reservation.slots.order_by("slot_start").values_list("slot_start", flat=True)),
            [start, start + SLOT_DURATION],
        )
