from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase
from django.utils import timezone

from common.exceptions import InvalidInput, ResourceNotFound
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultBookingRecovery, FaultReport
from fault.selectors import get_booking_recovery_in_lab
from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase


class FaultBookingRecoveryInputTests(SimpleTestCase):
    def test_rejects_invalid_ids_before_querying(self):
        valid = {"lab_id": 1, "fault_id": 2, "recovery_id": 3}
        for field in valid:
            for value in (True, "1", 0, -1, 2**63):
                with self.subTest(field=field, value=value), self.assertRaises(InvalidInput):
                    get_booking_recovery_in_lab(**(valid | {field: value}))


class FaultBookingRecoveryMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(FaultReport, FaultBookingRecovery)
        users = get_user_model().objects
        owner = users.create(username="c02-recovery-owner")
        self.reopened_by = users.create(username="c02-recovery-leader")
        self.lab = Lab.objects.create(name="Optics", created_by=owner)
        self.other_lab = Lab.objects.create(name="Electronics", created_by=owner)
        self.reporter = LabMembership.objects.create(lab=self.lab, user=owner)
        self.other_reporter = LabMembership.objects.create(lab=self.other_lab, user=owner)
        self.leadership = LabMembership.objects.create(lab=self.lab, user=self.reopened_by, role="LEADER")
        LabMembership.objects.create(lab=self.other_lab, user=self.reopened_by, role="LEADER")
        category = EquipmentCategory.objects.create(lab=self.lab, name="Instruments")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Controls")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="C02-01", name="Microscope",
        )
        self.other_equipment = Equipment.objects.create(
            lab=self.other_lab, category=self.other_category, asset_code="C02-01", name="Oscilloscope",
        )
        self.reopened_at = timezone.now().replace(microsecond=123456)

    def make_fault(self, *, equipment=None, reporter=None, with_repair=True):
        return FaultReport.objects.create(
            equipment=self.equipment if equipment is None else equipment,
            reporter=self.reporter if reporter is None else reporter,
            description="Intermittent shutoff",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.RESOLVED,
            reported_at=self.reopened_at - timedelta(hours=1),
            closed_by=self.reopened_by,
            closed_at=self.reopened_at if with_repair else self.reopened_at - timedelta(minutes=5),
            closure_note="Closed after an on-site check",
        )

    def make_recovery(self, fault, *, with_repair=True, **overrides):
        fields = {
            "fault": fault, "reopened_by": self.reopened_by, "reopened_at": self.reopened_at,
            "with_repair": with_repair,
        }
        return FaultBookingRecovery.objects.create(**(fields | overrides))

    def test_matching_ids_return_the_persisted_recovery(self):
        for with_repair in (True, False):
            with self.subTest(with_repair=with_repair):
                fault = self.make_fault(with_repair=with_repair)
                recovery = self.make_recovery(fault, with_repair=with_repair)
                found = get_booking_recovery_in_lab(
                    lab_id=self.lab.pk, fault_id=fault.pk, recovery_id=recovery.pk,
                )
                self.assertEqual(
                    (found.pk, found.fault_id, found.reopened_by_id, found.reopened_at, found.with_repair),
                    (recovery.pk, fault.pk, self.reopened_by.pk, self.reopened_at, with_repair),
                )

    def test_rejects_wrong_lab_and_mismatched_fault_or_recovery(self):
        fault = self.make_fault()
        recovery = self.make_recovery(fault)
        same_lab_fault = self.make_fault()
        same_lab_recovery = self.make_recovery(same_lab_fault)
        other_lab_fault = self.make_fault(equipment=self.other_equipment, reporter=self.other_reporter)
        other_lab_recovery = self.make_recovery(other_lab_fault)
        for lab_id, fault_id, recovery_id in (
            (self.other_lab.pk, fault.pk, recovery.pk),
            (self.lab.pk, same_lab_fault.pk, recovery.pk),
            (self.lab.pk, fault.pk, same_lab_recovery.pk),
            (self.lab.pk, other_lab_fault.pk, other_lab_recovery.pk),
            (self.lab.pk, fault.pk, other_lab_recovery.pk),
            (self.lab.pk, fault.pk, recovery.pk + 1000),
        ):
            with self.subTest(lab_id=lab_id, fault_id=fault_id, recovery_id=recovery_id):
                with self.assertRaises(ResourceNotFound):
                    get_booking_recovery_in_lab(lab_id=lab_id, fault_id=fault_id, recovery_id=recovery_id)

    def test_rejects_historical_binding_when_equipment_category_is_in_another_lab(self):
        fault = self.make_fault()
        recovery = self.make_recovery(fault)
        Equipment.objects.filter(pk=self.equipment.pk).update(category_id=self.other_category.pk)
        for lab_id in (self.lab.pk, self.other_lab.pk):
            with self.subTest(lab_id=lab_id), self.assertRaises(ResourceNotFound):
                get_booking_recovery_in_lab(lab_id=lab_id, fault_id=fault.pk, recovery_id=recovery.pk)

    def test_later_closure_archival_renames_and_actor_status_preserve_history(self):
        fault = self.make_fault(with_repair=False)
        recovery = self.make_recovery(fault, with_repair=False)
        later = self.reopened_at + timedelta(minutes=30)
        Equipment.objects.filter(pk=self.equipment.pk).update(
            name="Relabelled equipment", status=Equipment.Status.ARCHIVED, booking_open=False,
        )
        Lab.objects.filter(pk=self.lab.pk).update(name="Archived lab", status=Lab.Status.ARCHIVED, archived_at=later)
        get_user_model().objects.filter(pk=self.reopened_by.pk).update(
            username="renamed-recovery-leader", is_active=False,
        )
        LabMembership.objects.filter(pk=self.leadership.pk).update(
            role=LabMembership.Role.MEMBER, status=LabMembership.Status.ENDED,
            active_marker=None, ended_at=later, end_reason="LAB_DISSOLVED",
        )

        found = get_booking_recovery_in_lab(lab_id=self.lab.pk, fault_id=fault.pk, recovery_id=recovery.pk)
        self.assertEqual(
            (found.pk, found.fault_id, found.reopened_by_id, found.reopened_at, found.with_repair),
            (recovery.pk, fault.pk, self.reopened_by.pk, self.reopened_at, False),
        )

    def test_fault_uniqueness_blocks_a_second_connection(self):
        fault = self.make_fault()

        def try_duplicate():
            database = connections[DEFAULT_DB_ALIAS]
            try:
                with database.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [1])
                    cursor.execute("SELECT CONNECTION_ID()")
                    (database_id,) = cursor.fetchone()
                try:
                    self.make_recovery(fault)
                except (IntegrityError, OperationalError) as error:
                    return database_id, error.args[0]
                return database_id, None
            finally:
                database.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()
        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic():
                first = self.make_recovery(fault)
                waiter_id, wait_error = worker.submit(try_duplicate).result(timeout=10)
                self.assertNotEqual(waiter_id, holder_id)
                self.assertEqual(wait_error, 1205)  # ER_LOCK_WAIT_TIMEOUT
            contender_id, duplicate_error = worker.submit(try_duplicate).result(timeout=10)
        self.assertNotEqual(contender_id, holder_id)
        self.assertEqual(duplicate_error, 1062)  # ER_DUP_ENTRY
        self.assertEqual(FaultBookingRecovery.objects.get(fault=fault).pk, first.pk)

    def test_required_fields_and_protected_references_preserve_records(self):
        fault = self.make_fault()
        for key in ("reopened_at", "with_repair", "reopened_by"):
            with self.subTest(key=key), self.assertRaises(IntegrityError), transaction.atomic():
                self.make_recovery(fault, **{key: None})
        person = get_user_model().objects.create(username="c02-protected-recovery-user")
        recovery = self.make_recovery(fault, reopened_by=person)
        for instance in (fault, person):
            with self.subTest(instance=instance), self.assertRaises(ProtectedError) as caught:
                instance.delete()
            self.assertIn(recovery, caught.exception.protected_objects)
        self.assertTrue(FaultBookingRecovery.objects.filter(pk=recovery.pk).exists())
