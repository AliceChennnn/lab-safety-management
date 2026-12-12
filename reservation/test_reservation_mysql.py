from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase

from .models import Reservation, ReservationSlot
from .selectors import has_reservation_conflict


class ReservationMySQLTests(MySQLTransactionTestCase):
    start = datetime(2027, 1, 6, 9, tzinfo=UTC)
    slot_length = timedelta(minutes=30)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Reservation, ReservationSlot)
        user = User.objects.create_user(username="reservation-member")
        lab = Lab.objects.create(name="Optics", created_by=user)
        self.membership = LabMembership.objects.create(user=user, lab=lab)
        category = EquipmentCategory.objects.create(lab=lab, name="Sensors")
        self.equipment = Equipment.objects.create(
            lab=lab, category=category, name="Meter", asset_code="M-01",
        )
        self.other_equipment = Equipment.objects.create(
            lab=lab, category=category, name="Other meter", asset_code="M-02",
        )

    def reserve(self, *, equipment=None, **overrides):
        equipment = self.equipment if equipment is None else equipment
        return Reservation.objects.create(
            **{
                "membership": self.membership,
                "equipment": equipment,
                "start_at": self.start,
                "end_at": self.start + 3 * self.slot_length,
                "effective_end_at": self.start + 3 * self.slot_length,
                "status": Reservation.Status.APPROVED,
                "approval_method": Reservation.ApprovalMethod.AUTO,
                "lab_name_snapshot": self.membership.lab.name,
                "equipment_name_snapshot": equipment.name,
                **overrides,
            },
        )

    def slot(self, reservation, starts_at):
        return ReservationSlot.objects.create(
            reservation=reservation, equipment_id=reservation.equipment_id, slot_start=starts_at,
        )

    def conflict(self, start, end, *, now=None, equipment=None):
        return has_reservation_conflict(
            equipment_id=(self.equipment if equipment is None else equipment).pk,
            start_at=start,
            end_at=end,
            now=self.start - self.slot_length if now is None else now,
        )

    def test_database_rejects_invalid_intervals_and_enum_values(self):
        for overrides in (
            {"end_at": self.start},
            {"effective_end_at": self.start - self.slot_length},
            {"effective_end_at": self.start + 4 * self.slot_length},
            {"status": "approved"},
            {"status": "APPROVED "},
            {"approval_method": "UNKNOWN"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(IntegrityError), transaction.atomic():
                self.reserve(**overrides)

    def test_half_open_overlap_is_bound_to_the_same_equipment(self):
        self.slot(self.reserve(), self.start)
        self.assertTrue(self.conflict(self.start + timedelta(minutes=10), self.start + self.slot_length))
        self.assertFalse(self.conflict(self.start - self.slot_length, self.start))
        self.assertFalse(self.conflict(self.start + self.slot_length, self.start + 2 * self.slot_length))
        self.assertFalse(
            self.conflict(self.start, self.start + self.slot_length, equipment=self.other_equipment),
        )
        self.slot(self.reserve(equipment=self.other_equipment), self.start)
        self.assertTrue(
            self.conflict(self.start, self.start + self.slot_length, equipment=self.other_equipment),
        )

    def test_non_occupying_statuses_ignore_even_stale_slot_rows(self):
        reservation = self.reserve()
        slot = self.slot(reservation, self.start)
        for status in (
            Reservation.Status.PENDING,
            Reservation.Status.CANCELLED,
            Reservation.Status.REJECTED,
            Reservation.Status.EXPIRED,
        ):
            with self.subTest(status=status):
                Reservation.objects.filter(pk=reservation.pk).update(status=status)
                self.assertFalse(self.conflict(self.start, self.start + self.slot_length))
        self.assertTrue(ReservationSlot.objects.filter(pk=slot.pk).exists())

    def test_stale_approved_slots_stop_blocking_at_the_start_deadline_without_writes(self):
        reservation = self.reserve()
        self.slot(reservation, self.start + self.slot_length)
        begin = self.start + self.slot_length
        end = self.start + 2 * self.slot_length
        expires_at = self.start + timedelta(minutes=15)

        self.assertTrue(self.conflict(begin, end, now=expires_at - timedelta(microseconds=1)))
        self.assertFalse(self.conflict(begin, end, now=expires_at))
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.APPROVED)
        self.assertEqual(reservation.slots.count(), 1)

    def test_in_use_and_completed_slots_respect_the_effective_end_without_replacing_actual_use(self):
        reservation = self.reserve(status=Reservation.Status.IN_USE)
        first_end = self.start + self.slot_length
        self.slot(reservation, self.start)
        self.slot(reservation, first_end)
        self.assertTrue(self.conflict(first_end, first_end + self.slot_length, now=first_end))
        Reservation.objects.filter(pk=reservation.pk).update(
            status=Reservation.Status.COMPLETED, effective_end_at=first_end,
        )
        remaining = self.start + timedelta(minutes=20)
        self.assertTrue(self.conflict(remaining, first_end, now=remaining))
        self.assertFalse(self.conflict(self.start, first_end, now=first_end))
        self.assertFalse(self.conflict(first_end, first_end + self.slot_length, now=remaining))

    def test_same_equipment_slot_is_unique_against_a_waiting_second_connection(self):
        original, duplicate = self.reserve(), self.reserve()
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()

        def try_insert_duplicate():
            database = connections[DEFAULT_DB_ALIAS]
            try:
                with database.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                try:
                    self.slot(duplicate, self.start)
                except OperationalError as error:
                    return connection_id, error.args[0]
                return connection_id, None
            finally:
                database.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic():
                self.slot(original, self.start)
                contender_id, error_code = worker.submit(try_insert_duplicate).result(timeout=10)
        self.assertNotEqual(holder_id, contender_id)
        self.assertEqual(error_code, 1205)  # InnoDB lock wait timeout.
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            self.slot(duplicate, self.start)
        self.assertEqual(caught.exception.args[0], 1062)
        self.assertEqual(ReservationSlot.objects.filter(equipment=self.equipment).count(), 1)
