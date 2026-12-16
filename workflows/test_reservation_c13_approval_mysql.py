"""C13 regression cases for concurrent reservation approval and full-interval qualification."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.db import DEFAULT_DB_ALIAS, OperationalError, connection, connections, transaction
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from common.context import RequestContext
from common.exceptions import StateConflict
from common.models import SystemWriteLock
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from workflows import reservation as workflow


class ReservationC13FollowupTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(username="c13-followup-member")
        self.first = User.objects.create_user(username="c13-followup-leader")
        self.second = User.objects.create_user(username="c13-followup-peer")
        self.lab = Lab.objects.create(name="C13 followup", created_by=self.first)
        self.membership = LabMembership.objects.create(user=self.member, lab=self.lab, role="MEMBER")
        LabMembership.objects.create(user=self.first, lab=self.lab, role="LEADER")
        LabMembership.objects.create(user=self.second, lab=self.lab, role="LEADER")
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="C13 followup kit", approval_mode="MANUAL", requires_qualification=False,
        )
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="C13-res-followup", name="Followup kit",
        )
        self.start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        self.end = self.start + timedelta(hours=1)

    def login(self, user):
        password = uuid4().hex
        user.set_password(password)
        user.save(update_fields=("password",))
        authenticated = authenticate_login(
            username=user.username, password=password, expected_type="BUSINESS",
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, authenticated.session_key, uuid4().hex, None)

    def submit(self, request_ctx):
        return workflow.submit_reservation(
            request_ctx=request_ctx, lab_id=self.lab.pk, equipment_id=self.equipment.pk,
            start_at=self.start, end_at=self.end,
        )

    def approve(self, request_ctx, booking_id):
        return workflow.approve_reservation(
            request_ctx=request_ctx, lab_id=self.lab.pk, reservation_id=booking_id,
        )

    def current_qualification(self, *, expires_at):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
        return Qualification.objects.create(
            membership=self.membership, category=self.category, status="ACTIVE", active_marker=1,
            valid_from=timezone.now() - timedelta(minutes=10), expires_at=expires_at,
            granted_by=self.first, trainer="C13 test trainer", training_date=timezone.localdate(),
            training_evidence="C13 fixture", training_version=self.category.training_version,
            category_name_snapshot=self.category.name, lab_name_snapshot=self.lab.name,
        )

    def test_two_real_leader_sessions_compete_for_one_manual_approval(self):
        booking = self.submit(self.login(self.member))
        self.assertEqual(booking.status, "PENDING")
        first_ctx, second_ctx = self.login(self.first), self.login(self.second)
        first_at_audit = Event()
        second_at_write_lock = Event()
        lock_table = connection.ops.quote_name(SystemWriteLock._meta.db_table)
        audit_insert = f"INSERT INTO {connection.ops.quote_name(AuditLog._meta.db_table)} "
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (first_connection_id,) = cursor.fetchone()

        def competing_approval():
            database = connections[DEFAULT_DB_ALIAS]
            try:
                with database.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                if not first_at_audit.wait(timeout=12):
                    raise AssertionError("First approval never reached its success audit.")
                try:
                    with transaction.atomic():
                        SystemWriteLock.objects.select_for_update(nowait=True).get(pk=1)
                except OperationalError as error:
                    lock_probe_code = error.args[0]
                else:
                    raise AssertionError("The first approval did not hold the actual global row lock.")

                def signal_lock_attempt(execute, sql, params, many, context):
                    if lock_table in sql and "FOR UPDATE" in sql:
                        second_at_write_lock.set()
                    return execute(sql, params, many, context)

                with database.execute_wrapper(signal_lock_attempt):
                    try:
                        self.approve(second_ctx, booking.pk)
                    except StateConflict as error:
                        return connection_id, lock_probe_code, error.code
                raise AssertionError("A second real approval unexpectedly succeeded.")
            finally:
                database.close()

        def stage_first_approval(execute, sql, params, many, context):
            if sql.startswith(audit_insert) and "RESERVATION_APPROVED" in (params or ()):
                first_at_audit.set()
                if not second_at_write_lock.wait(timeout=12):
                    raise AssertionError("The competing approval never attempted to lock.")
            return execute(sql, params, many, context)

        with ThreadPoolExecutor(max_workers=1) as worker:
            contender = worker.submit(competing_approval)
            with connection.execute_wrapper(stage_first_approval):
                approved = self.approve(first_ctx, booking.pk)
            second_connection_id, lock_probe_code, rejection = contender.result(timeout=12)

        self.assertNotEqual(first_connection_id, second_connection_id)
        self.assertNotEqual(first_ctx.session_key, second_ctx.session_key)
        self.assertEqual(lock_probe_code, 3572)  # ER_NOWAIT_LOCK_ACQUIRE, MySQL 8.0.
        self.assertEqual(rejection, "STATE_CONFLICT")
        self.assertEqual((approved.status, approved.reviewed_by_id), ("APPROVED", self.first.pk))
        self.assertEqual(booking.slots.count(), 2)
        events = AuditLog.objects.filter(action="RESERVATION_APPROVED", target_type="RESERVATION", target_id=booking.pk)
        event = events.get(result=Result.SUCCESS)
        self.assertEqual((event.actor_id, event.actor_role, event.lab_id), (self.first.pk, "LEADER", self.lab.pk))
        denial = events.get(result=Result.DENIED)
        self.assertEqual((denial.actor_id, denial.reason_code, denial.lab_id), (self.second.pk, "STATE_CONFLICT", None))
        notice = Notification.objects.get(
            event_type="MANUAL_RESERVATION_APPROVED", target_type="RESERVATION", target_id=booking.pk,
        )
        self.assertEqual(
            (notice.recipient_id, notice.lab_id, notice.event_key),
            (self.member.pk, self.lab.pk, f"reservation:{booking.pk}:1:approved"),
        )

    def test_real_manual_approval_rejects_qualification_from_old_training_policy(self):
        qualification = self.current_qualification(expires_at=self.end)
        booking = self.submit(self.login(self.member))
        self.assertEqual(booking.status, "PENDING")
        EquipmentCategory.objects.filter(pk=self.category.pk).update(
            training_version=qualification.training_version + 1, policy_version=self.category.policy_version + 1,
        )
        with self.assertRaises(StateConflict) as raised:
            self.approve(self.login(self.first), booking.pk)
        self.assertIn("资格", raised.exception.safe_message)
        booking.refresh_from_db()
        self.assertEqual(
            (booking.status, booking.reviewed_by_id, booking.reviewed_at),
            ("PENDING", None, None),
        )
        self.assertFalse(booking.slots.exists())
        denial = AuditLog.objects.get(action="RESERVATION_APPROVED", target_id=booking.pk)
        self.assertEqual((denial.result, denial.reason_code, denial.actor_id, denial.lab_id),
                         (Result.DENIED, "STATE_CONFLICT", self.first.pk, None))
        self.assertFalse(Notification.objects.filter(
            event_type="MANUAL_RESERVATION_APPROVED", target_id=booking.pk,
        ).exists())
        self.assertEqual(Notification.objects.filter(
            event_type="MANUAL_RESERVATION_SUBMITTED", target_id=booking.pk,
        ).count(), 2)

    def test_real_submission_requires_qualification_through_the_complete_window(self):
        self.current_qualification(expires_at=self.end - timedelta(microseconds=1))
        with self.assertRaises(StateConflict) as raised:
            self.submit(self.login(self.member))
        self.assertIn("预约时段", raised.exception.safe_message)
        self.assertFalse(Reservation.objects.exists())
        self.assertFalse(ReservationSlot.objects.exists())
        denial = AuditLog.objects.get(action="RESERVATION_SUBMITTED")
        self.assertEqual((denial.result, denial.reason_code, denial.actor_id, denial.lab_id, denial.target_id),
                         (Result.DENIED, "STATE_CONFLICT", self.member.pk, None, None))
        self.assertFalse(Notification.objects.filter(event_type="MANUAL_RESERVATION_SUBMITTED").exists())
