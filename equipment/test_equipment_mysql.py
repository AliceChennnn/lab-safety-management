from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction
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

    def create_equipment(self, lab, category, *, asset_code="E-01", **attributes):
        return Equipment.objects.create(lab=lab, category=category, asset_code=asset_code,
                                        name="Test equipment", **attributes)

    def test_asset_code_column_compares_case_accents_and_trailing_spaces_exactly(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                [Equipment._meta.db_table, "asset_code"],
            )
            self.assertEqual(cursor.fetchone(), ("utf8mb4_0900_bin",))

        codes = ("ASSET-E", "asset-e", "ASSET-É", "ASSET-E ")
        for code in codes:
            self.create_equipment(self.lab, self.category, asset_code=code)
        for code in codes:
            with self.subTest(code=code):
                self.assertEqual(Equipment.objects.get(lab=self.lab, asset_code=code).asset_code, code)
                with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                    self.create_equipment(self.lab, self.category, asset_code=code)
                self.assertEqual(caught.exception.args[0], 1062)

    def test_asset_code_remains_reserved_after_archiving_in_same_lab(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.ARCHIVED, booking_open=False,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_equipment(self.lab, self.category)
        other = self.create_equipment(self.other_lab, self.other_category)
        self.assertEqual(other.asset_code, self.equipment.asset_code)

    def test_non_available_statuses_cannot_be_opened_through_direct_database_update(self):
        for status in Equipment.Status.values[1:]:
            with self.subTest(status=status), self.assertRaises(IntegrityError), transaction.atomic():
                Equipment.objects.filter(pk=self.equipment.pk).update(status=status)
        self.assertEqual(require_booking_open(self.equipment.pk).pk, self.equipment.pk)

    def test_status_whitelist_applies_even_when_booking_is_closed(self):
        rows = Equipment.objects.filter(pk=self.equipment.pk)
        rows.update(status=Equipment.Status.FAULTED, booking_open=False)
        for status in ("available", "AVAILABLE ", "UNKNOWN"):
            with self.subTest(status=status), self.assertRaises(IntegrityError) as caught, transaction.atomic():
                rows.update(status=status)
            self.assertIn("equip_status_valid", str(caught.exception))
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.FAULTED)
        self.assertFalse(self.equipment.booking_open)

    def test_approval_mode_requires_an_exact_enum_value(self):
        for mode in ("manual", "AUTO ", "UNKNOWN"):
            with self.subTest(mode=mode), self.assertRaises(IntegrityError), transaction.atomic():
                EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode=mode)

    def test_asset_code_uniqueness_across_two_connections(self):
        values = {"lab_id": self.lab.pk, "category_id": self.category.pk,
                  "asset_code": "RACE-01", "name": "Concurrent equipment"}

        def insert_duplicate():
            db = connections[DEFAULT_DB_ALIAS]
            if db.connection is None:
                settings = db.settings_dict
                db.settings_dict = {
                    **settings, "OPTIONS": {**settings["OPTIONS"], "connect_timeout": 5, "read_timeout": 10},
                }
            with db.cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [1])
                cursor.execute("SELECT CONNECTION_ID()")
                (connection_id,) = cursor.fetchone()
            try:
                Equipment.objects.create(**values)
            except (IntegrityError, OperationalError) as error:
                return connection_id, error.args[0]
            return connection_id, None

        def close_contender_connection():
            connections[DEFAULT_DB_ALIAS].close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder,) = cursor.fetchone()
        with ThreadPoolExecutor(max_workers=1) as worker:
            try:
                with transaction.atomic():
                    Equipment.objects.create(**values)
                    contender_id, wait_error = worker.submit(insert_duplicate).result(timeout=12)
                    self.assertNotEqual(contender_id, holder)
                    self.assertEqual(wait_error, 1205)  # ER_LOCK_WAIT_TIMEOUT
                self.assertEqual(worker.submit(insert_duplicate).result(timeout=12), (contender_id, 1062))
            finally:
                worker.submit(close_contender_connection).result(timeout=12)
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
        self.assertEqual(require_booking_open(self.equipment.pk).pk, self.equipment.pk)
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        with self.assertRaises(ResourceNotFound):
            require_booking_open(self.equipment.pk)

    def test_scoped_history_lookups_allow_archived_rows_but_booking_does_not(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.ARCHIVED, booking_open=False,
        )
        with self.assertRaises(StateConflict):
            require_booking_open(self.equipment.pk)
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        self.assertEqual(get_equipment_in_lab(self.lab.pk, self.equipment.pk).status, Equipment.Status.ARCHIVED)
        self.assertEqual(get_equipment_policy(self.equipment.pk).lab_id, self.lab.pk)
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
