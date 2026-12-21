from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from importlib import import_module
from threading import Barrier, Event
from unittest.mock import patch

from django.conf import settings
from django.apps import apps
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import OperationalError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit import services as audit
from audit.models import AuditLog
from common.context import RequestContext, system_context
from common.enums import Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError, ServiceUnavailable,
    StateConflict,
)
from common.transactions import business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from notice import services as notices
from notice.models import Notification
from notice.targets import resolve_notification_target
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord
from workflows import leave

from .models import LeaveRequest, LeaveReservationCancellation
from .selectors import list_due_leave_ids


def minutes(n):
    return timedelta(minutes=n)


class LeaveWorkflowTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(
            LeaveRequest, User, LabMembership, Reservation, ReservationSlot,
            ActiveUsage, UsageRecord, AuditLog, Notification,
        )
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.start = self.now + minutes(5)
        self.end = self.now + minutes(35)
        self.owner = User.objects.create_user(username="owner")
        self.leader = User.objects.create_user(username="reviewer")
        self.lab = Lab.objects.create(name="Lab", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.owner, lab=self.lab)
        self.chief = LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.mine = self.session(self.owner)
        self.review = self.session(self.leader)
        self.path = f"/labs/{self.lab.pk}/leave/"
        self.private = "<script>private()</script>"

    def session(self, user):
        store = SessionStore()
        store.update(dict(user_id=user.pk, session_version=user.session_version,
                          last_activity_at=self.now.isoformat()))
        store.create()
        return RequestContext(user.pk, store.session_key, "request", None)

    def submit(self, **changes):
        return leave.submit_leave(**(dict(
            request_ctx=self.mine, lab_id=self.lab.pk, start_at=self.start,
            end_at=self.end, reason=self.private,
        ) | changes))

    def args(self, row, ctx=None):
        return dict(request_ctx=ctx or self.review, lab_id=self.lab.pk, leave_id=row.pk)

    def reservation(self, status, start=0, end=60, member=None, **extra):
        member = member or self.member
        lab = member.lab
        category, _ = EquipmentCategory.objects.get_or_create(lab=lab, name="Tools")
        device = Equipment.objects.create(
            lab=lab, category=category, asset_code=f"E{Equipment.objects.count()}", name="Tool",
        )
        row = Reservation.objects.create(
            membership=member, equipment=device, start_at=self.now + minutes(start),
            end_at=self.now + minutes(end), effective_end_at=self.now + minutes(end),
            status=status, approval_method="MANUAL", lab_name_snapshot=lab.name,
            equipment_name_snapshot=device.name, **extra,
        )
        if status in ("APPROVED", "IN_USE"):
            ReservationSlot.objects.create(equipment=device, reservation=row, slot_start=row.start_at)
        if status == "IN_USE":
            record = UsageRecord.objects.create(reservation=row, started_at=row.start_at, start_condition="OK")
            ActiveUsage.objects.create(usage=record, equipment=device)
        return row

    def due(self, status="PENDING"):
        return LeaveRequest.objects.create(
            membership=self.member, status=status, start_at=self.now - minutes(10),
            end_at=self.now, effective_end_at=self.now, approval_method="MANUAL",
            lab_name_snapshot=self.lab.name, reason=self.private,
        )

    def test_approve_scoped_reservations_snapshots_and_no_restoration(self):
        other = Lab.objects.create(name="Other", created_by=self.leader)
        away = LabMembership.objects.create(user=self.owner, lab=other)
        pending = self.reservation("PENDING", 30)
        window = self.reservation("APPROVED", -10)
        due = self.reservation("APPROVED", -15)
        untouched = [self.reservation("APPROVED", 35), self.reservation("REJECTED"),
                     self.reservation("APPROVED", member=away),
                     self.reservation("PENDING", 10, member=self.chief),
                     self.reservation("IN_USE", -25, 5)]
        row = self.submit()
        self.assertEqual(row.status, "PENDING")
        self.assertTrue(window.slots.exists())
        with patch("leave.services.timezone.now", return_value=self.now):
            approved = leave.approve_leave(**self.args(row))
        self.assertEqual((approved.status, approved.reviewed_by_id, approved.reviewed_at),
                         ("APPROVED", self.leader.pk, self.now))
        for res in (pending, window, due):
            res.refresh_from_db()
            expired = res == due
            self.assertEqual(res.status, "EXPIRED" if expired else "CANCELLED")
            self.assertFalse(res.slots.exists())
            log = AuditLog.objects.get(target_type="RESERVATION", target_id=res.pk)
            self.assertEqual(log.before_data, {"status": "PENDING" if res == pending else "APPROVED"})
            self.assertEqual(log.after_data, {"status": res.status})
            self.assertEqual(log.reason_code, "" if expired else "LEAVE_APPROVED")
            self.assertEqual(log.actor_id, None if expired else self.leader.pk)
            self.assertEqual(log.actor_role, "SYSTEM" if expired else "LEADER")
            message = Notification.objects.get(event_key=f"reservation:{res.pk}:1:{res.status.lower()}")
            self.assertEqual(message.recipient_id, self.owner.pk)
            if not expired:
                self.assertIn("请假", message.content)
                self.assertEqual(res.cancel_reason, "LEAVE_APPROVED")
        for res in untouched:
            self.assertEqual(Reservation.objects.get(pk=res.pk).status, res.status)
        self.assertTrue(ActiveUsage.objects.exists())
        leave.cancel_future_leave(**self.args(row, self.mine))
        self.assertFalse(window.slots.exists())
        self.assertEqual(Reservation.objects.get(pk=window.pk).status, "CANCELLED")
        self.assertNotIn("private", str(list(AuditLog.objects.values())))
        self.assertNotIn("private", str(list(Notification.objects.values())))
        self.assertEqual(Notification.objects.count(), 5)

    def test_sole_new_only_multiple_formal_and_cross_approval(self):
        res = self.reservation("APPROVED", member=self.chief)
        decision = self.now + minutes(1)
        with self.after_expiry(decision):
            auto = self.submit(request_ctx=self.review)
        auto.refresh_from_db()
        self.assertEqual((auto.status, auto.approval_method), ("APPROVED", "SOLE_LEADER"))
        self.assertEqual(auto.reviewed_by_id, self.leader.pk)
        self.assertEqual((auto.created_at, auto.reviewed_at), (decision, decision))
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_AUTO_APPROVED", actor=self.leader).exists())
        self.assertFalse(res.slots.exists())
        self.assertFalse(Notification.objects.filter(target_type="LEAVE_REQUEST").exists())
        LabMembership.objects.filter(pk=self.member.pk).update(role="LEADER")
        old = self.submit(request_ctx=self.review, start_at=self.end, end_at=self.end + minutes(10))
        old.refresh_from_db()
        self.assertEqual(old.status, "PENDING")
        self.assertEqual(old.approval_method, "MANUAL")
        self.assertIsNone(old.reviewed_by_id)
        self.assertIsNone(old.reviewed_at)
        self.assertEqual(Notification.objects.get(target_type="LEAVE_REQUEST").recipient_id, self.owner.pk)
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        with self.assertRaises(StateConflict):
            self.submit(request_ctx=self.review, start_at=self.end + minutes(10), end_at=self.end + minutes(20))
        LabMembership.objects.filter(pk=self.member.pk).update(role="MEMBER")
        with self.assertRaises(AccessDenied):
            leave.approve_leave(**self.args(old))
        old.refresh_from_db()
        self.assertEqual(old.status, "PENDING")

    def test_usage_denial_commits_independent_expiries_only(self):
        row = self.submit()
        due = self.due()
        res = self.reservation("PENDING", -1)
        self.reservation("IN_USE", -5)
        with self.assertRaises(StateConflict):
            leave.approve_leave(**self.args(row))
        row.refresh_from_db()
        due.refresh_from_db()
        res.refresh_from_db()
        self.assertEqual((row.status, due.status, res.status), ("PENDING", "EXPIRED", "EXPIRED"))
        self.assertEqual(AuditLog.objects.filter(actor_role="SYSTEM", result="SUCCESS").count(), 2)
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_APPROVED", result="DENIED").exists())
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 2)
        self.reservation("IN_USE", -30, 0, member=self.chief)
        with self.assertRaises(StateConflict):
            self.submit(request_ctx=self.review)
        self.assertFalse(LeaveRequest.objects.filter(membership=self.chief).exists())
        self.assertEqual(ActiveUsage.objects.count(), 2)

    def test_reject_withdraw_early_end_and_recipients(self):
        row = self.submit()
        leave.reject_leave(**self.args(row), review_reason="private rejection")
        self.assertTrue(Notification.objects.filter(event_type="LEAVE_REJECTED", recipient=self.owner).exists())
        row = self.submit()
        leave.withdraw_leave(**self.args(row, self.mine))
        with self.assertRaises(StateConflict):
            leave.approve_leave(**self.args(row))
        row = self.submit()
        leave.approve_leave(**self.args(row))
        with patch("leave.services.timezone.now", return_value=self.start):
            ended = leave.end_leave_early(**self.args(row, self.mine))
        self.assertEqual((ended.effective_end_at, ended.end_at), (self.start, self.end))
        message = Notification.objects.get(event_key=f"leave_request:{row.pk}:1:leave_ended_early")
        self.assertEqual(message.recipient, self.leader)
        self.assertEqual(Notification.objects.count(), 6)
        self.assertNotIn("private", str(list(AuditLog.objects.values())))
        self.assertNotIn("private", str(list(Notification.objects.values())))

    def test_due_cursor_historical_membership_system_idempotency(self):
        first, second = self.due(), self.due("APPROVED")
        LabMembership.objects.filter(pk=self.member.pk).update(
            status="ENDED", active_marker=None, ended_at=self.now,
        )
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=self.now)
        self.assertEqual(list_due_leave_ids(now=self.now, limit=1), [first.pk])
        self.assertEqual(list_due_leave_ids(now=self.now, lab_id=self.lab.pk, after_id=first.pk), [second.pk])
        self.assertEqual(LeaveRequest.objects.get(pk=first.pk).status, "PENDING")
        ids = [first.pk, second.pk]
        for expected in (set(ids), set()):
            self.assertEqual(leave.process_due_leaves(lab_id=self.lab.pk, leave_ids=ids), expected)
        self.assertEqual(Notification.objects.get().event_type, "LEAVE_EXPIRED")
        self.assertEqual(set(AuditLog.objects.filter(actor__isnull=True).values_list("action", flat=True)),
                         {"LEAVE_EXPIRED", "LEAVE_COMPLETED"})

    def test_contract_failures_rollback_including_due_and_slots(self):
        row = self.submit()
        due = self.due()
        res = self.reservation("APPROVED")
        for failure in (
            patch("reservation.services.cancel_unstarted_reservations", side_effect=ServiceUnavailable()),
            patch.object(LeaveReservationCancellation.objects, "bulk_create", side_effect=ServiceUnavailable()),
            patch("audit.services.record_event", return_value=None),
            patch("notice.services.create_notifications", return_value=[]),
        ):
            with failure, self.assertRaises((ServiceUnavailable, notices.NotificationContractError)):
                leave.approve_leave(**self.args(row))
            for obj in (row, res, due):
                obj.refresh_from_db()
            self.assertEqual((row.status, res.status, due.status), ("PENDING", "APPROVED", "PENDING"))
            self.assertIsNone(row.cancelled_reservation_count)
            self.assertFalse(LeaveReservationCancellation.objects.exists())
            self.assertTrue(res.slots.exists())
            self.assertEqual(Notification.objects.count(), 1)
            self.assertEqual(AuditLog.objects.filter(result="SUCCESS").count(), 1)
        self.assertEqual(AuditLog.objects.filter(result="FAILED").count(), 4)

    def test_missing_approval_receipt_rolls_back_real_cancellation_and_due(self):
        row = self.submit()
        due = self.due()
        res = self.reservation("APPROVED")
        deliver = notices.create_notifications

        def incomplete(**kwargs):
            receipts = deliver(**kwargs)
            return [] if kwargs["event_type"] == "LEAVE_APPROVED" else receipts

        with patch.object(notices, "create_notifications", side_effect=incomplete):
            with self.assertRaises(notices.NotificationContractError):
                leave.approve_leave(**self.args(row))
        self.assertTrue(res.slots.exists())
        self.assertEqual(Reservation.objects.get(pk=res.pk).status, "APPROVED")
        self.assertEqual(LeaveRequest.objects.filter(pk__in=[row.pk, due.pk], status="PENDING").count(), 2)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(result="SUCCESS").count(), 1)

    def test_canonical_leave_binding_and_legacy_cancellation_replay(self):
        row = self.submit()
        ctx = system_context(now=row.created_at, scope=Scope.LAB, lab_id=self.lab.pk, event_key="test")
        key = f"leave_request:{row.pk}:1:leave_submitted"
        params = dict(ctx=replace(ctx, event_key=key), data={}, event_key=key, event_type="LEAVE_SUBMITTED",
                      recipient_id=self.owner.pk, target_type="LEAVE_REQUEST", target_id=row.pk)
        with business_transaction():
            lock_users(user_ids=[self.owner.pk, self.leader.pk])
            for changes in ({}, {"event_key": key + "x"}, {"ctx": ctx},
                            {"ctx": replace(ctx, lab_id=self.lab.pk + 1, event_key=key)}):
                with self.assertRaises(notices.NotificationContractError):
                    notices.create_notification(**(params | changes))
        res = self.reservation("CANCELLED", cancel_reason="LEAVE_APPROVED")
        params = dict(ctx=ctx, data={}, event_key=f"reservation:{res.pk}:1:cancelled",
                      event_type="RESERVATION_CANCELLED", recipient_id=self.owner.pk,
                      target_type="RESERVATION", target_id=res.pk)
        with business_transaction():
            lock_users(user_ids=[self.owner.pk])
            original = notices.create_notification(**params)
            Notification.objects.filter(pk=original.pk).update(read_at=self.now)
            params.update(ctx=replace(ctx, now=ctx.now + minutes(1)), data={"reason_code": "LEAVE_APPROVED"})
            replay = notices.create_notification(**params)
            self.assertEqual((replay.pk, replay.content, replay.created_at, replay.read_at),
                             (original.pk, original.content, original.created_at, self.now))
            with self.assertRaises(notices.NotificationContractError):
                notices.create_notification(**(params | {"data": {"reason": self.private}}))
            Reservation.objects.filter(pk=res.pk).update(cancel_reason="LEADER_CANCELLED")
            with self.assertRaises(notices.NotificationContractError):
                notices.create_notification(**params)

    def test_passive_messages_bind_status_reason_time_and_owner(self):
        row = self.due()
        ctx = system_context(now=self.now, scope=Scope.LAB, lab_id=self.lab.pk, event_key="setup")

        def send(event, target, pk, recipient):
            key = f"{target.lower()}:{pk}:1:{event.lower()}"
            return notices.create_notification(
                recipient_id=recipient.pk, event_type=event, target_type=target, target_id=pk,
                ctx=replace(ctx, event_key=key), event_key=key, data={},
            )

        with business_transaction():
            lock_users(user_ids=[self.owner.pk, self.leader.pk])
            for event, target, pk in (
                ("LEAVE_CANCELLED_BY_DISABLE", "LEAVE_REQUEST", row.pk),
                ("LEAVE_TERMINATED", "LEAVE_REQUEST", row.pk),
                ("MEMBER_REMOVED", "LAB_MEMBERSHIP", self.member.pk),
            ):
                with self.assertRaises(notices.NotificationContractError):
                    send(event, target, pk, self.owner)
            User.objects.filter(pk=self.owner.pk).update(is_active=False)
            LeaveRequest.objects.filter(pk=row.pk).update(
                status="CANCELLED", termination_reason="ACCOUNT_DISABLED", terminated_at=self.now,
                start_at=self.start, end_at=self.end, effective_end_at=self.start,
            )
            send("LEAVE_CANCELLED_BY_DISABLE", "LEAVE_REQUEST", row.pk, self.owner)
            LabMembership.objects.filter(pk=self.member.pk).update(
                status="ENDED", active_marker=None, ended_at=self.now, end_reason="REMOVED",
            )
            terminated = LeaveRequest.objects.create(
                membership=self.member, status="TERMINATED", termination_reason="MEMBER_REMOVED",
                start_at=self.start, end_at=self.end, effective_end_at=self.start, terminated_at=self.now,
                approval_method="MANUAL", reason=self.private, lab_name_snapshot=self.lab.name,
            )
            for event, target, pk in (
                ("LEAVE_TERMINATED", "LEAVE_REQUEST", terminated.pk),
                ("MEMBER_REMOVED", "LAB_MEMBERSHIP", self.member.pk),
            ):
                with self.assertRaises(notices.NotificationContractError):
                    send(event, target, pk, self.leader)
                send(event, target, pk, self.owner)
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 3)

    def test_approval_rechecks_leave_overlap_and_exact_recipient_set(self):
        peer = User.objects.create_user(username="peer")
        LabMembership.objects.create(user=peer, lab=self.lab, role="LEADER")
        row = self.submit()
        self.assertCountEqual(Notification.objects.values_list("recipient_id", flat=True),
                              [self.leader.pk, peer.pk])
        LeaveRequest.objects.create(
            membership=self.member, status="APPROVED", start_at=self.start, end_at=self.end,
            effective_end_at=self.end, approval_method="MANUAL", reason="other", lab_name_snapshot=self.lab.name,
        )
        with self.assertRaises(StateConflict):
            leave.approve_leave(**self.args(row))
        self.assertEqual(LeaveRequest.objects.get(pk=row.pk).status, "PENDING")
        self.assertEqual(Notification.objects.count(), 2)

    def test_two_connections_cannot_approve_twice(self):
        row = self.submit()
        ready = Barrier(2, timeout=10)

        def approve():
            try:
                connection.ensure_connection()
                ready.wait()
                try:
                    return leave.approve_leave(**self.args(row)).status
                except StateConflict:
                    return "REFUSED"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(approve) for _ in range(2)]
            self.assertCountEqual([f.result(timeout=15) for f in futures], ["APPROVED", "REFUSED"])
        self.assertEqual(Notification.objects.filter(event_type="LEAVE_APPROVED").count(), 1)

    def _blocked_approval(self, row, change, error):
        # Observe the specific User query at the driver boundary, not InnoDB internals.
        started, acquired = Event(), Event()
        worker_ids = []

        def connection_id():
            with connection.cursor() as cursor:
                cursor.execute("SELECT CONNECTION_ID()")
                return cursor.fetchone()[0]

        def signal(execute, sql, params, many, context):
            quote = connection.ops.quote_name
            key = f"{quote(User._meta.db_table)}.{quote(User._meta.pk.column)}"
            if ("FOR UPDATE" in sql.upper() and f"{key} = %s" in sql
                    and tuple(params or ()) == (self.leader.pk,)):
                started.set()
                result = execute(sql, params, many, context)
                acquired.set()
                return result
            return execute(sql, params, many, context)

        def worker():
            try:
                worker_ids.append(connection_id())
                with connection.execute_wrapper(signal):
                    leave.approve_leave(**self.args(row))
            finally:
                connection.close()

        before = Session.objects.get(pk=self.review.session_key)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                owner_id = connection_id()
                User.objects.select_for_update().get(pk=self.leader.pk)
                task = pool.submit(worker)
                self.assertTrue(started.wait(10), "Reviewer lock query not reached")
                self.assertNotEqual(worker_ids[0], owner_id)
                self.assertFalse(acquired.wait(0.2), "Reviewer lock returned while still held")
                self.assertFalse(task.done())
                change()
                self.assertFalse(acquired.is_set())
            with self.assertRaises(error):
                task.result(timeout=15)
            self.assertTrue(acquired.is_set())
        row.refresh_from_db()
        after = Session.objects.get(pk=self.review.session_key)
        self.assertEqual((before.session_data, before.expire_date), (after.session_data, after.expire_date))
        self.assertFalse(AuditLog.objects.filter(action="LEAVE_APPROVED", result="SUCCESS").exists())
        self.assertFalse(Notification.objects.filter(event_type="LEAVE_APPROVED").exists())

    def test_waiting_session_revocation(self):
        row = self.submit()

        def revoke():
            User.objects.filter(pk=self.leader.pk).update(session_version=self.leader.session_version + 1)

        self._blocked_approval(row, revoke, AuthRequired)
        self.assertTrue(AuditLog.objects.filter(
            action="LEAVE_APPROVED", result="DENIED", reason_code="AUTH_REQUIRED",
        ).exists())
        self.assertEqual(row.status, "PENDING")
        self.assertEqual(Notification.objects.count(), 1)

    def test_waiting_across_start_uses_final_clock(self):
        row = self.submit()
        clock = [self.now]
        with patch("leave.services.timezone.now", side_effect=lambda: clock[-1]):
            self._blocked_approval(row, lambda: clock.append(self.start), StateConflict)
        self.assertEqual(row.status, "EXPIRED")
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_EXPIRED", occurred_at=self.start).exists())
        self.assertEqual(Notification.objects.filter(event_type="LEAVE_EXPIRED", recipient=self.owner).count(), 1)
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_APPROVED", result="DENIED").exists())

    @contextmanager
    def after_expiry(self, *times):
        """Advance only the clock, after each real SYSTEM pass and its event writes."""
        expire = leave._RelatedRows.expire
        clock = self.now
        steps = iter(times)

        def run(rows, op, approving):
            nonlocal clock
            expire(rows, op, approving)
            clock = next(steps, clock)

        with (patch("leave.services.timezone.now", side_effect=lambda: clock),
              patch.object(leave._RelatedRows, "expire", new=run)):
            yield

    def test_approval_crosses_start_during_independent_expiry(self):
        row = self.submit()
        earlier = self.due()
        booking = self.reservation("APPROVED")
        with self.after_expiry(self.start), self.assertRaises(StateConflict):
            leave.approve_leave(**self.args(row))
        row.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(row.status, "EXPIRED")
        self.assertIsNone(row.reviewed_by_id)
        self.assertEqual(booking.status, "APPROVED")
        self.assertIsNone(booking.cancelled_at)
        self.assertTrue(booking.slots.exists())
        for item, when in ((earlier, self.now), (row, self.start)):
            self.assertTrue(AuditLog.objects.filter(
                action="LEAVE_EXPIRED", target_id=item.pk, actor_role="SYSTEM", occurred_at=when,
            ).exists())
            self.assertTrue(Notification.objects.filter(
                event_type="LEAVE_EXPIRED", target_id=item.pk, recipient=self.owner, created_at=when,
            ).exists())
        actions = ["LEAVE_APPROVED", "RESERVATION_CANCELLED"]
        self.assertFalse(AuditLog.objects.filter(action__in=actions, result="SUCCESS").exists())
        self.assertFalse(Notification.objects.filter(event_type__in=actions).exists())
        self.assertTrue(AuditLog.objects.filter(
            action="LEAVE_APPROVED", result="DENIED", occurred_at=self.start,
        ).exists())

    def test_final_time_for_manual_and_sole_submission(self):
        for ctx in (self.mine, self.review):
            with self.subTest(actor=ctx.actor_id), self.after_expiry(self.start), self.assertRaises(InvalidInput):
                self.submit(request_ctx=ctx)
        self.assertFalse(LeaveRequest.objects.exists())
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS").exists())
        self.assertFalse(Notification.objects.exists())

    def test_cancel_and_early_end_use_decision_time(self):
        row = self.submit()
        leave.approve_leave(**self.args(row))
        with self.after_expiry(self.start), self.assertRaises(StateConflict):
            leave.cancel_future_leave(**self.args(row, self.mine))
        row.refresh_from_db()
        self.assertEqual(row.status, "APPROVED")
        self.assertIsNone(row.terminated_at)
        when = self.start + minutes(1)
        with self.after_expiry(when):
            leave.end_leave_early(**self.args(row, self.mine))
        row.refresh_from_db()
        self.assertEqual((row.terminated_at, row.effective_end_at), (when, when))
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_EARLY_ENDED", occurred_at=when).exists())
        self.assertTrue(Notification.objects.filter(event_type="LEAVE_ENDED_EARLY", created_at=when).exists())

    def test_completion_precedes_early_end_at_final_cutoff(self):
        end = self.start + minutes(5)
        row = self.submit(end_at=end)
        leave.approve_leave(**self.args(row))
        with self.after_expiry(end), self.assertRaises(StateConflict):
            leave.end_leave_early(**self.args(row, self.mine))
        row.refresh_from_db()
        self.assertEqual(row.status, "COMPLETED")
        self.assertIsNone(row.terminated_at)
        self.assertTrue(AuditLog.objects.filter(action="LEAVE_COMPLETED", occurred_at=end).exists())
        self.assertFalse(Notification.objects.filter(event_type="LEAVE_ENDED_EARLY").exists())

    def test_res_deadlines_in_successive_passes_then_approve(self):
        row = self.submit()
        first = self.reservation("APPROVED", -14)
        second = self.reservation("PENDING", 2)
        window = self.reservation("APPROVED")
        one, two, decision = (self.now + minutes(i) for i in (1, 2, 3))
        with self.after_expiry(one, two, decision):
            leave.approve_leave(**self.args(row))
        for item, when in ((first, one), (second, two)):
            item.refresh_from_db()
            self.assertEqual(item.status, "EXPIRED")
            self.assertIsNone(item.cancelled_at)
            self.assertFalse(item.slots.exists())
            self.assertEqual(AuditLog.objects.get(
                action="RESERVATION_EXPIRED", target_id=item.pk, actor_role="SYSTEM",
            ).occurred_at, when)
            self.assertEqual(Notification.objects.get(
                event_type="RESERVATION_EXPIRED", target_id=item.pk,
            ).created_at, when)
        row.refresh_from_db()
        window.refresh_from_db()
        self.assertEqual((row.reviewed_at, window.cancelled_at), (decision, decision))
        self.assertEqual(window.status, "CANCELLED")
        self.assertFalse(window.slots.exists())
        for event in ("LEAVE_APPROVED", "RESERVATION_CANCELLED"):
            self.assertEqual(AuditLog.objects.get(action=event).occurred_at, decision)
            self.assertEqual(Notification.objects.get(event_type=event).created_at, decision)
        self.assertEqual(Session.objects.get(pk=self.review.session_key).get_decoded()["last_activity_at"],
                         decision.isoformat())

    def test_usage_becomes_overdue_after_initial_pass(self):
        row = self.submit()
        usage = self.reservation("IN_USE", -10, 1)
        with self.after_expiry(self.now + minutes(1)), self.assertRaises(StateConflict):
            leave.approve_leave(**self.args(row))
        row.refresh_from_db()
        self.assertEqual(row.status, "PENDING")
        self.assertTrue(ActiveUsage.objects.filter(usage__reservation=usage).exists())
        self.assertFalse(Notification.objects.filter(event_type="LEAVE_APPROVED").exists())

    def test_session_expires_between_pass_and_decision(self):
        due = self.due()
        cutoff = self.now + minutes(1)
        Session.objects.filter(pk=self.mine.session_key).update(expire_date=cutoff)
        with self.after_expiry(cutoff), self.assertRaises(AuthRequired):
            self.submit()
        due.refresh_from_db()
        self.assertEqual(due.status, "EXPIRED")
        self.assertEqual(LeaveRequest.objects.count(), 1)
        self.assertEqual(Session.objects.get(pk=self.mine.session_key).expire_date, cutoff)
        self.assertTrue(AuditLog.objects.filter(
            action="LEAVE_SUBMITTED", result="DENIED", reason_code="AUTH_REQUIRED", actor_id=None,
        ).exists())

    def _approval_page(self, row):
        client = self.browser(self.review)
        url = reverse("leave:review_detail", args=[self.lab.pk, row.pk])
        self.assertEqual(client.get(url).status_code, 200)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value

        def post():
            with patch("leave.services.timezone.now", return_value=self.now + minutes(1)):
                return client.post(url + "approve/", {"csrfmiddlewaretoken": token})

        return post

    def _assert_committed_approval(self, row, booking):
        row.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual((row.status, booking.status), ("APPROVED", "CANCELLED"))
        self.assertEqual(row.cancelled_reservation_count, 1)
        self.assertEqual(LeaveReservationCancellation.objects.get(leave=row).reservation_id, booking.pk)
        self.assertEqual(booking.cancel_reason, "LEAVE_APPROVED")
        self.assertFalse(booking.slots.exists())
        self.assertEqual(LeaveRequest.objects.count(), 1)
        events = ["LEAVE_SUBMITTED", "LEAVE_APPROVED", "RESERVATION_CANCELLED"]
        self.assertCountEqual(AuditLog.objects.values_list("action", flat=True), events)
        self.assertFalse(AuditLog.objects.exclude(result="SUCCESS").exists())
        self.assertCountEqual(Notification.objects.values_list("event_type", flat=True), events)
        session = Session.objects.get(pk=self.review.session_key)
        self.assertEqual(session.get_decoded()["last_activity_at"], (self.now + minutes(1)).isoformat())

    def test_real_commit_then_lost_ack_page(self):
        row = self.submit()
        booking = self.reservation("APPROVED")
        post = self._approval_page(row)
        commit = connection.commit

        def lose_ack():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with (patch.object(connection, "commit", side_effect=lose_ack) as commits,
              self.assertLogs("common.transactions", "ERROR")):
            response = post()
        commits.assert_called_once_with()
        self.assertContains(response, CommitOutcomeUnknown().safe_message, status_code=503)
        self.assertNotContains(response, "操作已提交", status_code=503)
        self._assert_committed_approval(row, booking)

    def _fail_after_commit(self, post, action):
        write = audit.record_event
        fired = []

        def callback():
            fired.append(action)
            raise RuntimeError("injected callback failure")

        def record(**kwargs):
            log = write(**kwargs)
            if kwargs["action"] == action:
                transaction.on_commit(callback)
            return log

        with patch.object(audit, "record_event", side_effect=record):
            response = post()
        self.assertEqual(fired, [action])
        return response

    def test_real_post_commit_failure_after_approval_page(self):
        row = self.submit()
        booking = self.reservation("APPROVED")
        response = self._fail_after_commit(self._approval_page(row), "LEAVE_APPROVED")
        self.assertContains(response, PostCommitError().safe_message, status_code=503)
        self._assert_committed_approval(row, booking)

    def test_real_post_commit_failure_after_rejection_page(self):
        row = self.submit()
        due = self.due()
        expired = self.reservation("APPROVED", -15)
        booking = self.reservation("APPROVED")
        self.reservation("IN_USE", -10)
        post = self._approval_page(row)
        before = Session.objects.get(pk=self.review.session_key)
        response = self._fail_after_commit(post, "RESERVATION_EXPIRED")
        self.assertContains(response, "请假操作已被拒绝", status_code=503)
        self.assertContains(response, "独立到期处理已提交", status_code=503)
        self.assertNotContains(response, "操作已提交", status_code=503)
        self.assertNotContains(response, "暂时无法确认", status_code=503)
        for item in (row, due, expired, booking):
            item.refresh_from_db()
        self.assertEqual((row.status, due.status), ("PENDING", "EXPIRED"))
        self.assertIsNone(row.reviewed_at)
        self.assertEqual((booking.status, expired.status), ("APPROVED", "EXPIRED"))
        self.assertTrue(booking.slots.exists())
        self.assertFalse(expired.slots.exists())
        self.assertTrue(ActiveUsage.objects.exists())
        events = ["LEAVE_SUBMITTED", "LEAVE_EXPIRED", "RESERVATION_EXPIRED"]
        self.assertCountEqual(AuditLog.objects.filter(result="SUCCESS").values_list("action", flat=True), events)
        self.assertFalse(AuditLog.objects.filter(result="FAILED").exists())
        self.assertCountEqual(Notification.objects.values_list("event_type", flat=True), events)
        after = Session.objects.get(pk=self.review.session_key)
        self.assertEqual((before.session_data, before.expire_date), (after.session_data, after.expire_date))

    def test_commit_outcomes_never_fabricate_failure(self):
        for outcome in (CommitOutcomeUnknown, PostCommitError):
            with patch("workflows.leave.business_transaction", side_effect=outcome()), self.assertRaises(outcome):
                self.submit()
        self.assertFalse(AuditLog.objects.exists())

    def browser(self, ctx):
        client = Client(enforce_csrf_checks=True)
        client.cookies[settings.SESSION_COOKIE_NAME] = ctx.session_key
        return client

    def test_approval_receipt_and_owner_history_show_only_actual_cancelled_bookings(self):
        first, second = self.reservation("APPROVED", 2), self.reservation("PENDING", 12)
        Reservation.objects.filter(pk=first.pk).update(equipment_name_snapshot="光谱仪 A")
        Reservation.objects.filter(pk=second.pk).update(equipment_name_snapshot="光谱仪 B")
        Equipment.objects.filter(pk=second.equipment_id).update(booking_open=False)
        self.reservation("APPROVED", -20)  # independently expired
        self.reservation("PENDING", 8, member=self.chief)
        row = self.submit()

        leader = self.browser(self.review)
        manager_url = reverse("leave:review_detail", args=[self.lab.pk, row.pk])
        leader.get(manager_url)
        approved = leader.post(manager_url + "approve/", {
            "csrfmiddlewaretoken": leader.cookies[settings.CSRF_COOKIE_NAME].value,
        }, follow=True)
        self.assertContains(approved, "请假已批准，本次实际取消 2 笔预约。")
        self.assertContains(approved, "本次批准实际取消 2 笔预约。")
        self.assertNotContains(approved, "光谱仪 A")
        self.assertCountEqual(LeaveReservationCancellation.objects.filter(leave=row).values_list(
            "reservation_id", flat=True,
        ), [first.pk, second.pk])

        owner = self.browser(self.mine)
        current = reverse("leave:detail", args=[self.lab.pk, row.pk])
        history = reverse("leave:history_detail", args=[row.pk])
        first_url = reverse("reservation:week", args=[self.lab.pk, first.equipment_id])
        second_url = reverse("reservation:week", args=[self.lab.pk, second.equipment_id])
        first_detail = owner.get(reverse("reservation:my_detail", args=[self.lab.pk, first.pk]))
        self.assertContains(first_detail, "这笔预约因请假获批而取消")
        self.assertContains(first_detail, f'href="{current}"')
        self.assertContains(first_detail, f'href="{first_url}"')
        week = owner.get(first_url)
        self.assertContains(week, "预约周视图")
        self.assertEqual(week.context["equipment"].pk, first.equipment_id)
        second_detail = owner.get(reverse("reservation:my_detail", args=[self.lab.pk, second.pk]))
        self.assertNotContains(second_detail, f'href="{second_url}"')
        for url in (current, history):
            response = owner.get(url)
            self.assertContains(response, "光谱仪 A")
            self.assertContains(response, "光谱仪 B")
            self.assertContains(response, timezone.localtime(first.start_at).strftime("%Y-%m-%d %H:%M"))
            self.assertContains(response, f'href="{first_url}"')
            self.assertNotContains(response, f'href="{second_url}"')
        self.assertEqual(leader.get(current).status_code, 404)
        self.assertEqual(owner.get(manager_url).status_code, 403)

        leave.cancel_future_leave(**self.args(row, self.mine))
        self.assertContains(owner.get(current), "原预约不会自动恢复")
        self.assertEqual(Reservation.objects.filter(pk__in=[first.pk, second.pk], status="CANCELLED").count(), 2)
        LabMembership.objects.filter(pk=self.member.pk).update(status="ENDED", ended_at=timezone.now(),
                                                             active_marker=None, end_reason="LEFT")
        LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.assertEqual(owner.get(current).status_code, 404)
        limited = owner.get(history)
        self.assertContains(limited, "光谱仪 A")
        self.assertNotContains(limited, first_url)
        self.assertNotContains(limited, second_url)

    def test_sole_approval_with_zero_cancellations_has_verifiable_receipt(self):
        leader = self.browser(self.review)
        url = reverse("leave:new", args=[self.lab.pk])
        leader.get(url)
        response = leader.post(url, {
            "csrfmiddlewaretoken": leader.cookies[settings.CSRF_COOKIE_NAME].value,
            "start_at": timezone.localtime(self.start).strftime("%Y-%m-%dT%H:%M"),
            "end_at": timezone.localtime(self.end).strftime("%Y-%m-%dT%H:%M"), "reason": "培训",
        }, follow=True)
        self.assertContains(response, "请假已免审批通过，本次实际取消 0 笔预约")
        self.assertContains(response, "本次批准实际取消 0 笔预约")
        self.assertEqual(LeaveRequest.objects.get().cancelled_reservation_count, 0)

    def test_rejoin_between_page_scope_and_rebooking_read_cannot_expose_a_live_link(self):
        booking = self.reservation("APPROVED", 2)
        row = self.submit()
        leave.approve_leave(**self.args(row))
        owner = self.browser(self.mine)
        slot = reverse("reservation:week", args=[self.lab.pk, booking.equipment_id])
        pages = [
            (reverse("leave:history_detail", args=[row.pk]), "AS `rebook_equipment_id`"),
            (reverse("reservation:my_detail", args=[self.lab.pk, booking.pk]), "AS `a` FROM `equipment_equipment`"),
        ]
        for page, projection in pages:
            with self.subTest(page=page):
                revoked = []

                def rejoin_before_select(execute, sql, params, many, context):
                    if not revoked and projection in sql:
                        revoked.append(self.member.pk)
                        LabMembership.objects.filter(pk=self.member.pk).update(
                            status="ENDED", active_marker=None, end_reason="LEFT", ended_at=timezone.now(),
                        )
                        LabMembership.objects.create(lab=self.lab, user=self.owner)
                    return execute(sql, params, many, context)

                with connection.execute_wrapper(rejoin_before_select):
                    response = owner.get(page)
                self.assertTrue(revoked)
                self.assertNotContains(response, slot)
                LabMembership.objects.filter(user=self.owner, lab=self.lab).exclude(pk=self.member.pk).update(
                    status="ENDED", active_marker=None, end_reason="LEFT", ended_at=timezone.now(),
                )
                LabMembership.objects.filter(pk=self.member.pk).update(
                    status="ACTIVE", active_marker=1, end_reason="", ended_at=None,
                )

    def test_backfill_requires_matching_success_audits_and_ignores_unverified_legacy_approvals(self):
        valid, incomplete = self.submit(), self.submit(start_at=self.end, end_at=self.end + minutes(30))
        first, second = self.reservation("PENDING", 10, 25), self.reservation("PENDING", 40, 55)
        leave.approve_leave(**self.args(valid))
        leave.approve_leave(**self.args(incomplete))
        LeaveReservationCancellation.objects.all().delete()
        LeaveRequest.objects.update(cancelled_reservation_count=None)
        AuditLog.objects.filter(target_type="RESERVATION", target_id=second.pk).delete()

        backfill = import_module("leave.migrations.0003_backfill_verified_cancellations").backfill
        with connection.schema_editor() as editor:
            backfill(apps, editor)
            backfill(apps, editor)
        valid.refresh_from_db()
        incomplete.refresh_from_db()
        self.assertEqual(valid.cancelled_reservation_count, 1)
        self.assertIsNone(incomplete.cancelled_reservation_count)
        self.assertEqual(LeaveReservationCancellation.objects.get().reservation_id, first.pk)
        response = self.browser(self.mine).get(reverse("leave:detail", args=[self.lab.pk, incomplete.pk]))
        self.assertContains(response, "暂无法核对实际取消数量")
        self.assertNotContains(response, "实际取消 0 笔")

    def test_backfill_declines_ambiguous_approval_and_outside_interval_even_with_matching_audit(self):
        first, second = self.submit(), self.submit(start_at=self.end, end_at=self.end + minutes(30))
        later = self.submit(start_at=self.end + minutes(30), end_at=self.end + minutes(60))
        self.reservation("PENDING", 10, 25)
        self.reservation("PENDING", 40, 55)
        changed = self.reservation("PENDING", 70, 85)
        with patch("leave.services.timezone.now", return_value=self.now):
            leave.approve_leave(**self.args(first))
            leave.approve_leave(**self.args(second))
        leave.approve_leave(**self.args(later))
        LeaveReservationCancellation.objects.all().delete()
        LeaveRequest.objects.update(cancelled_reservation_count=None)
        Reservation.objects.filter(pk=changed.pk).update(start_at=self.end + minutes(90),
            end_at=self.end + minutes(120), effective_end_at=self.end + minutes(120))
        with connection.schema_editor() as editor:
            import_module("leave.migrations.0003_backfill_verified_cancellations").backfill(apps, editor)
        self.assertFalse(LeaveRequest.objects.filter(cancelled_reservation_count__isnull=False).exists())
        self.assertFalse(LeaveReservationCancellation.objects.exists())

    def test_correct_leave_times_in_place_preserves_input_and_denial_audit(self):
        mine = self.browser(self.mine)
        url = reverse("leave:new", args=[self.lab.pk])
        mine.get(url)
        start = timezone.localtime(self.start).strftime("%Y-%m-%dT%H:%M")
        end = timezone.localtime(self.end).strftime("%Y-%m-%dT%H:%M")
        past = timezone.localtime(self.now - minutes(10)).strftime("%Y-%m-%dT%H:%M")
        fields = {"start_at": start, "end_at": end, "reason": self.private,
                  "csrfmiddlewaretoken": mine.cookies[settings.CSRF_COOKIE_NAME].value}
        for changes, field, message in (
            ({"start_at": end, "end_at": start}, "end_at", "结束时间须晚于开始时间。"),
            ({"start_at": past}, "start_at", "开始时间已到，请选择将来的时间。"),
        ):
            with self.subTest(field=field):
                submitted = fields | changes
                response = mine.post(url, submitted)
                self.assertEqual(response.status_code, 400)
                self.assertTemplateUsed(response, "leave/new.html")
                self.assertFormError(response.context["form"], field, message)
                for name in ("start_at", "end_at"):
                    self.assertContains(response, f'value="{submitted[name]}"', status_code=400)
                self.assertContains(response, "&lt;script&gt;private()&lt;/script&gt;", status_code=400)
        self.assertFalse(LeaveRequest.objects.exists())
        self.assertEqual(AuditLog.objects.filter(
            action="LEAVE_SUBMITTED", result="DENIED", reason_code="INVALID_INPUT",
        ).count(), 2)
        self.assertEqual(mine.post(url, fields).status_code, 302)
        overlap = mine.post(url, fields)
        self.assertEqual(overlap.status_code, 409)
        self.assertFormError(overlap.context["form"], "start_at", "这段时间与本人待审批或已批准的请假重叠，请调整时段。")
        self.assertEqual(LeaveRequest.objects.count(), 1)

    def test_pages_csrf_strict_fields_escaped_reason_and_target_revocation(self):
        mine, reviewer = self.browser(self.mine), self.browser(self.review)
        url = self.path + "new/"
        self.assertEqual(mine.get(url).status_code, 200)
        fields = dict(start_at=timezone.localtime(self.start).strftime("%Y-%m-%dT%H:%M"),
                      end_at=timezone.localtime(self.end).strftime("%Y-%m-%dT%H:%M"),
                      reason=self.private)
        self.assertEqual(mine.post(url, fields).status_code, 403)
        fields["csrfmiddlewaretoken"] = mine.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(mine.post(url, fields | {"status": "APPROVED"}).status_code, 400)
        self.assertFalse(LeaveRequest.objects.exists())
        response = mine.post(url, fields)
        self.assertEqual(response.status_code, 302)
        self.assertContains(mine.get(response.url), "&lt;script&gt;")
        row = LeaveRequest.objects.get()
        link = reverse("leave:review_detail", args=[self.lab.pk, row.pk])
        msg = Notification.objects.get()
        self.assertEqual(resolve_notification_target(account=self.leader, notification_id=msg.pk), link)
        self.assertNotContains(mine.get(link), "private", status_code=403)
        self.assertNotContains(reviewer.get(response.url), "private", status_code=404)
        self.assertContains(reviewer.get(link), "&lt;script&gt;")
        self.assertEqual(reviewer.head(link).status_code, 200)
        self.assertEqual(reviewer.get(link + "approve/").status_code, 405)
        self.assertEqual(reviewer.post(link + "approve/").status_code, 403)
        token = reviewer.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(reviewer.post(link + "approve/", {"csrfmiddlewaretoken": token}).status_code, 302)
        LabMembership.objects.filter(pk=self.chief.pk).update(role="MEMBER")
        self.assertIsNone(resolve_notification_target(account=self.leader, notification_id=msg.pk))
        self.assertEqual(reviewer.get(link).status_code, 403)
        LabMembership.objects.filter(pk=self.member.pk).update(
            status="ENDED", active_marker=None, ended_at=self.now,
        )
        LabMembership.objects.create(user=self.owner, lab=self.lab)
        self.assertEqual(mine.get(response.url).status_code, 404)
        history = reverse("leave:history_detail", args=[row.pk])
        self.assertEqual(reviewer.get(history).status_code, 404)
        self.assertNotContains(mine.get(history), "取消请假")
        self.assertContains(mine.get(history), "&lt;script&gt;")
        self.assertEqual(resolve_notification_target(
            account=self.owner, notification_id=Notification.objects.get(recipient=self.owner).pk,
        ), history)
