from concurrent.futures import ThreadPoolExecutor
from threading import Event

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS, IntegrityError, connection, connections, transaction
from django.db.models.deletion import ProtectedError

from common.exceptions import ResourceNotFound, StateConflict
from org.models import Lab
from tests.mysql import MySQLTransactionTestCase

from .models import Equipment, EquipmentCategory
from .selectors import get_equipment_in_lab, get_equipment_policy, require_booking_open


class EquipmentMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        self.assert_innodb_tables(Lab, EquipmentCategory, Equipment)
        creator = get_user_model().objects.create(username="equipment-owner")
        self.lab = Lab.objects.create(name="Optics", created_by=creator)
        self.other_lab = Lab.objects.create(name="Chemistry", created_by=creator)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Microscopes")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Sensors")
        self.equipment = self.create_equipment(self.lab, self.category)

    def create_equipment(self, lab, category, **attributes):
        return Equipment.objects.create(lab=lab, category=category, asset_code="E-01",
                                        name="Test equipment", **attributes)

    def test_asset_code_remains_reserved_after_archiving_in_same_lab(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.ARCHIVED, booking_open=False,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_equipment(self.lab, self.category)
        other = self.create_equipment(self.other_lab, self.other_category)
        self.assertEqual(other.asset_code, self.equipment.asset_code)

    def test_non_available_statuses_cannot_be_opened_through_direct_database_update(self):
        for status in (*Equipment.Status.values[1:], "available", "AVAILABLE "):
            with self.subTest(status=status), self.assertRaises(IntegrityError), transaction.atomic():
                Equipment.objects.filter(pk=self.equipment.pk).update(status=status)
        self.assertEqual(require_booking_open(self.equipment.pk).pk, self.equipment.pk)

    def test_approval_mode_requires_an_exact_enum_value(self):
        for mode in ("manual", "AUTO ", "UNKNOWN"):
            with self.subTest(mode=mode), self.assertRaises(IntegrityError), transaction.atomic():
                EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode=mode)

    def test_asset_code_uniqueness_across_two_connections(self):
        ready = Event()
        values = {"lab_id": self.lab.pk, "category_id": self.category.pk,
                  "asset_code": "RACE-01", "name": "Concurrent equipment"}

        def insert_duplicate():
            db = connections[DEFAULT_DB_ALIAS]
            settings = db.settings_dict
            db.settings_dict = {
                **settings, "OPTIONS": {**settings["OPTIONS"], "connect_timeout": 5, "read_timeout": 10},
            }
            try:
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [5])
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                ready.set()
                try:
                    Equipment.objects.create(**values)
                except IntegrityError as error:
                    return connection_id, error.args[0]
                return connection_id, None
            finally:
                db.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder,) = cursor.fetchone()
        with ThreadPoolExecutor(max_workers=1) as worker:
            with transaction.atomic():
                Equipment.objects.create(**values)
                contender = worker.submit(insert_duplicate)
                self.assertTrue(ready.wait(timeout=8))
            contender_id, error_code = contender.result(timeout=12)
        self.assertNotEqual(contender_id, holder)
        self.assertEqual(error_code, 1062)
        self.assertEqual(Equipment.objects.filter(lab_id=self.lab.pk, asset_code="RACE-01").count(), 1)

    def test_scoped_query_treats_other_lab_and_missing_equipment_the_same(self):
        self.assertEqual(get_equipment_in_lab(self.lab.pk, self.equipment.pk), self.equipment)
        for lab_id, equipment_id in ((self.other_lab.pk, self.equipment.pk), (self.lab.pk, self.equipment.pk + 1)):
            with self.subTest(lab_id=lab_id, equipment_id=equipment_id), self.assertRaises(ResourceNotFound):
                get_equipment_in_lab(lab_id, equipment_id)

    def test_queries_reject_inconsistent_equipment_category_even_if_written_outside_workflow(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(category=self.other_category)
        for read, args in (
            (get_equipment_in_lab, (self.lab.pk, self.equipment.pk)),
            (require_booking_open, (self.equipment.pk,)),
            (get_equipment_policy, (self.equipment.pk,)),
        ):
            with self.subTest(read=read.__name__), self.assertRaises(ResourceNotFound):
                read(*args)

    def test_booking_open_requires_current_flag_and_lab_status(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=False)
        with self.assertRaises(StateConflict):
            require_booking_open(self.equipment.pk)
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=True)
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        with self.assertRaises(ResourceNotFound):
            require_booking_open(self.equipment.pk)

    def test_new_snapshot_reads_current_category_and_equipment_values(self):
        before = get_equipment_policy(self.equipment.pk)
        EquipmentCategory.objects.filter(pk=self.category.pk).update(
            requires_qualification=False, approval_mode=EquipmentCategory.ApprovalMode.MANUAL,
            policy_version=3, training_version=2,
        )
        Equipment.objects.filter(pk=self.equipment.pk).update(policy_version=4)
        after = get_equipment_policy(self.equipment.pk)
        self.assertEqual((before.policy_version, before.training_version), ((1, 1), 1))
        self.assertEqual((after.policy_version, after.training_version), ((4, 3), 2))
        self.assertFalse(after.requires_qualification)
        self.assertEqual(after.approval_mode, EquipmentCategory.ApprovalMode.MANUAL)

    def test_equipment_protects_referenced_category_and_lab(self):
        with self.assertRaises(ProtectedError):
            self.category.delete()
        with self.assertRaises(ProtectedError):
            self.lab.delete()
