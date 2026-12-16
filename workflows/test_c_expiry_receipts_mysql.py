from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, connection
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from common.context import RequestContext
from common.exceptions import ServiceUnavailable, StateConflict
from common.transactions import business_savepoint
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase

from . import c_context


class ExpiryReceiptMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Reservation, ReservationSlot, AuditLog, Notification)
        password = uuid4().hex
        leader = User.objects.create_user(username="expiry-receipt-leader", password=password)
        session = authenticate_login(
            username=leader.username, password=password, expected_type="BUSINESS",
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        self.request_ctx = RequestContext(leader.pk, session.session_key, uuid4().hex, None)
        self.lab = Lab.objects.create(name="Expiry lab", description="Original description", created_by=leader)
        LabMembership.objects.create(user=leader, lab=self.lab, role="LEADER")
        category = EquipmentCategory.objects.create(lab=self.lab, name="Instruments")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=category, name="Scope", asset_code="expiry-receipt-device",
        )
        start = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
        self.first = self.make_booking("first", start)
        self.second = self.make_booking("second", start + timedelta(hours=1))

    def make_booking(self, suffix, start):
        user = User.objects.create_user(username=f"expiry-receipt-{suffix}")
        membership = LabMembership.objects.create(user=user, lab=self.lab)
        end = start + timedelta(hours=1)
        booking = Reservation.objects.create(
            membership=membership, equipment=self.equipment, start_at=start, end_at=end,
            effective_end_at=end, status="APPROVED", approval_method="AUTO",
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )
        for slot_start in (start, start + timedelta(minutes=30)):
            ReservationSlot.objects.create(
                reservation=booking, equipment=self.equipment, slot_start=slot_start,
            )
        return booking

    def run_expiry(self, *, reject_later=False):
        ids = (self.first.pk, self.second.pk)
        plan = c_context.LockPlan(
            user_ids=(self.first.membership.user_id, self.second.membership.user_id),
            equipment_ids=(self.equipment.pk,), reservation_ids=ids,
        )
        with c_context.lab_operation(request_ctx=self.request_ctx, lab_id=self.lab.pk, plan=lambda _actor: plan) as ctx:
            Lab.objects.filter(pk=self.lab.pk).update(description="Earlier transaction effect")
            result = c_context.expire_in_scope(ctx=ctx, reservation_ids=ids)
            if reject_later:
                with business_savepoint():
                    raise StateConflict()
            return result

    def expiry_audits(self):
        return AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_type="RESERVATION")

    def expiry_notifications(self):
        return Notification.objects.filter(event_type="RESERVATION_EXPIRED", target_type="RESERVATION")

    def assert_expiry_rolled_back(self):
        for booking in (self.first, self.second):
            booking.refresh_from_db()
            self.assertEqual(booking.status, "APPROVED")
            self.assertEqual(booking.slots.count(), 2)
        self.assertFalse(self.expiry_audits().exists())
        self.assertFalse(self.expiry_notifications().exists())
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.description, "Original description")

    def assert_first_expiry_effects_in_transaction(self):
        self.assertTrue(self.expiry_audits().filter(target_id=self.first.pk).exists())
        self.assertTrue(self.expiry_notifications().filter(target_id=self.first.pk).exists())
        self.assertFalse(ReservationSlot.objects.filter(equipment=self.equipment).exists())
        self.assertEqual(
            Lab.objects.values_list("description", flat=True).get(pk=self.lab.pk), "Earlier transaction effect",
        )

    def test_real_receipts_commit_expiry_before_user_savepoint_refusal(self):
        with self.assertRaises(StateConflict):
            self.run_expiry(reject_later=True)
        for booking in (self.first, self.second):
            booking.refresh_from_db()
            self.assertEqual(booking.status, "EXPIRED")
            self.assertFalse(booking.slots.exists())
            audit = self.expiry_audits().get(target_id=booking.pk)
            self.assertEqual((audit.actor_role, audit.actor_id, audit.scope, audit.lab_id),
                             ("SYSTEM", None, "LAB", self.lab.pk))
            self.assertEqual((audit.before_data, audit.after_data),
                             ({"status": "APPROVED"}, {"status": "EXPIRED"}))
            notice = self.expiry_notifications().get(target_id=booking.pk)
            self.assertEqual((notice.recipient_id, notice.event_key, notice.lab_id),
                             (booking.membership.user_id, f"reservation:{booking.pk}:1:expired", self.lab.pk))

    def test_missing_or_misbound_audit_receipt_rolls_back_batch_and_earlier_writes(self):
        write = c_context.record_event
        for wrong_target in (False, True):
            with self.subTest(wrong_target=wrong_target):
                def audit(**fields):
                    if fields["target_id"] == self.second.pk:
                        self.assert_first_expiry_effects_in_transaction()
                        if wrong_target:
                            return self.expiry_audits().get(target_id=self.first.pk)
                        return None
                    return write(**fields)

                with patch.object(c_context, "record_event", side_effect=audit), self.assertRaises(ServiceUnavailable):
                    self.run_expiry()
                self.assert_expiry_rolled_back()

    def test_missing_or_misbound_notice_receipt_rolls_back_batch_and_earlier_writes(self):
        write = c_context.create_notification
        for wrong_recipient in (False, True):
            with self.subTest(wrong_recipient=wrong_recipient):
                def notice(**fields):
                    if fields["target_id"] == self.second.pk:
                        self.assert_first_expiry_effects_in_transaction()
                        self.assertTrue(self.expiry_audits().filter(target_id=self.second.pk).exists())
                        if wrong_recipient:
                            result = write(**fields)
                            result.recipient_id = self.first.membership.user_id
                            return result
                        return None
                    return write(**fields)

                with patch.object(c_context, "create_notification", side_effect=notice), self.assertRaises(ServiceUnavailable):
                    self.run_expiry()
                self.assert_expiry_rolled_back()

    def test_database_rejecting_required_audit_or_notice_insert_rolls_back_outer_transaction(self):
        target_column = connection.ops.quote_name("target_id")
        for model in (AuditLog, Notification):
            with self.subTest(table=model._meta.db_table):
                prefix = f"INSERT INTO {connection.ops.quote_name(model._meta.db_table)} "

                def invalid_target(execute, sql, params, many, context):
                    if sql.startswith(prefix) and "RESERVATION_EXPIRED" in (params or ()):
                        columns = sql[sql.index("(") + 1:sql.index(")")].split(", ")
                        offset = columns.index(target_column)
                        if params[offset] == self.second.pk:
                            self.assert_first_expiry_effects_in_transaction()
                            values = list(params)
                            values[offset] = 0  # The real CHECK requires a positive target ID.
                            return execute(sql, tuple(values), many, context)
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(invalid_target), self.assertRaises(IntegrityError) as raised:
                    self.run_expiry()
                self.assertEqual(raised.exception.args[0], 3819)  # ER_CHECK_CONSTRAINT_VIOLATED.
                self.assert_expiry_rolled_back()
