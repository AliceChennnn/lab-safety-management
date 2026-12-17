from datetime import UTC, datetime, timedelta, timezone

from django.db import connection, transaction
from django.db.transaction import TransactionManagementError

from accounts.models import User
from audit.models import AuditLog
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_savepoint, business_transaction
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice.models import Notification
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .selectors import list_unstarted_reservation_details, list_unstarted_reservation_ids
from .services import cancel_unstarted_reservations, expire_reservations
from .validation import SLOT_DURATION, START_GRACE_PERIOD


class ReservationLifecycleMySQLTests(BusinessMySQLTestCase):
    start = datetime(2027, 1, 6, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Reservation, ReservationSlot, ActiveUsage)
        self.owner = User.objects.create_user(username="lifecycle-owner")
        self.leader = User.objects.create_user(username="lifecycle-leader")
        self.lab = Lab.objects.create(name="Optics", created_by=self.leader)
        self.membership = LabMembership.objects.create(user=self.owner, lab=self.lab)
        self.leadership = LabMembership.objects.create(
            user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.equipment = self.create_equipment(self.lab, "L-01")
        self.second_equipment = self.create_equipment(self.lab, "L-02")
        self.other_lab = Lab.objects.create(name="Remote", created_by=self.owner)
        self.other_membership = LabMembership.objects.create(user=self.owner, lab=self.other_lab)
        self.other_equipment = self.create_equipment(self.other_lab, "R-01")

    def create_equipment(self, lab, asset_code):
        category = EquipmentCategory.objects.create(lab=lab, name=asset_code)
        return Equipment.objects.create(lab=lab, category=category, asset_code=asset_code, name=asset_code)

    def reserve(self, status, *, start_at=None, equipment=None, membership=None):
        start = self.start if start_at is None else start_at
        device = self.equipment if equipment is None else equipment
        member = self.membership if membership is None else membership
        return Reservation.objects.create(
            membership=member, equipment=device, status=status, start_at=start,
            end_at=start + SLOT_DURATION, effective_end_at=start + SLOT_DURATION,
            approval_method=Reservation.ApprovalMethod.MANUAL,
            lab_name_snapshot=member.lab.name, equipment_name_snapshot=device.name,
        )

    def add_slot(self, reservation, *, equipment=None):
        device = reservation.equipment if equipment is None else equipment
        return ReservationSlot.objects.create(
            reservation=reservation, equipment=device, slot_start=reservation.start_at,
        )

    def human(self, now, *, membership=None, role=ActorRole.LEADER):
        actor = self.leadership if membership is None else membership
        return OperationContext(
            actor_id=actor.user_id, actor_role=role, scope=Scope.LAB, lab_id=actor.lab_id, now=now,
            request_id="lifecycle-review", event_key="reservation:1:1:cancelled", source_ip=None,
        )

    def system(self, now):
        return system_context(
            scope=Scope.LAB, lab_id=self.lab.pk, now=now, event_key="reservation:1:1:expired",
        )

    def assert_status(self, reservation, status):
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, status)

    def test_selector_filters_by_scope_status_and_original_half_open_interval(self):
        status = Reservation.Status
        begin = self.start
        end = begin + SLOT_DURATION
        later = self.reserve(status.PENDING, start_at=end)
        pending = self.reserve(status.PENDING)
        approved = self.reserve(status.APPROVED, equipment=self.second_equipment)
        self.reserve(status.APPROVED, start_at=begin - SLOT_DURATION)
        self.reserve(status.PENDING, membership=self.leadership)
        self.reserve(status.IN_USE)
        self.reserve(status.CANCELLED)
        self.reserve(status.APPROVED, equipment=self.other_equipment, membership=self.other_membership)

        offset = timezone(timedelta(hours=8))
        result = list_unstarted_reservation_ids(
            lab_id=self.lab.pk, membership_id=self.membership.pk,
            start_at=begin.astimezone(offset), end_at=end.astimezone(offset),
        )
        self.assertEqual(result, [pending.pk, approved.pk])
        self.assertEqual(
            list_unstarted_reservation_ids(
                lab_id=self.lab.pk, membership_id=self.membership.pk, equipment_id=self.equipment.pk,
                start_at=begin, end_at=end,
            ),
            [pending.pk],
        )
        self.assertEqual(
            list_unstarted_reservation_ids(lab_id=self.lab.pk, membership_id=self.other_membership.pk), [],
        )
        # A lookup includes persisted unstarted states, leaving time-based expiry to the workflow.
        past = datetime(2000, 1, 6, 9, tzinfo=UTC)
        due_pending = self.reserve(status.PENDING, start_at=past)
        due_approved = self.reserve(status.APPROVED, start_at=past, equipment=self.second_equipment)
        self.assertEqual(
            list_unstarted_reservation_ids(lab_id=self.lab.pk, start_at=past, end_at=past + SLOT_DURATION),
            [due_pending.pk, due_approved.pk],
        )
        self.assert_status(pending, status.PENDING)
        self.assert_status(approved, status.APPROVED)
        self.assert_status(later, status.PENDING)

    def test_detail_selector_returns_original_interval_for_current_category_and_cursor(self):
        first = self.reserve(Reservation.Status.APPROVED)
        second = self.reserve(Reservation.Status.PENDING)
        self.reserve(Reservation.Status.IN_USE)
        self.reserve(Reservation.Status.APPROVED, equipment=self.other_equipment, membership=self.other_membership)

        filters = {
            "lab_id": self.lab.pk, "membership_id": self.membership.pk, "category_id": self.equipment.category_id,
        }
        self.assertEqual(list_unstarted_reservation_details(**filters, limit=1), [{
            "id": first.pk, "membership_id": self.membership.pk, "equipment_id": self.equipment.pk,
            "start_at": first.start_at, "end_at": first.end_at, "status": Reservation.Status.APPROVED,
        }])
        self.assertEqual(
            [row["id"] for row in list_unstarted_reservation_details(**filters, after_id=first.pk)], [second.pk],
        )
        with self.assertRaises(InvalidInput):
            list_unstarted_reservation_details(**filters, limit=101)

    def test_account_disable_cancellation_binds_admin_laboratory_and_exact_disabled_owner(self):
        admin = User.objects.create_user(username="cancel-admin", account_type=User.AccountType.ADMIN)
        row = self.reserve(Reservation.Status.APPROVED)
        slot = self.add_slot(row)
        unrelated = self.reserve(Reservation.Status.PENDING, membership=self.leadership)
        foreign = self.reserve(Reservation.Status.PENDING, equipment=self.other_equipment, membership=self.other_membership)
        ctx = OperationContext(
            actor_id=admin.pk, actor_role=ActorRole.PLATFORM_ADMIN, scope=Scope.LAB, lab_id=self.lab.pk,
            now=self.start - timedelta(minutes=5), request_id="disable-res", event_key="disable-res", source_ip=None,
        )
        with business_transaction():
            opts = {"ctx": ctx, "reason_code": "ACCOUNT_DISABLED", "affected_user_id": self.owner.pk}
            with self.assertRaises(ResourceNotFound):
                cancel_unstarted_reservations(reservation_ids=[row.pk], **opts)
            User.objects.filter(pk=self.owner.pk).update(is_active=False)
            with self.assertRaises(AccessDenied):
                cancel_unstarted_reservations(reservation_ids=[row.pk], **(opts | {"ctx": self.human(ctx.now)}))
            for wrong in (unrelated, foreign):
                with self.assertRaises(ResourceNotFound):
                    cancel_unstarted_reservations(reservation_ids=[row.pk, wrong.pk], **opts)
            self.assertTrue(ReservationSlot.objects.filter(pk=slot.pk).exists())
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=[row.pk], **opts), [row.pk])
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=[row.pk], **opts), [])
        row.refresh_from_db()
        self.assertEqual((row.status, row.cancel_reason, row.cancelled_by_id),
                         ("CANCELLED", "ACCOUNT_DISABLED", admin.pk))
        self.assertFalse(ReservationSlot.objects.filter(pk=slot.pk).exists())
        self.assert_status(unrelated, Reservation.Status.PENDING)
        self.assert_status(foreign, Reservation.Status.PENDING)

    def test_selector_validates_ids_and_interval_pair(self):
        for overrides in (
            {"lab_id": True}, {"membership_id": 0}, {"equipment_id": 2**63},
            {"start_at": self.start}, {"end_at": self.start},
            {"start_at": self.start, "end_at": self.start},
            {"start_at": self.start, "end_at": self.start - SLOT_DURATION},
            {"start_at": self.start.replace(tzinfo=None), "end_at": self.start + SLOT_DURATION},
        ):
            kwargs = {"lab_id": self.lab.pk, **overrides}
            with self.subTest(overrides=overrides), self.assertRaises(InvalidInput):
                list_unstarted_reservation_ids(**kwargs)

    def test_cancel_returns_actual_changes_and_preserves_active_occupation(self):
        status = Reservation.Status
        pending = self.reserve(status.PENDING)
        approved = self.reserve(status.APPROVED, equipment=self.second_equipment)
        slot = self.add_slot(approved)
        running = self.reserve(status.IN_USE, start_at=self.start - SLOT_DURATION)
        running_slot = self.add_slot(running)
        usage = UsageRecord.objects.create(
            reservation=running, started_at=running.start_at, start_condition="OK",
        )
        marker = ActiveUsage.objects.create(equipment=running.equipment, usage=usage)
        ctx = self.human(self.start - timedelta(minutes=5))

        with business_transaction():
            kwargs = {
                "reservation_ids": [approved.pk, running.pk, pending.pk, approved.pk],
                "reason_code": "LEAVE_APPROVED", "ctx": ctx,
            }
            self.assertCountEqual(cancel_unstarted_reservations(**kwargs), [pending.pk, approved.pk])
            self.assertEqual(cancel_unstarted_reservations(**kwargs), [])

        for reservation in (pending, approved):
            self.assert_status(reservation, status.CANCELLED)
            self.assertEqual(reservation.cancelled_by_id, self.leader.pk)
            self.assertEqual(reservation.cancelled_at, ctx.now)
            self.assertEqual(reservation.cancel_reason, "LEAVE_APPROVED")
        self.assertFalse(ReservationSlot.objects.filter(pk=slot.pk).exists())
        self.assert_status(running, status.IN_USE)
        self.assertTrue(ReservationSlot.objects.filter(pk=running_slot.pk).exists())
        self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
        usage.refresh_from_db()
        self.assertIsNone(usage.ended_at)
        self.assertIsNone(usage.authorization_ended_at)
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_qualification_and_policy_cancellation_revalidate_the_local_leader(self):
        ctx = self.human(self.start - timedelta(minutes=5))
        claimed_leader = self.human(ctx.now, membership=self.membership, role=ActorRole.LEADER)
        for reason in ("QUALIFICATION_REVOKED", "QUALIFICATION_LOST", "POLICY_CHANGED"):
            with self.subTest(reason=reason), business_transaction():
                row = self.reserve(Reservation.Status.APPROVED)
                slot = self.add_slot(row)
                with self.assertRaises(AccessDenied):
                    cancel_unstarted_reservations(reservation_ids=[row.pk], reason_code=reason, ctx=claimed_leader)
                self.assertTrue(ReservationSlot.objects.filter(pk=slot.pk).exists())
                self.assertEqual(cancel_unstarted_reservations(
                    reservation_ids=[row.pk], reason_code=reason, ctx=ctx,
                ), [row.pk])
                row.refresh_from_db()
                self.assertEqual((row.status, row.cancel_reason, row.cancelled_by_id),
                                 ("CANCELLED", reason, self.leader.pk))
                self.assertFalse(ReservationSlot.objects.filter(pk=slot.pk).exists())

    def test_qualification_loss_cancellation_rejects_mixed_scope_and_preserves_usage(self):
        status = Reservation.Status
        pending = self.reserve(status.PENDING)
        booking = self.reserve(status.APPROVED, equipment=self.second_equipment)
        self.add_slot(booking)
        running = self.reserve(status.IN_USE, start_at=self.start - SLOT_DURATION)
        self.add_slot(running)
        usage = UsageRecord.objects.create(reservation=running, started_at=running.start_at, start_condition="OK")
        marker = ActiveUsage.objects.create(equipment=running.equipment, usage=usage)
        foreign_member = self.reserve(status.PENDING, membership=self.other_membership)
        foreign_equipment = self.reserve(status.PENDING, equipment=self.other_equipment)
        wrong_category = Equipment.objects.create(
            lab=self.lab, category=self.other_equipment.category, name="Wrong category", asset_code="LC-01",
        )
        foreign_category = self.reserve(status.PENDING, equipment=wrong_category)
        now = self.start - timedelta(minutes=5)
        ctx = self.human(now)
        reservation_table = connection.ops.quote_name(Reservation._meta.db_table)

        def reject_foreign_lock(execute, sql, params, many, context):
            self.assertFalse(f"FROM {reservation_table} " in sql and "FOR UPDATE" in sql)
            return execute(sql, params, many, context)

        reason = "QUALIFICATION_LOST"
        with business_transaction():
            with self.assertRaises(AccessDenied):
                cancel_unstarted_reservations(reservation_ids=[booking.pk], reason_code=reason, ctx=self.system(now))
            with self.assertRaises(InvalidInput):
                cancel_unstarted_reservations(reservation_ids=[booking.pk], reason_code=reason, ctx=ctx,
                                               affected_user_id=self.owner.pk)
            for out_of_scope in (foreign_member, foreign_equipment, foreign_category):
                with (self.subTest(pk=out_of_scope.pk), connection.execute_wrapper(reject_foreign_lock),
                      self.assertRaises(ResourceNotFound)):
                    cancel_unstarted_reservations(reservation_ids=[booking.pk, out_of_scope.pk],
                                                   reason_code=reason, ctx=ctx)
            self.assert_status(booking, status.APPROVED)
            self.assertTrue(booking.slots.exists())
            ids = [booking.pk, running.pk, pending.pk, booking.pk]
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=ids, reason_code=reason, ctx=ctx),
                             [pending.pk, booking.pk])
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=ids, reason_code=reason, ctx=ctx), [])

        for changed in (pending, booking):
            self.assert_status(changed, status.CANCELLED)
            self.assertEqual((changed.cancel_reason, changed.cancelled_by_id, changed.cancelled_at),
                             (reason, self.leader.pk, now))
        self.assertFalse(booking.slots.exists())
        self.assert_status(running, status.IN_USE)
        self.assertTrue(running.slots.exists())
        self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
        for out_of_scope in (foreign_member, foreign_equipment, foreign_category):
            self.assert_status(out_of_scope, status.PENDING)

    def archive_audit(self, ctx, **overrides):
        return AuditLog.objects.create(**({
            "action": "EQUIPMENT_ARCHIVED", "result": "SUCCESS", "target_type": "EQUIPMENT",
            "target_id": self.equipment.pk, "scope": ctx.scope, "lab_id": ctx.lab_id, "actor_role": ctx.actor_role,
            "actor_id": ctx.actor_id, "occurred_at": ctx.now, "request_id": ctx.request_id,
            "before_data": {"status": "AVAILABLE"}, "after_data": {"status": "ARCHIVED", "booking_open": False},
        } | overrides))

    def test_archive_cancellation_binds_current_leader_one_device_and_same_request(self):
        approved = self.reserve(Reservation.Status.APPROVED)
        self.add_slot(approved)
        pending = self.reserve(Reservation.Status.PENDING)
        other = self.reserve(Reservation.Status.PENDING, equipment=self.second_equipment)
        foreign = self.reserve(Reservation.Status.PENDING, equipment=self.other_equipment)
        ctx = self.human(self.start - timedelta(minutes=5))
        fields = {"reason_code": "EQUIPMENT_ARCHIVED", "ctx": ctx}

        with business_transaction():
            self.archive_audit(ctx, occurred_at=ctx.now - timedelta(microseconds=1))
            self.archive_audit(ctx, request_id="old-archive")
            self.archive_audit(ctx, action="EQUIPMENT_POLICY_CHANGED")
            self.archive_audit(ctx, before_data={"status": "FAULTED"})
            self.archive_audit(ctx, actor_id=self.owner.pk)
            with self.assertRaises(StateConflict):
                cancel_unstarted_reservations(reservation_ids=[approved.pk], **fields)
            Equipment.objects.filter(pk__in=[self.equipment.pk, self.second_equipment.pk]).update(
                status=Equipment.Status.ARCHIVED, booking_open=False,
            )
            with self.assertRaises(StateConflict):
                cancel_unstarted_reservations(reservation_ids=[approved.pk], **fields)
            self.archive_audit(ctx)
            reservation_table = connection.ops.quote_name(Reservation._meta.db_table)

            def no_reservation_lock(execute, sql, params, many, context):
                self.assertFalse(f"FROM {reservation_table} " in sql and "FOR UPDATE" in sql)
                return execute(sql, params, many, context)

            with connection.execute_wrapper(no_reservation_lock):
                with self.assertRaises(ResourceNotFound):
                    cancel_unstarted_reservations(reservation_ids=[approved.pk, foreign.pk], **fields)
                with self.assertRaises(StateConflict):
                    cancel_unstarted_reservations(reservation_ids=[approved.pk, other.pk], **fields)
                claimant = self.human(ctx.now, membership=self.membership, role=ActorRole.LEADER)
                with self.assertRaises(AccessDenied):
                    cancel_unstarted_reservations(reservation_ids=[approved.pk], **(fields | {"ctx": claimant}))
            with self.assertRaises(InvalidInput):
                cancel_unstarted_reservations(reservation_ids=[approved.pk], affected_user_id=self.owner.pk, **fields)
            self.assert_status(approved, Reservation.Status.APPROVED)
            self.assertTrue(approved.slots.exists())
            ids = [pending.pk, approved.pk, approved.pk]
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=ids, **fields), [approved.pk, pending.pk])
            self.assertEqual(cancel_unstarted_reservations(reservation_ids=ids, **fields), [])

        for row in (approved, pending):
            self.assert_status(row, Reservation.Status.CANCELLED)
            self.assertEqual((row.cancel_reason, row.cancelled_by_id, row.cancelled_at),
                             ("EQUIPMENT_ARCHIVED", self.leader.pk, ctx.now))
        self.assert_status(other, Reservation.Status.PENDING)
        self.assert_status(foreign, Reservation.Status.PENDING)
        self.assertFalse(approved.slots.exists())

    def test_archive_cancellation_refuses_live_use_and_open_fault_even_without_markers(self):
        booking = self.reserve(Reservation.Status.APPROVED)
        self.add_slot(booking)
        running = self.reserve(Reservation.Status.IN_USE, start_at=self.start - SLOT_DURATION)
        usage = UsageRecord.objects.create(reservation=running, started_at=running.start_at, start_condition="NORMAL")
        marker = ActiveUsage.objects.create(usage=usage, equipment=self.equipment)
        ctx = self.human(self.start - timedelta(minutes=5))
        fields = {"reservation_ids": [booking.pk], "reason_code": "EQUIPMENT_ARCHIVED", "ctx": ctx}

        with business_transaction():
            Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.ARCHIVED, booking_open=False)
            self.archive_audit(ctx)
            with self.assertRaisesRegex(StateConflict, "未结束实际使用"):
                cancel_unstarted_reservations(**fields)
            self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
            marker.delete()
            Reservation.objects.filter(pk=running.pk).update(status=Reservation.Status.COMPLETED)
            with self.assertRaisesRegex(StateConflict, "未结束实际使用"):
                cancel_unstarted_reservations(**fields)
            UsageRecord.objects.filter(pk=usage.pk).update(ended_at=ctx.now)
            fault = FaultReport.objects.create(
                equipment=self.equipment, reporter=self.membership, occurrence_stage="OTHER", description="Test fault",
            )
            with self.assertRaisesRegex(StateConflict, "未关闭故障"):
                cancel_unstarted_reservations(**fields)
            active_fault = ActiveFault.objects.create(equipment=self.equipment, fault=fault)
            FaultReport.objects.filter(pk=fault.pk).update(status=FaultReport.Status.DISMISSED)
            with self.assertRaisesRegex(StateConflict, "未关闭故障"):
                cancel_unstarted_reservations(**fields)
            self.assertTrue(ActiveFault.objects.filter(pk=active_fault.pk).exists())

        self.assert_status(booking, Reservation.Status.APPROVED)
        self.assertTrue(booking.slots.exists())

    def test_archive_cancellation_keeps_original_appointment_expiry_priority(self):
        booking = self.reserve(Reservation.Status.APPROVED)
        future = self.reserve(Reservation.Status.PENDING, start_at=self.start + SLOT_DURATION)
        self.add_slot(booking)
        now = self.start + START_GRACE_PERIOD
        ctx = self.human(now)
        fields = {"reservation_ids": [booking.pk, future.pk], "reason_code": "EQUIPMENT_ARCHIVED", "ctx": ctx}
        with business_transaction():
            Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.ARCHIVED, booking_open=False)
            self.archive_audit(ctx)
            with self.assertRaisesRegex(StateConflict, "已到期"):
                cancel_unstarted_reservations(**fields)
            self.assertTrue(booking.slots.exists())
            self.assert_status(future, Reservation.Status.PENDING)
            self.assertEqual(expire_reservations(now=now, reservation_ids=[booking.pk], ctx=self.system(now)), [booking.pk])
            self.assertEqual(cancel_unstarted_reservations(**fields), [future.pk])
        self.assert_status(booking, Reservation.Status.EXPIRED)
        self.assertEqual((booking.cancel_reason, booking.cancelled_at, booking.cancelled_by_id), ("", None, None))
        self.assertFalse(booking.slots.exists())
        self.assert_status(future, Reservation.Status.CANCELLED)

    def test_cancel_rejects_missing_and_cross_lab_ids_without_partial_changes(self):
        status = Reservation.Status
        local = self.reserve(status.APPROVED)
        local_slot = self.add_slot(local)
        foreign = self.reserve(
            status.APPROVED, equipment=self.other_equipment, membership=self.other_membership,
        )
        ctx = self.human(self.start - timedelta(minutes=1))
        with business_transaction():
            for inaccessible_id in (foreign.pk, 2**63 - 1):
                with self.subTest(reservation_id=inaccessible_id), self.assertRaises(ResourceNotFound):
                    cancel_unstarted_reservations(
                        reservation_ids=[local.pk, inaccessible_id], reason_code="LEAVE_APPROVED", ctx=ctx,
                    )
                self.assert_status(local, status.APPROVED)
                self.assertTrue(ReservationSlot.objects.filter(pk=local_slot.pk).exists())
        self.assert_status(foreign, status.APPROVED)

    def test_cancel_requires_the_business_transaction_and_the_leader_role_for_leave(self):
        pending = self.reserve(Reservation.Status.PENDING)
        now = self.start - timedelta(minutes=1)
        kwargs = {"reservation_ids": [pending.pk], "reason_code": "LEAVE_APPROVED"}
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            cancel_unstarted_reservations(**kwargs, ctx=self.human(now))
        with business_transaction(), self.assertRaises(AccessDenied):
            cancel_unstarted_reservations(**kwargs, ctx=self.human(
                now, membership=self.membership, role=ActorRole.MEMBER,
            ))
        self.assert_status(pending, Reservation.Status.PENDING)

    def test_expire_honors_both_inclusive_deadlines_and_skips_ineligible_rows(self):
        status = Reservation.Status
        pending = self.reserve(status.PENDING)
        approved = self.reserve(status.APPROVED)
        occupied_slot = self.add_slot(approved)
        future = self.reserve(status.PENDING, start_at=self.start + SLOT_DURATION)
        running = self.reserve(status.IN_USE)
        terminal = self.reserve(status.REJECTED)
        foreign = self.reserve(status.PENDING, equipment=self.other_equipment, membership=self.other_membership)
        ids = [approved.pk, pending.pk, future.pk, running.pk, terminal.pk, foreign.pk, 2**63 - 1, pending.pk]
        grace_end = self.start + START_GRACE_PERIOD

        for now, expected in (
            (self.start - timedelta(microseconds=1), []),
            (self.start, [pending.pk]),
            (grace_end - timedelta(microseconds=1), []),
            (grace_end, [approved.pk]),
            (grace_end, []),
        ):
            with self.subTest(now=now, expected=expected), business_transaction():
                self.assertEqual(expire_reservations(now=now, reservation_ids=ids, ctx=self.system(now)), expected)
                self.assertEqual(ReservationSlot.objects.filter(pk=occupied_slot.pk).exists(), now < grace_end)

        for reservation, expected_status in (
            (pending, status.EXPIRED), (approved, status.EXPIRED), (future, status.PENDING),
            (running, status.IN_USE), (terminal, status.REJECTED), (foreign, status.PENDING),
        ):
            self.assert_status(reservation, expected_status)
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_cancel_at_deadline_requires_independent_expiry_and_user_savepoint_rolls_back(self):
        status = Reservation.Status
        due = self.reserve(status.APPROVED)
        due_slot = self.add_slot(due)
        future = self.reserve(status.APPROVED, start_at=self.start + SLOT_DURATION)
        future_slot = self.add_slot(future)
        now = self.start + START_GRACE_PERIOD
        kwargs = {
            "reservation_ids": [future.pk, due.pk], "reason_code": "LEAVE_APPROVED", "ctx": self.human(now),
        }

        with business_transaction():
            with self.assertRaises(StateConflict):
                cancel_unstarted_reservations(**kwargs)
            self.assert_status(due, status.APPROVED)
            self.assert_status(future, status.APPROVED)
            self.assertTrue(ReservationSlot.objects.filter(pk=due_slot.pk).exists())

            self.assertEqual(
                expire_reservations(now=now, reservation_ids=[due.pk, future.pk], ctx=self.system(now)),
                [due.pk],
            )
            with self.assertRaises(StateConflict), business_savepoint():
                self.assertEqual(cancel_unstarted_reservations(**kwargs), [future.pk])
                self.assertFalse(ReservationSlot.objects.filter(pk=future_slot.pk).exists())
                raise StateConflict()

        self.assert_status(due, status.EXPIRED)
        self.assertFalse(ReservationSlot.objects.filter(pk=due_slot.pk).exists())
        self.assert_status(future, status.APPROVED)
        self.assertTrue(ReservationSlot.objects.filter(pk=future_slot.pk).exists())

    def test_cancel_batch_rolls_back_if_slot_release_detects_inconsistent_data(self):
        status = Reservation.Status
        first = self.reserve(status.APPROVED)
        first_slot = self.add_slot(first)
        second = self.reserve(status.APPROVED, start_at=self.start + SLOT_DURATION)
        mismatched_slot = self.add_slot(second, equipment=self.second_equipment)
        now = self.start - timedelta(minutes=1)

        with business_transaction():
            with self.assertRaises(ServiceUnavailable):
                cancel_unstarted_reservations(
                    reservation_ids=[first.pk, second.pk], reason_code="LEAVE_APPROVED", ctx=self.human(now),
                )
            for reservation, slot in ((first, first_slot), (second, mismatched_slot)):
                self.assert_status(reservation, status.APPROVED)
                self.assertTrue(ReservationSlot.objects.filter(pk=slot.pk).exists())

    def test_expiry_requires_system_and_the_same_lock_time(self):
        due = self.reserve(Reservation.Status.PENDING)
        with business_transaction():
            with self.assertRaises(AccessDenied):
                expire_reservations(now=self.start, reservation_ids=[due.pk], ctx=self.human(self.start))
            with self.assertRaises(InvalidInput):
                expire_reservations(
                    now=self.start, reservation_ids=[due.pk], ctx=self.system(self.start - timedelta(seconds=1)),
                )
        self.assert_status(due, Reservation.Status.PENDING)
