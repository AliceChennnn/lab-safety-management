"""Temporary C13 integration tests for authenticated RES with the B audit contract."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from django.db import IntegrityError, connection
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from common.context import RequestContext
from common.exceptions import AccessDenied, ResourceNotFound
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from workflows import reservation as workflow


class ReservationC13AuditTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Reservation, ReservationSlot, AuditLog, Notification)
        self.member = User.objects.create_user(username="c13-res-member")
        self.leader = User.objects.create_user(username="c13-res-leader")
        self.peer = User.objects.create_user(username="c13-res-peer")
        self.foreign = User.objects.create_user(username="c13-res-foreign")
        self.lab = Lab.objects.create(name="C13 optics", created_by=self.leader)
        self.foreign_lab = Lab.objects.create(name="C13 foreign", created_by=self.foreign)
        for user, lab, role in (
            (self.member, self.lab, "MEMBER"),
            (self.leader, self.lab, "LEADER"),
            (self.peer, self.lab, "LEADER"),
            (self.foreign, self.foreign_lab, "LEADER"),
        ):
            LabMembership.objects.create(user=user, lab=lab, role=role)

        self.auto = self.make_equipment("C13-res-auto", "AUTO")
        self.manual = self.make_equipment("C13-res-manual", "MANUAL")
        self.start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        self.end = self.start + timedelta(hours=1)

    def make_equipment(self, name, mode):
        category = EquipmentCategory.objects.create(
            lab=self.lab, name=name, approval_mode=mode, requires_qualification=False,
        )
        return Equipment.objects.create(lab=self.lab, category=category, asset_code=name, name=name)

    def login(self, user):
        password = uuid4().hex
        user.set_password(password)
        user.save(update_fields=("password",))
        session = authenticate_login(
            username=user.username, password=password, expected_type="BUSINESS",
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, session.session_key, uuid4().hex, None)

    def create_reservation(self, request_ctx, equipment):
        return workflow.submit_reservation(
            request_ctx=request_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk,
            start_at=self.start, end_at=self.end,
        )

    def assert_audit(self, reservation, action, actor, role, before, after, *, reason=""):
        event = AuditLog.objects.get(action=action, target_type="RESERVATION", target_id=reservation.pk)
        self.assertEqual(
            (event.result, event.scope, event.lab_id, event.actor_id, event.actor_role, event.reason_code),
            (Result.SUCCESS, "LAB", self.lab.pk, actor.pk, role, reason),
        )
        self.assertEqual((event.before_data, event.after_data), (before, after))

    def assert_notice(self, reservation, event, purpose, recipients):
        rows = list(Notification.objects.filter(
            event_type=event, target_type="RESERVATION", target_id=reservation.pk,
        ).order_by("recipient_id"))
        self.assertEqual([row.recipient_id for row in rows], sorted(user.pk for user in recipients))
        for row in rows:
            self.assertEqual((row.lab_id, row.event_key), (self.lab.pk, f"reservation:{reservation.pk}:1:{purpose}"))
        return rows

    @contextmanager
    def fail_insert(self, model, operation, observe):
        """Interrupt the real SQL insert after observing preceding database writes."""
        sql_prefix = f"INSERT INTO {connection.ops.quote_name(model._meta.db_table)} "
        seen = []

        def interrupt(execute, sql, params, many, context):
            if (sql.startswith(sql_prefix) and operation in (params or ())
                    and (model is not AuditLog or Result.SUCCESS in (params or ()))):
                seen.append(observe())
                raise IntegrityError(3819, "Injected C13 insert failure")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(interrupt):
            yield seen

    def test_auto_submission_persists_slots_and_real_audit_without_review_notice(self):
        request_ctx = self.login(self.member)
        booking = self.create_reservation(request_ctx, self.auto)
        self.assertEqual((booking.status, booking.approval_method), ("APPROVED", "AUTO"))
        self.assertEqual(
            list(booking.slots.order_by("slot_start").values_list("slot_start", flat=True)),
            [self.start, self.start + timedelta(minutes=30)],
        )
        self.assert_audit(
            booking, "RESERVATION_SUBMITTED", self.member, "MEMBER", None,
            {"status": "APPROVED", "approval_method": "AUTO"},
        )
        self.assertFalse(Notification.objects.filter(target_type="RESERVATION", target_id=booking.pk).exists())

    def test_manual_cross_approval_uses_peer_and_actual_reservation_scope(self):
        leader_ctx = self.login(self.leader)
        booking = self.create_reservation(leader_ctx, self.manual)
        self.assertEqual((booking.status, booking.approval_method), ("PENDING", "MANUAL"))
        self.assertFalse(booking.slots.exists())
        self.assert_audit(
            booking, "RESERVATION_SUBMITTED", self.leader, "LEADER", None,
            {"status": "PENDING", "approval_method": "MANUAL"},
        )
        self.assert_notice(booking, "MANUAL_RESERVATION_SUBMITTED", "submitted", [self.peer])

        with self.assertRaises(AccessDenied):
            workflow.approve_reservation(
                request_ctx=replace(leader_ctx, request_id=uuid4().hex),
                lab_id=self.lab.pk, reservation_id=booking.pk,
            )
        with self.assertRaises(ResourceNotFound):
            workflow.approve_reservation(
                request_ctx=self.login(self.foreign), lab_id=self.foreign_lab.pk, reservation_id=booking.pk,
            )
        booking.refresh_from_db()
        self.assertEqual(booking.status, "PENDING")
        self.assertFalse(booking.slots.exists())

        EquipmentCategory.objects.filter(pk=self.manual.category_id).update(approval_mode="AUTO")
        approved = workflow.approve_reservation(
            request_ctx=self.login(self.peer), lab_id=self.lab.pk, reservation_id=booking.pk,
        )
        self.assertEqual(
            (approved.status, approved.approval_method, approved.reviewed_by_id),
            ("APPROVED", "MANUAL", self.peer.pk),
        )
        self.assertEqual(approved.slots.count(), 2)
        self.assert_audit(
            approved, "RESERVATION_APPROVED", self.peer, "LEADER", {"status": "PENDING"}, {"status": "APPROVED"},
        )
        self.assert_notice(approved, "MANUAL_RESERVATION_APPROVED", "approved", [self.leader])

    def test_manual_rejection_keeps_private_reason_out_of_real_audit_and_notice(self):
        booking = self.create_reservation(self.login(self.member), self.manual)
        self.assert_notice(booking, "MANUAL_RESERVATION_SUBMITTED", "submitted", [self.leader, self.peer])
        reason = "Private C13 review explanation"
        rejected = workflow.reject_reservation(
            request_ctx=self.login(self.leader), lab_id=self.lab.pk, reservation_id=booking.pk, reason=reason,
        )
        self.assertEqual((rejected.status, rejected.review_reason), ("REJECTED", reason))
        self.assertFalse(rejected.slots.exists())
        self.assert_audit(
            rejected, "RESERVATION_REJECTED", self.leader, "LEADER", {"status": "PENDING"}, {"status": "REJECTED"},
        )
        row, = self.assert_notice(rejected, "MANUAL_RESERVATION_REJECTED", "rejected", [self.member])
        event = AuditLog.objects.get(action="RESERVATION_REJECTED", target_id=booking.pk)
        self.assertNotIn(reason, f"{row.title} {row.content} {event.detail}")

    def test_owner_and_leader_cancel_release_slots_with_distinct_real_reasons(self):
        member_ctx = self.login(self.member)
        owned = self.create_reservation(member_ctx, self.auto)
        cancelled = workflow.cancel_reservation(
            request_ctx=replace(member_ctx, request_id=uuid4().hex), lab_id=self.lab.pk, reservation_id=owned.pk,
        )
        self.assertEqual((cancelled.status, cancelled.cancel_reason, cancelled.cancelled_by_id),
                         ("CANCELLED", "OWNER_CANCELLED", self.member.pk))
        self.assertFalse(cancelled.slots.exists())
        self.assert_audit(
            cancelled, "RESERVATION_CANCELLED", self.member, "MEMBER",
            {"status": "APPROVED"}, {"status": "CANCELLED"}, reason="OWNER_CANCELLED",
        )
        self.assert_notice(cancelled, "RESERVATION_CANCELLED", "cancelled", [])

        # The exact released slots can be assigned again on the same equipment.
        managed = self.create_reservation(replace(member_ctx, request_id=uuid4().hex), self.auto)
        self.assertEqual(managed.slots.count(), 2)
        note = "Private C13 cancellation explanation"
        cancelled = workflow.cancel_reservation(
            request_ctx=self.login(self.leader), lab_id=self.lab.pk, reservation_id=managed.pk, reason=note,
        )
        self.assertEqual((cancelled.status, cancelled.cancel_reason, cancelled.cancelled_by_id,
                          cancelled.cancellation_note),
                         ("CANCELLED", "LEADER_CANCELLED", self.leader.pk, note))
        self.assertFalse(cancelled.slots.exists())
        self.assert_audit(
            cancelled, "RESERVATION_CANCELLED", self.leader, "LEADER",
            {"status": "APPROVED"}, {"status": "CANCELLED"}, reason="LEADER_CANCELLED",
        )
        row, = self.assert_notice(cancelled, "RESERVATION_CANCELLED", "cancelled", [self.member])
        self.assertNotIn(note, f"{row.title} {row.content}")

    def test_failed_real_audit_insert_rolls_back_auto_reservation_and_allocated_slots(self):
        request_ctx = self.login(self.member)

        def observe():
            return (
                Reservation.objects.filter(equipment=self.auto, status="APPROVED").count(),
                ReservationSlot.objects.filter(equipment=self.auto).count(),
            )

        with self.fail_insert(AuditLog, "RESERVATION_SUBMITTED", observe) as seen:
            with self.assertRaisesRegex(IntegrityError, "Injected C13 insert failure"):
                self.create_reservation(request_ctx, self.auto)
        self.assertEqual(seen, [(1, 2)])
        self.assertFalse(Reservation.objects.filter(equipment=self.auto).exists())
        self.assertFalse(ReservationSlot.objects.filter(equipment=self.auto).exists())
        failure = AuditLog.objects.get(action="RESERVATION_SUBMITTED", request_id=request_ctx.request_id)
        self.assertEqual((failure.result, failure.reason_code, failure.actor_id, failure.lab_id, failure.target_id),
                         (Result.FAILED, "SERVICE_UNAVAILABLE", self.member.pk, None, None))
        self.assertFalse(Notification.objects.filter(target_type="RESERVATION").exists())

    def test_failed_required_notice_rolls_back_actual_approval_slots_and_success_audit(self):
        pending = self.create_reservation(self.login(self.member), self.manual)
        reviewer = self.login(self.leader)

        def observe():
            status = Reservation.objects.values_list("status", flat=True).get(pk=pending.pk)
            audit = AuditLog.objects.filter(
                action="RESERVATION_APPROVED", target_type="RESERVATION", target_id=pending.pk,
            ).count()
            return status, pending.slots.count(), audit

        with self.fail_insert(Notification, "MANUAL_RESERVATION_APPROVED", observe) as seen:
            with self.assertRaisesRegex(IntegrityError, "Injected C13 insert failure"):
                workflow.approve_reservation(request_ctx=reviewer, lab_id=self.lab.pk, reservation_id=pending.pk)
        self.assertEqual(seen, [("APPROVED", 2, 1)])
        pending.refresh_from_db()
        self.assertEqual((pending.status, pending.reviewed_by_id, pending.reviewed_at), ("PENDING", None, None))
        self.assertFalse(pending.slots.exists())
        failure = AuditLog.objects.get(action="RESERVATION_APPROVED", request_id=reviewer.request_id)
        self.assertEqual((failure.result, failure.reason_code, failure.actor_id, failure.lab_id, failure.target_id),
                         (Result.FAILED, "SERVICE_UNAVAILABLE", self.leader.pk, None, pending.pk))
        self.assert_notice(pending, "MANUAL_RESERVATION_SUBMITTED", "submitted", [self.leader, self.peer])
        self.assert_notice(pending, "MANUAL_RESERVATION_APPROVED", "approved", [])
