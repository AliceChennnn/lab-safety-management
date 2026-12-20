from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import SimpleTestCase

from common.exceptions import InvalidInput, ServiceUnavailable
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase

from .models import ActiveFault, FaultReport
from .selectors import get_open_fault


class FaultSelectorTests(SimpleTestCase):
    def test_invalid_equipment_ids_are_rejected_without_querying(self):
        for equipment_id in (True, "1", 0, -1, 2**63):
            with self.subTest(equipment_id=equipment_id), self.assertRaises(InvalidInput):
                get_open_fault(equipment_id)


class FaultMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        self.assert_innodb_tables(FaultReport, ActiveFault)
        user = get_user_model().objects.create(username="fault-reporter")
        self.lab = Lab.objects.create(name="Optics", created_by=user)
        self.reporter = LabMembership.objects.create(lab=self.lab, user=user)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Instruments")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="E-01", name="Microscope",
        )
        self.other_equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="E-02", name="Camera",
        )

    def make_report(self, *, equipment=None):
        return FaultReport.objects.create(
            equipment=equipment or self.equipment,
            reporter=self.reporter,
            description="Intermittent shutoff",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
        )

    def test_close_and_reopen_preserve_report_history(self):
        self.assertIsNone(get_open_fault(self.equipment.pk))
        report = self.make_report()
        marker = ActiveFault.objects.create(equipment=self.equipment, fault=report)
        self.assertEqual(get_open_fault(self.equipment.pk), report)

        FaultReport.objects.filter(pk=report.pk).update(status=FaultReport.Status.CONFIRMED)
        self.assertEqual(get_open_fault(self.equipment.pk).status, FaultReport.Status.CONFIRMED)

        with transaction.atomic():
            FaultReport.objects.filter(pk=report.pk).update(status=FaultReport.Status.RESOLVED)
            marker.delete()
        self.assertIsNone(get_open_fault(self.equipment.pk))

        replacement = self.make_report()
        ActiveFault.objects.create(equipment=self.equipment, fault=replacement)
        self.assertEqual(get_open_fault(self.equipment.pk), replacement)
        self.assertCountEqual(FaultReport.objects.values_list("pk", flat=True), [report.pk, replacement.pk])
        self.assertEqual(FaultReport.objects.get(pk=report.pk).status, FaultReport.Status.RESOLVED)

    def test_one_report_cannot_be_attached_to_two_markers(self):
        report = self.make_report()
        ActiveFault.objects.create(equipment=self.equipment, fault=report)
        with self.assertRaises(IntegrityError) as caught, transaction.atomic():
            ActiveFault.objects.create(equipment=self.other_equipment, fault=report)
        self.assertEqual(caught.exception.args[0], 1062)

    def test_open_fault_uniqueness_blocks_a_concurrent_insert(self):
        first = self.make_report()
        second = self.make_report()
        equipment_id = self.equipment.pk

        def insert_second_marker():
            db = connections[DEFAULT_DB_ALIAS]
            try:
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [1])
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                try:
                    ActiveFault.objects.create(equipment_id=equipment_id, fault_id=second.pk)
                except (IntegrityError, OperationalError) as error:
                    return connection_id, error.args[0]
                return connection_id, None
            finally:
                db.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()
        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic():
                ActiveFault.objects.create(equipment=self.equipment, fault=first)
                waiter_id, wait_error = worker.submit(insert_second_marker).result(timeout=10)
                self.assertNotEqual(waiter_id, holder_id)
                self.assertEqual(wait_error, 1205)  # ER_LOCK_WAIT_TIMEOUT
            contender_id, duplicate_error = worker.submit(insert_second_marker).result(timeout=10)
        self.assertNotEqual(contender_id, holder_id)
        self.assertEqual(duplicate_error, 1062)  # ER_DUP_ENTRY
        self.assertEqual(list(ActiveFault.objects.values_list("fault_id", flat=True)), [first.pk])

    def test_inconsistent_marker_fails_closed(self):
        report = self.make_report()
        with self.assertRaises(ServiceUnavailable):
            get_open_fault(self.equipment.pk)
        marker = ActiveFault(equipment=self.other_equipment, fault=report)
        with self.assertRaises(ValidationError):
            marker.clean()
        marker.save()
        with self.assertRaises(ServiceUnavailable):
            get_open_fault(self.other_equipment.pk)
        with self.assertRaises(ServiceUnavailable):
            get_open_fault(self.equipment.pk)

        ActiveFault.objects.filter(pk=marker.pk).update(equipment=self.equipment)
        FaultReport.objects.filter(pk=report.pk).update(status=FaultReport.Status.DISMISSED)
        with self.assertRaises(ServiceUnavailable):
            get_open_fault(self.equipment.pk)

    def test_second_unmarked_report_is_not_hidden_by_a_valid_marker(self):
        first = self.make_report()
        ActiveFault.objects.create(equipment=self.equipment, fault=first)
        self.make_report()
        with self.assertRaises(ServiceUnavailable):
            get_open_fault(self.equipment.pk)

    def test_status_and_occurrence_stage_require_exact_values(self):
        report = self.make_report()
        for field, value in (
            ("status", "reported"),
            ("status", "REPORTED "),
            ("status", "UNKNOWN"),
            ("occurrence_stage", "before"),
            ("occurrence_stage", "BEFORE "),
            ("occurrence_stage", "UNKNOWN"),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(IntegrityError), transaction.atomic():
                FaultReport.objects.filter(pk=report.pk).update(**{field: value})

    def test_reporter_must_belong_to_the_equipment_lab(self):
        other_lab = Lab.objects.create(name="Electronics", created_by=self.reporter.user)
        other_member = LabMembership.objects.create(lab=other_lab, user=self.reporter.user)
        report = self.make_report()
        report.reporter = other_member
        with self.assertRaises(ValidationError) as caught:
            report.clean()
        self.assertIn("reporter", caught.exception.message_dict)

    def test_report_references_protect_history(self):
        report = self.make_report()
        marker = ActiveFault.objects.create(equipment=self.equipment, fault=report)
        with self.assertRaises(ProtectedError):
            report.delete()
        marker.delete()
        with self.assertRaises(ProtectedError):
            self.reporter.delete()
        self.assertTrue(FaultReport.objects.filter(pk=report.pk).exists())
