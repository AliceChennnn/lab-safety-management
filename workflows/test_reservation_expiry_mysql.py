from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction

from accounts.models import User
from audit.models import AuditLog
from common.context import system_context
from common.enums import Scope
from common.exceptions import InvalidInput, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint, business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import list_due_reservation_ids
from reservation.validation import SLOT_DURATION, START_GRACE_PERIOD
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from . import reservation_expiry


class ReservationExpiryMySQLTests(BusinessMySQLTestCase):
    start = datetime(2027, 1, 6, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Reservation, ReservationSlot, AuditLog, Notification, ActiveUsage)
        self.owner = User.objects.create_user(username="scheduled-expiry-owner")
        self.lab = Lab.objects.create(name="Local lab", created_by=self.owner)
        self.member = LabMembership.objects.create(user=self.owner, lab=self.lab)
        self.equipment = self.make_equipment(self.lab, "LOCAL")
        self.other_lab = Lab.objects.create(name="Other lab", created_by=self.owner)
        self.other_member = LabMembership.objects.create(user=self.owner, lab=self.other_lab)
        self.other_equipment = self.make_equipment(self.other_lab, "OTHER")

    def make_equipment(self, lab, code):
        category = EquipmentCategory.objects.create(lab=lab, name=code)
        return Equipment.objects.create(lab=lab, category=category, asset_code=code, name=code)

    def reservation_fields(self, status, *, start=None, equipment=None, member=None):
        start = self.start if start is None else start
        equipment = self.equipment if equipment is None else equipment
        member = self.member if member is None else member
        end = start + SLOT_DURATION
        return {
            "membership": member, "equipment": equipment, "start_at": start, "end_at": end,
            "effective_end_at": end, "status": status, "approval_method": "MANUAL",
            "lab_name_snapshot": member.lab.name, "equipment_name_snapshot": equipment.name,
        }

    def reserve(self, status, *, occupy=False, **kwargs):
        row = Reservation.objects.create(**self.reservation_fields(status, **kwargs))
        if occupy:
            ReservationSlot.objects.create(reservation=row, equipment=row.equipment, slot_start=row.start_at)
        return row

    def audit_events(self):
        return AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_type="RESERVATION")

    def notice_events(self):
        return Notification.objects.filter(event_type="RESERVATION_EXPIRED", target_type="RESERVATION")

    def run_at(self, now, *ids):
        with patch.object(reservation_expiry.timezone, "now", return_value=now):
            return reservation_expiry.process_due_reservations(lab_id=self.lab.pk, reservation_ids=ids)

    def assert_no_expiry(self, *rows):
        for row in rows:
            self.assertEqual(Reservation.objects.get(pk=row.pk).status, row.status)
        self.assertFalse(self.audit_events().exists())
        self.assertFalse(self.notice_events().exists())

    def test_candidate_selector_uses_inclusive_deadlines_and_cursor_scope(self):
        pending = self.reserve("PENDING")
        approved = self.reserve("APPROVED")
        self.reserve("IN_USE")
        self.reserve("CANCELLED")
        foreign = self.reserve("PENDING", equipment=self.other_equipment, member=self.other_member)
        mismatched = self.reserve("PENDING", equipment=self.other_equipment)
        self.assertEqual(list_due_reservation_ids(now=self.start - timedelta(microseconds=1)), [])
        self.assertEqual(list_due_reservation_ids(now=self.start, lab_id=self.lab.pk), [pending.pk])
        self.assertEqual(list_due_reservation_ids(now=self.start, limit=1), [pending.pk])
        self.assertEqual(list_due_reservation_ids(now=self.start, after_id=pending.pk), [foreign.pk])
        deadline = self.start + START_GRACE_PERIOD
        self.assertEqual(list_due_reservation_ids(now=deadline - timedelta(microseconds=1)), [pending.pk, foreign.pk])
        self.assertEqual(list_due_reservation_ids(now=deadline, after_id=pending.pk), [approved.pk, foreign.pk])
        self.assert_no_expiry(pending, approved, foreign, mismatched)

    def test_schedule_inputs_are_bounded(self):
        fields = self.reservation_fields("PENDING")
        Reservation.objects.bulk_create([Reservation(**fields) for _ in range(101)])
        expected = list(Reservation.objects.order_by("pk").values_list("pk", flat=True))
        self.assertEqual(list_due_reservation_ids(now=self.start), expected[:100])
        self.assertEqual(list_due_reservation_ids(now=self.start, after_id=expected[99]), expected[100:])
        for extra in ({"after_id": True}, {"after_id": 2**63}, {"limit": 101}, {"limit": 0}, {"lab_id": -1},
                      {"now": self.start.replace(tzinfo=None)}):
            with self.subTest(extra=extra), self.assertRaises(InvalidInput):
                list_due_reservation_ids(**({"now": self.start} | extra))
        for ids in ([True], [2**63], range(1, 2), expected):
            with self.subTest(ids_type=type(ids)), self.assertRaises(InvalidInput):
                reservation_expiry.process_due_reservations(lab_id=self.lab.pk, reservation_ids=ids)

    def test_batch_resolves_each_actual_change_once_and_preserves_real_usage(self):
        pending = self.reserve("PENDING")
        approved = self.reserve("APPROVED", occupy=True)
        running = self.reserve("IN_USE", start=self.start - SLOT_DURATION, occupy=True)
        usage = UsageRecord.objects.create(reservation=running, started_at=running.start_at, start_condition="OK")
        ActiveUsage.objects.create(equipment=running.equipment, usage=usage)
        future = self.reserve("APPROVED", start=self.start + SLOT_DURATION, occupy=True)
        foreign = self.reserve("PENDING", equipment=self.other_equipment, member=self.other_member)

        self.member.status = LabMembership.Status.ENDED
        self.member.active_marker = None
        self.member.ended_at = self.start
        self.member.save(update_fields=["status", "active_marker", "ended_at"])
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        self.lab.status = Lab.Status.ARCHIVED
        self.lab.archived_at = self.start
        self.lab.save(update_fields=["status", "archived_at"])

        now = self.start + START_GRACE_PERIOD
        ids = (approved.pk, pending.pk, future.pk, running.pk, foreign.pk, approved.pk, 2**63 - 1)
        self.assertEqual(list_due_reservation_ids(now=now, lab_id=self.lab.pk), [pending.pk, approved.pk])
        self.assertEqual(self.run_at(now, *ids), [pending.pk, approved.pk])
        self.assertEqual(self.run_at(now, *ids), [])
        for done in (pending, approved):
            current = Reservation.objects.get(pk=done.pk)
            self.assertEqual((current.status, current.updated_at), ("EXPIRED", now))
            event = self.audit_events().get(target_id=done.pk)
            self.assertEqual((event.actor_role, event.actor_id, event.scope, event.lab_id),
                             ("SYSTEM", None, "LAB", self.lab.pk))
            self.assertEqual((event.before_data, event.after_data), ({"status": done.status}, {"status": "EXPIRED"}))
            notice = self.notice_events().get(target_id=done.pk)
            self.assertEqual((notice.recipient_id, notice.event_key, notice.lab_id),
                             (self.owner.pk, f"reservation:{done.pk}:1:expired", self.lab.pk))
        self.assertEqual(set(self.audit_events().values_list("target_id", flat=True)), {pending.pk, approved.pk})
        self.assertEqual(set(self.notice_events().values_list("target_id", flat=True)), {pending.pk, approved.pk})
        for preserved in (running, future, foreign):
            self.assertEqual(Reservation.objects.get(pk=preserved.pk).status, preserved.status)
        self.assertFalse(approved.slots.exists())
        self.assertTrue(future.slots.exists())
        self.assertTrue(running.slots.exists())
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

    def test_trusted_expiry_commits_before_independent_user_refusal(self):
        row = self.reserve("APPROVED", occupy=True)
        now = self.start + START_GRACE_PERIOD
        ctx = system_context(scope=Scope.LAB, lab_id=self.lab.pk, now=now, event_key="manual-workflow")
        with business_transaction(lab_ids=[self.lab.pk]):
            lock_users(user_ids=[self.owner.pk])
            Reservation.objects.select_for_update().get(pk=row.pk)
            ReservationSlot.objects.select_for_update().get(reservation=row)
            self.assertEqual(reservation_expiry.expire_reservations_with_events(ctx=ctx, reservation_ids=[row.pk]),
                             [row.pk])
            with self.assertRaises(StateConflict):
                with business_savepoint():
                    Lab.objects.filter(pk=self.lab.pk).update(description="Unsuccessful user write")
                    raise StateConflict()
        row.refresh_from_db()
        self.lab.refresh_from_db()
        self.assertEqual((row.status, self.lab.description), ("EXPIRED", ""))
        self.assertFalse(row.slots.exists())
        self.assertTrue(self.audit_events().filter(target_id=row.pk).exists())
        self.assertTrue(self.notice_events().filter(target_id=row.pk).exists())

    def test_worker_resamples_after_waiting_for_slot_lock(self):
        row = self.reserve("APPROVED", occupy=True)
        deadline = self.start + START_GRACE_PERIOD
        requested, acquired, deadline_passed = Event(), Event(), Event()
        worker_connections = []

        def clock():
            if deadline_passed.is_set():
                return deadline
            return deadline - timedelta(microseconds=1)

        def connection_id():
            with connection.cursor() as cursor:
                cursor.execute("SELECT CONNECTION_ID()")
                return cursor.fetchone()[0]

        def observe_slot_lock(execute, sql, params, many, context):
            if ReservationSlot._meta.db_table in sql and "FOR UPDATE" in sql:
                requested.set()
                result = execute(sql, params, many, context)
                acquired.set()
                return result
            return execute(sql, params, many, context)

        def process():
            try:
                worker_connections.append(connection_id())
                with connection.execute_wrapper(observe_slot_lock):
                    return reservation_expiry.process_due_reservations(lab_id=self.lab.pk, reservation_ids=[row.pk])
            finally:
                connection.close()

        with patch.object(reservation_expiry.timezone, "now", side_effect=clock), ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                primary = connection_id()
                ReservationSlot.objects.select_for_update().get(reservation=row)
                task = pool.submit(process)
                self.assertTrue(requested.wait(5), "Worker never attempted the reservation slot lock.")
                self.assertNotEqual(primary, worker_connections[0])
                self.assertFalse(acquired.wait(0.2), "Worker obtained the reservation slot lock before release.")
                deadline_passed.set()
            self.assertEqual(task.result(timeout=10), [row.pk])
        self.assertEqual(self.audit_events().get(target_id=row.pk).occurred_at, deadline)
        self.assertFalse(row.slots.exists())

    def test_foreign_candidate_is_excluded_from_reservation_lock_queries(self):
        local = self.reserve("PENDING")
        foreign = Reservation.objects.create(pk=10**9, **self.reservation_fields(
            "PENDING", equipment=self.other_equipment, member=self.other_member,
        ))
        lock_queries = []

        def connection_id():
            with connection.cursor() as cursor:
                cursor.execute("SELECT CONNECTION_ID()")
                return cursor.fetchone()[0]

        def observe_reservation_locks(execute, sql, params, many, context):
            reservation_table = connection.ops.quote_name(Reservation._meta.db_table)
            if f"FROM {reservation_table} " in sql and "FOR UPDATE" in sql:
                lock_queries.append(params)
            return execute(sql, params, many, context)

        def process():
            try:
                worker = connection_id()
                with connection.execute_wrapper(observe_reservation_locks):
                    changed = self.run_at(self.start, foreign.pk, local.pk)
                return worker, changed
            finally:
                connection.close()

        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                primary = connection_id()
                Reservation.objects.select_for_update().get(pk=foreign.pk)
                worker, changed = pool.submit(process).result(timeout=5)
                self.assertNotEqual(primary, worker)
                self.assertEqual(changed, [local.pk])
        self.assertTrue(lock_queries)
        self.assertTrue(all(foreign.pk not in params for params in lock_queries))
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, "PENDING")

    def test_missing_or_misbound_required_event_rolls_back_batch(self):
        first = self.reserve("APPROVED", start=self.start - SLOT_DURATION, occupy=True)
        second = self.reserve("APPROVED", occupy=True)
        now = self.start + START_GRACE_PERIOD
        for service, method, events, wrong_receipt in (
            (reservation_expiry.audit, "record_event", self.audit_events(), False),
            (reservation_expiry.notice, "create_notification", self.notice_events(), True),
        ):
            write = getattr(service, method)

            def invalid_receipt(**kwargs):
                if kwargs["target_id"] != second.pk:
                    return write(**kwargs)
                self.assertTrue(self.audit_events().filter(target_id=first.pk).exists())
                self.assertTrue(self.notice_events().filter(target_id=first.pk).exists())
                return events.get(target_id=first.pk) if wrong_receipt else None

            with self.subTest(method=method), patch.object(service, method, side_effect=invalid_receipt):
                with self.assertRaises(ServiceUnavailable):
                    self.run_at(now, first.pk, second.pk)
            self.assert_no_expiry(first, second)
            self.assertEqual(ReservationSlot.objects.filter(reservation_id__in=[first.pk, second.pk]).count(), 2)

    def test_real_notification_insert_failure_rolls_back_prior_effects(self):
        first = self.reserve("APPROVED", start=self.start - SLOT_DURATION, occupy=True)
        second = self.reserve("APPROVED", occupy=True)
        insert = f"INSERT INTO {connection.ops.quote_name(Notification._meta.db_table)} "
        target_column = connection.ops.quote_name("target_id")

        def reject_second_notice(execute, sql, params, many, context):
            if sql.startswith(insert) and "RESERVATION_EXPIRED" in (params or ()):
                columns = sql[sql.index("(") + 1:sql.index(")")].split(", ")
                offset = columns.index(target_column)
                if params[offset] == second.pk:
                    self.assertTrue(self.notice_events().filter(target_id=first.pk).exists())
                    self.assertTrue(self.audit_events().filter(target_id=second.pk).exists())
                    attempted = list(params)
                    attempted[offset] = 0  # The database requires a positive target ID.
                    return execute(sql, tuple(attempted), many, context)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(reject_second_notice), self.assertRaises(IntegrityError) as raised:
            self.run_at(self.start + START_GRACE_PERIOD, first.pk, second.pk)
        self.assertEqual(raised.exception.args[0], 3819)  # ER_CHECK_CONSTRAINT_VIOLATED.
        self.assert_no_expiry(first, second)
        self.assertEqual(ReservationSlot.objects.filter(reservation_id__in=[first.pk, second.pk]).count(), 2)
