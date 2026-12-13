from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction
from django.db.transaction import TransactionManagementError

from common.context import system_context
from common.enums import Scope
from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase

from .models import ActiveUsage, UsageAnomaly, UsageRecord
from .selectors import (
    get_active_usage,
    has_active_usage_for_member,
    has_active_usage_in_lab,
    has_usage_leave_conflict,
)
from .services import record_usage_anomaly_state


class UsageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create(username="usage-user")
        self.lab = Lab.objects.create(name="Optics", created_by=self.user)
        self.other_lab = Lab.objects.create(name="Chemistry", created_by=self.user)
        self.membership = LabMembership.objects.create(user=self.user, lab=self.lab)
        self.other_membership = LabMembership.objects.create(user=self.user, lab=self.other_lab)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Microscopes")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, asset_code="U-01", name="Microscope"
        )
        self.start_at = datetime(2026, 12, 12, 10, tzinfo=UTC)
        self.end_at = self.start_at + timedelta(hours=1)
        self.reservation = self.create_reservation(self.start_at, self.end_at)
        self.usage = self.create_usage(self.reservation)

    def create_reservation(self, start_at, end_at):
        return Reservation.objects.create(
            membership=self.membership,
            equipment=self.equipment,
            start_at=start_at,
            end_at=end_at,
            effective_end_at=end_at,
            status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )

    def create_usage(self, reservation):
        return UsageRecord.objects.create(
            reservation=reservation, started_at=reservation.start_at, start_condition="NORMAL"
        )

    def test_actual_occupation_tables_use_innodb(self):
        self.assert_innodb_tables(UsageRecord, ActiveUsage, UsageAnomaly)

    def test_reservation_and_both_marker_relations_are_unique(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create_usage(self.reservation)

        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        later_reservation = self.create_reservation(self.end_at, self.end_at + timedelta(hours=1))
        later_usage = self.create_usage(later_reservation)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiveUsage.objects.create(equipment=self.equipment, usage=later_usage)

        another_device = Equipment.objects.create(
            lab=self.lab, category=self.equipment.category, asset_code="U-02", name="Second microscope"
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActiveUsage.objects.create(equipment=another_device, usage=self.usage)
        self.assertEqual(ActiveUsage.objects.get(), marker)

    def test_same_equipment_occupation_is_unique_across_connections(self):
        later_reservation = self.create_reservation(self.end_at, self.end_at + timedelta(hours=1))
        later_usage = self.create_usage(later_reservation)
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()

        def try_insert():
            database = connections[DEFAULT_DB_ALIAS]
            with database.cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                cursor.execute("SELECT CONNECTION_ID()")
                (contender_id,) = cursor.fetchone()
            try:
                ActiveUsage.objects.using(DEFAULT_DB_ALIAS).create(
                    equipment_id=self.equipment.pk, usage_id=later_usage.pk,
                )
            except (IntegrityError, OperationalError) as error:
                return contender_id, error.args[0]
            return contender_id, None

        cases = (
            (False, 1062, self.usage.pk),  # Duplicate key after the holder commits.
            (True, None, later_usage.pk),
        )
        with ThreadPoolExecutor(max_workers=1) as worker:
            try:
                for holder_rolls_back, expected_error, expected_usage in cases:
                    with self.subTest(holder_rolls_back=holder_rolls_back):
                        with transaction.atomic():
                            ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
                            contender_id, error = worker.submit(try_insert).result(timeout=10)
                            self.assertNotEqual(contender_id, holder_id)
                            self.assertEqual(error, 1205)  # The uncommitted marker locks the key.
                            if holder_rolls_back:
                                transaction.set_rollback(True)
                        retry_id, error = worker.submit(try_insert).result(timeout=10)
                        self.assertEqual(retry_id, contender_id)
                        self.assertEqual(error, expected_error)
                        marker = ActiveUsage.objects.get(equipment=self.equipment)
                        self.assertEqual(marker.usage_id, expected_usage)
                    ActiveUsage.objects.filter(equipment=self.equipment).delete()
            finally:
                worker.submit(connections.close_all).result(timeout=10)

    def test_actual_occupation_persists_after_authorization_ends(self):
        self.assertIsNone(get_active_usage(self.equipment.pk))
        self.assertFalse(has_active_usage_for_member(self.membership.pk))
        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        UsageRecord.objects.filter(pk=self.usage.pk).update(
            authorization_ended_at=self.start_at + timedelta(minutes=10),
            authorization_end_reason="EQUIPMENT_FAULT",
        )

        self.assertEqual(get_active_usage(self.equipment.pk), self.usage)
        self.assertTrue(has_active_usage_in_lab(self.lab.pk))
        self.assertTrue(has_active_usage_for_member(self.membership.pk))
        self.assertFalse(has_active_usage_in_lab(self.other_lab.pk))
        self.assertFalse(has_active_usage_for_member(self.other_membership.pk))

        # The test represents the confirmed-stop workflow's two writes.
        with transaction.atomic():
            UsageRecord.objects.filter(pk=self.usage.pk).update(ended_at=self.end_at)
            marker.delete()
        self.assertIsNone(get_active_usage(self.equipment.pk))
        self.assertFalse(has_active_usage_in_lab(self.lab.pk))
        self.assertTrue(UsageRecord.objects.filter(pk=self.usage.pk).exists())

    def test_inconsistent_marker_refuses_usage_lookup_without_hiding_occupation(self):
        another_device = Equipment.objects.create(
            lab=self.lab, category=self.equipment.category, asset_code="U-02", name="Second microscope"
        )
        marker = ActiveUsage.objects.create(equipment=another_device, usage=self.usage)
        with self.assertRaises(ServiceUnavailable):
            get_active_usage(another_device.pk)
        self.assertTrue(has_active_usage_in_lab(self.lab.pk))

        ActiveUsage.objects.filter(pk=marker.pk).update(equipment=self.equipment)
        UsageRecord.objects.filter(pk=self.usage.pk).update(ended_at=self.end_at)
        with self.assertRaises(ServiceUnavailable):
            get_active_usage(self.equipment.pk)
        self.assertTrue(has_active_usage_for_member(self.membership.pk))

    def test_leave_conflict_uses_half_open_reservation_and_exact_membership(self):
        ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        within = self.start_at + timedelta(minutes=30)
        self.assertTrue(has_usage_leave_conflict(
            membership_id=self.membership.pk, start_at=within, end_at=self.end_at, now=within,
        ))
        self.assertFalse(has_usage_leave_conflict(
            membership_id=self.membership.pk,
            start_at=self.end_at,
            end_at=self.end_at + timedelta(hours=1),
            now=within,
        ))
        self.assertFalse(has_usage_leave_conflict(
            membership_id=self.membership.pk,
            start_at=self.start_at - timedelta(hours=1),
            end_at=self.start_at,
            now=within,
        ))
        self.assertFalse(has_usage_leave_conflict(
            membership_id=self.other_membership.pk,
            start_at=within,
            end_at=self.end_at,
            now=self.end_at,
        ))

    def test_unended_overdue_usage_conflicts_with_disjoint_leave_at_cutoff(self):
        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        query = {
            "membership_id": self.membership.pk,
            "start_at": self.end_at + timedelta(hours=1),
            "end_at": self.end_at + timedelta(hours=2),
        }
        self.assertFalse(has_usage_leave_conflict(**query, now=self.end_at - timedelta(microseconds=1)))
        self.assertTrue(has_usage_leave_conflict(**query, now=self.end_at))
        with transaction.atomic():
            UsageRecord.objects.filter(pk=self.usage.pk).update(ended_at=self.end_at + timedelta(minutes=1))
            marker.delete()
        self.assertFalse(has_usage_leave_conflict(**query, now=self.end_at + timedelta(minutes=1)))

    def test_usage_end_checks_reject_invalid_times_and_method(self):
        for changes in (
            {"ended_at": self.start_at - timedelta(microseconds=1)},
            {"authorization_ended_at": self.start_at - timedelta(microseconds=1)},
            {"end_method": "owner"},
        ):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                UsageRecord.objects.filter(pk=self.usage.pk).update(**changes)

    def test_anomaly_type_is_exact_and_unique_for_each_usage(self):
        anomaly = {
            "usage": self.usage, "occurred_at": self.end_at, "detected_at": self.end_at,
        }
        UsageAnomaly.objects.create(**anomaly, anomaly_type=UsageAnomaly.Type.OVERDUE)
        for invalid_type in (UsageAnomaly.Type.OVERDUE, "overdue", "OVERDUE "):
            with self.subTest(anomaly_type=invalid_type), self.assertRaises(IntegrityError), transaction.atomic():
                UsageAnomaly.objects.create(**anomaly, anomaly_type=invalid_type)
        UsageAnomaly.objects.create(**anomaly, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT)
        self.assertEqual(UsageAnomaly.objects.filter(usage=self.usage).count(), 2)

    def anomaly_context(self, now, *, lab=None):
        return system_context(
            scope=Scope.LAB,
            lab_id=(self.lab if lab is None else lab).pk,
            now=now,
            event_key="usage-anomaly-state-test",
        )

    def test_recording_anomalies_preserves_first_end_and_actual_occupation(self):
        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        fact = self.start_at + timedelta(minutes=10)
        detected = fact + timedelta(minutes=5)

        with business_transaction():
            first, created = record_usage_anomaly_state(
                usage_id=self.usage.pk,
                anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
                occurred_at=fact,
                ctx=self.anomaly_context(detected),
            )
        self.assertTrue(created)
        self.assertEqual((first.occurred_at, first.detected_at), (fact, detected))

        later = self.end_at + timedelta(minutes=2)
        with business_transaction():
            duplicate, created = record_usage_anomaly_state(
                usage_id=self.usage.pk,
                anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
                occurred_at=detected,
                ctx=self.anomaly_context(later),
            )
            overdue, overdue_created = record_usage_anomaly_state(
                usage_id=self.usage.pk,
                anomaly_type=UsageAnomaly.Type.OVERDUE,
                occurred_at=self.end_at,
                ctx=self.anomaly_context(later),
            )

        self.assertFalse(created)
        self.assertEqual(duplicate.pk, first.pk)
        self.assertEqual((duplicate.occurred_at, duplicate.detected_at), (fact, detected))
        self.assertTrue(overdue_created)
        self.assertEqual(overdue.occurred_at, self.end_at)
        self.assertEqual(UsageAnomaly.objects.count(), 2)
        self.usage.refresh_from_db()
        self.assertEqual(self.usage.authorization_ended_at, fact)
        self.assertEqual(self.usage.authorization_end_reason, UsageAnomaly.Type.EQUIPMENT_FAULT)
        self.assertIsNone(self.usage.ended_at)
        self.assertEqual(get_active_usage(self.equipment.pk), self.usage)
        self.assertEqual(ActiveUsage.objects.get(usage=self.usage), marker)

    def test_prior_reservation_cutoff_applies_when_later_anomaly_is_detected_first(self):
        ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        later = self.end_at + timedelta(minutes=5)
        with business_transaction():
            fault, created = record_usage_anomaly_state(
                usage_id=self.usage.pk,
                anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
                occurred_at=later,
                ctx=self.anomaly_context(later),
            )

        self.assertTrue(created)
        self.assertEqual(fault.occurred_at, later)
        self.assertEqual(UsageAnomaly.objects.get(), fault)
        self.usage.refresh_from_db()
        self.assertEqual(self.usage.authorization_ended_at, self.end_at)
        self.assertEqual(self.usage.authorization_end_reason, UsageAnomaly.Type.OVERDUE)
        self.assertEqual(get_active_usage(self.equipment.pk), self.usage)

    def test_anomaly_state_requires_public_transaction_and_verified_usage_scope(self):
        ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        fact = self.start_at + timedelta(minutes=10)
        args = {
            "usage_id": self.usage.pk,
            "anomaly_type": UsageAnomaly.Type.EQUIPMENT_FAULT,
            "occurred_at": fact,
        }

        with self.assertRaises(TransactionManagementError), transaction.atomic():
            record_usage_anomaly_state(**args, ctx=self.anomaly_context(fact))
        with self.assertRaises(ResourceNotFound), business_transaction():
            record_usage_anomaly_state(**args, ctx=self.anomaly_context(fact, lab=self.other_lab))
        self.assertFalse(UsageAnomaly.objects.exists())

    def test_anomaly_rejects_future_or_incorrect_overdue_observation(self):
        ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)
        for occurrence, now in (
            (self.end_at, self.start_at),
            (self.end_at + timedelta(minutes=1), self.end_at + timedelta(minutes=2)),
        ):
            with self.subTest(occurrence=occurrence), self.assertRaises(InvalidInput), business_transaction():
                record_usage_anomaly_state(
                    usage_id=self.usage.pk,
                    anomaly_type=UsageAnomaly.Type.OVERDUE,
                    occurred_at=occurrence,
                    ctx=self.anomaly_context(now),
                )
        self.usage.refresh_from_db()
        self.assertIsNone(self.usage.authorization_ended_at)
        self.assertFalse(UsageAnomaly.objects.exists())

    def test_anomaly_requires_active_marker_and_rolls_back_with_caller(self):
        args = {
            "usage_id": self.usage.pk,
            "anomaly_type": UsageAnomaly.Type.OVERDUE,
            "occurred_at": self.end_at,
            "ctx": self.anomaly_context(self.end_at),
        }
        with self.assertRaises(ServiceUnavailable), business_transaction():
            record_usage_anomaly_state(**args)
        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=self.usage)

        with self.assertRaises(StateConflict), business_transaction():
            record_usage_anomaly_state(**args)
            raise StateConflict()
        self.usage.refresh_from_db()
        self.assertIsNone(self.usage.authorization_ended_at)
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertEqual(ActiveUsage.objects.get(usage=self.usage), marker)
