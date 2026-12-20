from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from accounts.models import User
from common.models import SystemWriteLock
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from leave.models import LeaveRequest
from notice.models import Notification
from notice.reminder_sources import reminder_rows
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from . import reminders


WEEK = "QUALIFICATION_EXPIRING_WEEK"
DAY = "QUALIFICATION_EXPIRING_DAY"
START = "RESERVATION_STARTING_SOON"
END = "USAGE_ENDING_SOON"
HALF_HOUR = timedelta(minutes=30)
TICK = timedelta(microseconds=1)


class ProactiveReminderMySQLTests(BusinessMySQLTestCase):
    # Booking boundaries align with the official half-hour grid.
    deadline = datetime(2027, 1, 4, 10, tzinfo=UTC)
    now = deadline - timedelta(minutes=15)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Notification, Qualification, Reservation, UsageRecord, ActiveUsage)
        self.user = User.objects.create_user(username="reminder-subject")
        self.lab = Lab.objects.create(name="Reminder lab", created_by=self.user)
        self.member = LabMembership.objects.create(
            lab=self.lab, user=self.user, joined_at=self.now - timedelta(days=60),
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Exempt", requires_qualification=False)
        self.clock = self.enterContext(patch("django.utils.timezone.now", return_value=self.now))

    def grant(self, name, expires_at):
        category = EquipmentCategory.objects.create(lab=self.lab, name=name, requires_qualification=True)
        return Qualification.objects.create(
            membership=self.member, category=category, granted_by=self.user, expires_at=expires_at,
            valid_from=self.now - timedelta(days=30), granted_at=self.now - timedelta(days=30),
            trainer="Training", training_date=self.now.date() - timedelta(days=30),
            training_evidence="Checked", training_version=category.training_version,
            category_name_snapshot=category.name, lab_name_snapshot=self.lab.name,
        )

    def booking(self, name, *, start=None, status=Reservation.Status.APPROVED, category=None):
        start = self.deadline if start is None else start
        end = start + HALF_HOUR
        device = Equipment.objects.create(lab=self.lab, category=category or self.category, asset_code=name, name=name)
        reservation = Reservation.objects.create(
            equipment=device, membership=self.member, start_at=start, end_at=end, effective_end_at=end,
            status=status, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=device.name,
        )
        if status in (Reservation.Status.APPROVED, Reservation.Status.IN_USE):
            ReservationSlot.objects.create(equipment=device, reservation=reservation, slot_start=start)
        return reservation

    def using(self, name):
        booking = self.booking(name, start=self.deadline - HALF_HOUR, status=Reservation.Status.IN_USE)
        usage = UsageRecord.objects.create(reservation=booking, started_at=booking.start_at, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment_id=booking.equipment_id, usage=usage)
        return usage

    def deliver(self, event, obj):
        return reminders.deliver_reminder(event_type=event, target_id=obj.pk)

    def test_command_without_requests_delivers_pages_once_and_preserves_read_receipts(self):
        week = self.grant("Week", self.now + timedelta(days=6))
        day = self.grant("Tomorrow", self.now + timedelta(hours=12))
        self.grant("Permanent", None)
        bookings = [self.booking(name) for name in ("Meter", "Scale", "Pipette")]
        usage = self.using("Camera")
        call_command("send_business_reminders", batch_size=1, stdout=StringIO())
        expected = [(WEEK, "QUALIFICATION", week.pk), (DAY, "QUALIFICATION", day.pk),
                    (END, "USAGE_RECORD", usage.pk)]
        expected += [(START, "RESERVATION", item.pk) for item in bookings]
        self.assertCountEqual(Notification.objects.values_list("event_type", "target_type", "target_id"), expected)
        self.assertEqual(set(Notification.objects.values_list("recipient_id", "lab_id")), {(self.user.pk, self.lab.pk)})
        Notification.objects.update(read_at=self.now)
        previous = list(Notification.objects.order_by("pk").values_list("pk", "event_key", "read_at", "created_at"))
        call_command("send_business_reminders", batch_size=1, stdout=StringIO())
        self.assertEqual(
            list(Notification.objects.order_by("pk").values_list("pk", "event_key", "read_at", "created_at")), previous,
        )
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertEqual(Reservation.objects.filter(status=Reservation.Status.APPROVED).count(), len(bookings))

    def test_qualification_stages_and_late_first_sweep(self):
        expiry = self.now + timedelta(days=7)
        grant = self.grant("Finite", expiry)
        self.clock.return_value = self.now - TICK
        self.assertFalse(self.deliver(WEEK, grant))
        self.clock.return_value = self.now
        self.assertTrue(self.deliver(WEEK, grant))
        self.assertFalse(self.deliver(DAY, grant))
        self.clock.return_value = expiry - timedelta(days=1)
        self.assertFalse(self.deliver(WEEK, grant))
        self.assertTrue(self.deliver(DAY, grant))
        late = self.grant("First seen in final day", expiry)
        self.assertFalse(self.deliver(WEEK, late))
        self.assertTrue(self.deliver(DAY, late))
        self.clock.return_value = expiry
        self.assertFalse(self.deliver(DAY, self.grant("Expired", expiry)))
        self.assertCountEqual(Notification.objects.filter(target_id=grant.pk).values_list("event_key", flat=True),
                              [f"qualification:{grant.pk}:1:expires_week", f"qualification:{grant.pk}:1:expires_day"])

    def test_reservation_and_usage_thresholds_and_deadline(self):
        booking = self.booking("Booking bound")
        usage = self.using("Usage bound")
        for event, obj, lead in ((START, booking, HALF_HOUR), (END, usage, timedelta(minutes=15))):
            with self.subTest(event=event):
                self.clock.return_value = self.deadline - lead - TICK
                self.assertFalse(self.deliver(event, obj))
                self.clock.return_value = self.deadline - lead
                self.assertTrue(self.deliver(event, obj))
        self.clock.return_value = self.deadline
        self.assertFalse(self.deliver(START, self.booking("Already started")))
        self.assertFalse(self.deliver(END, self.using("Already due")))

    def test_cancelled_pending_and_finished_objects_skip_new_notifications(self):
        self.booking("Pending", status=Reservation.Status.PENDING)
        cancelled = self.booking("Cancelled")
        usage = self.using("Stopped")
        with business_transaction():
            cancelled.slots.all().delete()
            Reservation.objects.filter(pk=cancelled.pk).update(status=Reservation.Status.CANCELLED)
            UsageRecord.objects.filter(pk=usage.pk).update(ended_at=self.now)
            ActiveUsage.objects.filter(usage=usage).delete()
            Reservation.objects.filter(pk=usage.reservation_id).update(status=Reservation.Status.COMPLETED)
        self.assertFalse(self.deliver(START, cancelled))
        self.assertFalse(self.deliver(END, usage))
        self.assertFalse(any(reminders.send_business_reminders().values()))
        self.assertFalse(Notification.objects.exists())

    def test_real_revoke_cancel_and_finish_before_sweep_only_leave_lifecycle_notices(self):
        grant = self.grant("Due tomorrow", self.now + timedelta(hours=12))
        booking = self.booking("Next booking")
        usage = self.using("Finishing early")
        for event, obj in ((DAY, grant), (START, booking), (END, usage)):
            self.assertTrue(reminder_rows(event, now=self.now).filter(pk=obj.pk).exists())

        def login(user):
            password = uuid4().hex
            user.set_password(password)
            user.save(update_fields=["password"])
            browser = Client()
            login_response = browser.post(reverse("accounts:login"), {"username": user.username, "password": password})
            self.assertEqual(login_response.status_code, 302)
            return browser

        leader = User.objects.create_user(username="reminder-leader")
        LabMembership.objects.create(lab=self.lab, user=leader, role=LabMembership.Role.LEADER)
        owner, reviewer = login(self.user), login(leader)
        for browser, route, pk, data in (
            (reviewer, "qualification:revoke", grant.pk, {}),
            (owner, "reservation:cancel", booking.pk, {}),
            (owner, "usage:finish", usage.pk, {"condition": "NORMAL", "confirmed_stopped": "on"}),
        ):
            response = browser.post(reverse(route, args=[self.lab.pk, pk]), data)
            self.assertEqual(response.status_code, 302, route)
        grant.refresh_from_db()
        booking.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual(grant.status, Qualification.Status.REVOKED)
        self.assertEqual(booking.status, Reservation.Status.CANCELLED)
        self.assertIsNotNone(usage.ended_at)
        self.assertTrue(Notification.objects.filter(event_type="QUALIFICATION_REVOKED", target_id=grant.pk).exists())
        call_command("send_business_reminders", stdout=StringIO())
        self.assertFalse(Notification.objects.filter(event_type__in=(DAY, WEEK, START, END)).exists())

    def test_start_reminder_requires_the_booking_to_hold_its_own_opening_slot(self):
        booking = self.booking("Approved without opening slot")
        booking.slots.all().delete()
        other = self.booking("Other booking", start=booking.start_at + HALF_HOUR)
        ReservationSlot.objects.create(reservation=other, equipment=booking.equipment, slot_start=booking.start_at)
        self.assertFalse(self.deliver(START, booking))
        self.assertFalse(Notification.objects.exists())

    def test_unmarked_open_fault_suppresses_start_and_end_reminders(self):
        booking = self.booking("Upcoming")
        usage = self.using("In use")
        for event, obj, device_id in ((START, booking, booking.equipment_id),
                                      (END, usage, usage.reservation.equipment_id)):
            self.assertTrue(reminder_rows(event, now=self.now).filter(pk=obj.pk).exists())
            FaultReport.objects.create(equipment_id=device_id, reporter=self.member,
                                       occurrence_stage=FaultReport.OccurrenceStage.OTHER, description="待核实")
            self.assertFalse(self.deliver(event, obj))
        self.assertFalse(Notification.objects.exists())
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

    def test_closed_booking_switch_alone_does_not_suppress_an_ongoing_end_reminder(self):
        usage = self.using("Closed to new bookings")
        Equipment.objects.filter(pk=usage.reservation.equipment_id).update(booking_open=False)
        self.assertTrue(self.deliver(END, usage))

    def test_effective_member_qualification_and_leave_revalidated_before_sending(self):
        grant = self.grant("Required", self.now + timedelta(hours=3))
        reservation = self.booking("Qualified meter", category=grant.category)
        self.assertTrue(reminder_rows(START, now=self.now).filter(pk=reservation.pk).exists())
        Qualification.objects.filter(pk=grant.pk).update(status=Qualification.Status.REVOKED, active_marker=None)
        self.assertFalse(self.deliver(DAY, grant))
        self.assertFalse(self.deliver(START, reservation))
        exempt = self.booking("Exempt meter")
        LeaveRequest.objects.create(
            membership=self.member, start_at=exempt.start_at, end_at=exempt.end_at, effective_end_at=exempt.end_at,
            reason="Away", status=LeaveRequest.Status.APPROVED, approval_method="MANUAL", lab_name_snapshot=self.lab.name,
        )
        self.assertFalse(self.deliver(START, exempt))
        usage = self.using("Unfinished")
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertFalse(self.deliver(END, usage))
        self.assertFalse(Notification.objects.exists())
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

    def test_loss_of_authorization_and_inconsistent_actual_use_skip_routine_reminder(self):
        stopped_authorization = self.using("Authorization ended")
        UsageRecord.objects.filter(pk=stopped_authorization.pk).update(
            authorization_ended_at=self.now, authorization_end_reason="EQUIPMENT_FAULT",
        )
        missing_marker = self.using("Missing marker")
        ActiveUsage.objects.filter(usage=missing_marker).delete()
        self.assertFalse(self.deliver(END, stopped_authorization))
        self.assertFalse(self.deliver(END, missing_marker))
        self.assertFalse(Notification.objects.exists())
        self.assertTrue(ActiveUsage.objects.filter(usage=stopped_authorization).exists())

    def test_old_membership_does_not_become_eligible_after_rejoin(self):
        grant = self.grant("Old qualification", self.now + timedelta(days=1))
        booking = self.booking("Old reservation")
        usage = self.using("Old usage")
        LabMembership.objects.filter(pk=self.member.pk).update(
            status=LabMembership.Status.ENDED, ended_at=self.now, active_marker=None,
        )
        LabMembership.objects.create(lab=self.lab, user=self.user, joined_at=self.now)
        for event, obj in ((DAY, grant), (START, booking), (END, usage)):
            with self.subTest(event=event):
                self.assertFalse(self.deliver(event, obj))
        self.assertFalse(Notification.objects.exists())

    def test_two_worker_connections_send_only_one_notification(self):
        reservation = self.booking("Parallel")
        ready = Barrier(2, timeout=8)

        def worker():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    connection_id = cursor.fetchone()[0]
                ready.wait()
                return connection_id, self.deliver(START, reservation)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(worker) for _ in range(2)]
            results = [task.result(timeout=12) for task in tasks]
        self.assertEqual(len({identifier for identifier, _ in results}), 2)
        self.assertCountEqual([delivered for _, delivered in results], [False, True])
        self.assertEqual(Notification.objects.get().event_key, f"reservation:{reservation.pk}:1:starting_soon")

    def test_candidate_cancelled_while_waiting_for_business_lock_is_not_sent(self):
        booking = self.booking("Lock race")
        requested = Event()

        def signal_business_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and SystemWriteLock._meta.db_table in sql:
                requested.set()
            return execute(sql, params, many, context)

        def process():
            try:
                with connection.execute_wrapper(signal_business_lock):
                    return reminders.send_business_reminders(batch_size=1)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with business_transaction():
                task = pool.submit(process)
                self.assertTrue(requested.wait(8), "Scheduled worker did not acquire a candidate for processing")
                Reservation.objects.filter(pk=booking.pk).update(status=Reservation.Status.CANCELLED)
                booking.slots.all().delete()
            self.assertFalse(any(task.result(timeout=12).values()))
        self.assertFalse(Notification.objects.exists())

    def test_start_deadline_passed_while_waiting_for_recipient_lock_is_not_sent(self):
        booking = self.booking("Time boundary")
        requested = Event()

        def signal_recipient_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and User._meta.db_table in sql:
                requested.set()
            return execute(sql, params, many, context)

        def process():
            try:
                with connection.execute_wrapper(signal_recipient_lock):
                    return self.deliver(START, booking)
            finally:
                connection.close()

        # Authentication also locks the recipient row independently of the global business lock.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                User.objects.select_for_update().get(pk=self.user.pk)
                task = pool.submit(process)
                self.assertTrue(requested.wait(8), "Scheduled worker did not attempt the recipient lock")
                self.clock.return_value = booking.start_at
            self.assertFalse(task.result(timeout=12))
        self.assertFalse(Notification.objects.exists())

    def test_failure_after_inbox_insert_rolls_back_and_next_run_sends_once(self):
        grant = self.grant("Retry", self.now + timedelta(days=2))
        prefix = f"INSERT INTO {connection.ops.quote_name(Notification._meta.db_table)} "

        def fail_after_insert(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith(prefix):
                raise RuntimeError("injected reminder failure")
            return result

        with connection.execute_wrapper(fail_after_insert), self.assertRaisesRegex(RuntimeError, "injected reminder"):
            self.deliver(WEEK, grant)
        self.assertFalse(Notification.objects.exists())
        self.assertTrue(self.deliver(WEEK, grant))
        self.assertFalse(self.deliver(WEEK, grant))
        self.assertEqual(Notification.objects.get().target_id, grant.pk)
