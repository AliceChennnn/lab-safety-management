from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.db import connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext, RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from . import lifecycle
from . import services
from .models import LeaveRequest
from .selectors import has_approved_leave_conflict, list_my_leave_history

Status = LeaveRequest.Status


class LeaveWrites(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(LeaveRequest, LabMembership, User)
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.start = self.now + timedelta(minutes=5)
        self.end = self.start + timedelta(minutes=10)
        self.actor = User.objects.create_user(username="member")
        self.leader = User.objects.create_user(username="leader")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Materials", created_by=self.leader)
        self.other = Lab.objects.create(name="Other", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.actor, lab=self.lab)
        self.away = LabMembership.objects.create(user=self.actor, lab=self.other)
        for lab in (self.lab, self.other):
            LabMembership.objects.create(user=self.leader, lab=lab, role=LabMembership.Role.LEADER)
        self.ctx = self.session(self.actor)
        self.reviewer = self.session(self.leader)
        self.system = system_context(
            now=self.now, scope=Scope.LAB, lab_id=self.lab.pk, event_key="expiry",
        )

    def session(self, user):
        session = SessionStore()
        session.update(dict(user_id=user.pk, session_version=user.session_version,
                            last_activity_at=self.now.isoformat()))
        session.create()
        return RequestContext(user.pk, session.session_key, "leave", None)

    def context(self, actor, role, lab=None):
        return OperationContext(
            actor.pk, role, Scope.LAB if lab else Scope.PLATFORM,
            lab.pk if lab else None, self.now, "request", "trigger", None,
        )

    def submit(self, **overrides):
        fields = dict(ctx=self.ctx, lab_id=self.lab.pk, membership_id=self.member.pk,
                      start_at=self.start, end_at=self.end, reason=" private ")
        return services.submit_manual_leave(**(fields | overrides))

    def row(self, status=Status.APPROVED, member=None, start=None, cutoff=None):
        return LeaveRequest.objects.create(
            membership=member or self.member, status=status, start_at=start or self.start,
            end_at=self.end, effective_end_at=cutoff or self.end, reason="private",
            lab_name_snapshot=self.lab.name, approval_method=LeaveRequest.ApprovalMethod.MANUAL,
        )

    def target(self, row, ctx=None):
        return dict(ctx=ctx or self.ctx, lab_id=self.lab.pk, leave_id=row.pk)

    def test_create_and_conflicts(self):
        with business_transaction(), patch("leave.services.timezone.now", return_value=self.now):
            row = self.submit()
            self.assertEqual(
                (row.membership_id, row.start_at, row.end_at, row.effective_end_at,
                 row.lab_name_snapshot, row.created_at, row.reason, row.status, row.approval_method),
                (self.member.pk, self.start, self.end, self.end, self.lab.name,
                 self.now, "private", Status.PENDING, "MANUAL"),
            )
            with self.assertRaises(StateConflict):
                self.submit(start_at=self.start + timedelta(minutes=1))
            self.submit(start_at=self.end, end_at=self.end + timedelta(minutes=1))
            self.submit(lab_id=self.other.pk, membership_id=self.away.pk)
            self.assertFalse(has_approved_leave_conflict(
                membership_id=self.member.pk, start_at=self.start, end_at=self.end, now=self.now,
            ))

    def test_invalid_input_and_approved_overlap(self):
        with business_transaction(), patch("leave.services.timezone.now", return_value=self.now):
            for values in (
                dict(start_at=self.now), dict(start_at=self.now - timedelta(minutes=1)),
                dict(end_at=self.start), dict(end_at=self.now),
                dict(start_at=self.start.replace(tzinfo=None)),
                dict(start_at=self.start.replace(second=1)), dict(end_at=self.end.replace(microsecond=1)),
                dict(reason=" "), dict(reason="x" * 501), dict(membership_id=True),
            ):
                with self.subTest(values=values), self.assertRaises(InvalidInput):
                    self.submit(**values)
            with self.assertRaises(TypeError):
                self.submit(status=Status.APPROVED)
            self.assertFalse(LeaveRequest.objects.exists())
            self.row()
            with self.assertRaises(StateConflict):
                self.submit()

    def test_scope_and_session(self):
        with business_transaction():
            with self.assertRaises(ResourceNotFound):
                self.submit(membership_id=self.away.pk)
            with self.assertRaises(AccessDenied):
                self.submit(ctx=self.session(self.admin))
            User.objects.filter(pk=self.actor.pk).update(session_version=99)
            with self.assertRaises(AuthRequired):
                self.submit()
            Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
            with self.assertRaises(ResourceNotFound):
                self.submit(ctx=self.reviewer, membership_id=LabMembership.objects.get(
                    user=self.leader, lab=self.lab,
                ).pk)

    def test_review_and_sole_leader(self):
        leader = LabMembership.objects.get(user=self.leader, lab=self.lab)
        with business_transaction():
            with self.assertRaises(StateConflict):
                self.submit(ctx=self.reviewer, membership_id=leader.pk)
            self.assertFalse(LeaveRequest.objects.exists())
            pending = self.submit()
            with self.assertRaises(AccessDenied):
                services.reject_leave(**self.target(pending), review_reason="no")
            with self.assertRaises(ResourceNotFound):
                services.withdraw_leave(**self.target(pending, self.reviewer))
            args = self.target(pending, self.reviewer)
            with self.assertRaises(InvalidInput):
                services.reject_leave(**args, review_reason=" ")
            with self.assertRaises(ResourceNotFound):
                services.reject_leave(**(args | dict(lab_id=self.other.pk)), review_reason="no")
            result = services.reject_leave(**args, review_reason=" no ")
            self.assertEqual((result.status, result.reviewed_by_id, result.review_reason),
                             (Status.REJECTED, self.leader.pk, "no"))
            self.assertIsNotNone(result.reviewed_at)
            with self.assertRaises(StateConflict):
                services.withdraw_leave(**self.target(result))
            LabMembership.objects.filter(pk=self.member.pk).update(role=LabMembership.Role.LEADER)
            old = self.submit(ctx=self.reviewer, membership_id=leader.pk)
            LabMembership.objects.filter(pk=self.member.pk).update(role=LabMembership.Role.MEMBER)
            with self.assertRaises(AccessDenied):
                services.reject_leave(**self.target(old, self.reviewer), review_reason="no")
            self.assertEqual(services.withdraw_leave(**self.target(old, self.reviewer)).status,
                             Status.WITHDRAWN)

    def test_cancel_and_early_end(self):
        with business_transaction(), patch("leave.services.timezone.now", return_value=self.now):
            future = self.row()
            with self.assertRaises(StateConflict):
                services.end_leave_early(**self.target(future))
            cancelled = lifecycle.cancel_future_leave(**self.target(future))
            self.assertEqual((cancelled.status, cancelled.effective_end_at, cancelled.terminated_at,
                              cancelled.termination_reason),
                             (Status.CANCELLED, self.start, self.now, "OWNER_CANCELLED"))
            for start in (self.now, self.now - timedelta(minutes=1)):
                active = self.row(start=start)
                with self.assertRaises(StateConflict):
                    lifecycle.cancel_future_leave(**self.target(active))
                result = services.end_leave_early(**self.target(active))
                self.assertEqual((result.status, result.start_at, result.end_at,
                                  result.effective_end_at, result.terminated_at, result.termination_reason),
                                 (Status.COMPLETED, start, self.end, self.now, self.now, "EARLY_END"))
                with self.assertRaises(StateConflict):
                    services.end_leave_early(**self.target(active))

    def test_human_denials_do_not_disclose_leave_before_authorization(self):
        own = self.row(Status.PENDING)
        foreign = self.row(Status.PENDING, self.away)
        peer = self.row(Status.PENDING, LabMembership.objects.get(user=self.leader, lab=self.lab))
        missing = max(own.pk, foreign.pk, peer.pk) + 1
        before = list(LeaveRequest.objects.order_by("pk").values())
        admin = self.session(self.admin)
        cases = (
            (self.ctx, services.reject_leave, AccessDenied),
            (admin, services.withdraw_leave, AccessDenied),
            (admin, services.reject_leave, AccessDenied),
        )
        for phase in ("valid", "revoked"):
            if phase == "revoked":
                User.objects.filter(pk__in=[self.actor.pk, self.admin.pk]).update(session_version=99)
                cases += ((self.ctx, services.withdraw_leave, AuthRequired),)
            for ctx, operation, denial in cases:
                reason = {"review_reason": "no"} if operation is services.reject_leave else {}
                for pk in (own.pk, peer.pk, foreign.pk, missing):
                    with self.subTest(phase=phase, actor=ctx.actor_id, operation=operation, pk=pk):
                        expected = AuthRequired if phase == "revoked" else denial
                        with business_transaction(), self.assertRaises(expected):
                            operation(ctx=ctx, lab_id=self.lab.pk, leave_id=pk, **reason)
        for pk in (foreign.pk, missing):
            with business_transaction(), self.assertRaises(ResourceNotFound):
                services.reject_leave(ctx=self.reviewer, lab_id=self.lab.pk, leave_id=pk, review_reason="no")
        self.assertEqual(list(LeaveRequest.objects.order_by("pk").values()), before)

    def test_user_savepoint_rolls_back_real_write_but_commits_prior_expiry(self):
        due = self.row(Status.PENDING, start=self.now)
        future = self.row(Status.PENDING)
        with business_transaction() as receipt:
            lock_users(user_ids=[self.actor.pk])
            self.assertEqual(services.synchronize_due_leaves(ctx=self.system, leave_ids=[due.pk]), {due.pk})
            written = False
            with self.assertRaises(StateConflict), business_savepoint():
                services.withdraw_leave(**self.target(future))
                future.refresh_from_db()
                self.assertEqual(future.status, Status.WITHDRAWN)
                written = True
                # A second withdrawal is a real expected business refusal.
                services.withdraw_leave(**self.target(future))
            self.assertTrue(written)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        due.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(due.status, Status.EXPIRED)
        self.assertEqual(future.status, Status.PENDING)

    def test_due_and_refusal_commit_separately(self):
        pending = self.row(Status.PENDING, start=self.now)
        ended = self.row(start=self.now - timedelta(minutes=1), cutoff=self.now)
        other = self.row(Status.PENDING, self.away, self.now)
        omitted = self.row(Status.PENDING, start=self.now)
        future = self.row(Status.PENDING)
        ids = [pending.pk, ended.pk, other.pk, future.pk, pending.pk]
        with business_transaction(), patch("leave.services.timezone.now", return_value=self.now):
            lock_users(user_ids=[self.actor.pk])
            with self.assertRaises(StateConflict):
                services.end_leave_early(**self.target(ended))
            with self.assertRaises(StateConflict):
                services.withdraw_leave(**self.target(pending))
            with self.assertRaises(AccessDenied):
                services.synchronize_due_leaves(
                    ctx=self.context(self.leader, ActorRole.LEADER, self.lab), leave_ids=ids,
                )
            for expected in ({pending.pk, ended.pk}, set()):
                self.assertEqual(services.synchronize_due_leaves(ctx=self.system, leave_ids=ids), expected)
            with self.assertRaises(StateConflict):
                services.withdraw_leave(**self.target(pending))
        for row, status in ((pending, Status.EXPIRED), (ended, Status.COMPLETED),
                            (other, Status.PENDING), (omitted, Status.PENDING), (future, Status.PENDING)):
            row.refresh_from_db()
            self.assertEqual(row.status, status)
            self.assertIsNone(row.terminated_at)

    def test_disabled_user(self):
        pending = self.row(Status.PENDING)
        away = self.row(Status.PENDING, self.away)
        approved = self.row()
        ctx = self.context(self.admin, ActorRole.PLATFORM_ADMIN)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.admin.pk])
            with self.assertRaises(AccessDenied):
                lifecycle.cancel_disabled_user_pending(ctx=ctx, user_id=self.actor.pk)
            User.objects.filter(pk=self.actor.pk).update(is_active=False)
            for expected in ({pending.pk, away.pk}, set()):
                self.assertEqual(lifecycle.cancel_disabled_user_pending(
                    ctx=ctx, user_id=self.actor.pk,
                ).changed_ids, expected)
            with self.assertRaises(AuthRequired):
                self.submit()
        approved.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual((approved.status, approved.effective_end_at), (Status.APPROVED, self.end))
        self.assertEqual((pending.status, pending.termination_reason, pending.terminated_at),
                         (Status.CANCELLED, "ACCOUNT_DISABLED", self.now))

    def test_exit_rejoin_and_lab_archive(self):
        old = self.row(start=self.now - timedelta(minutes=1))
        pending = self.row(Status.PENDING)
        other = self.row(member=self.away)
        ctx = self.context(self.actor, ActorRole.MEMBER, self.lab)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.admin.pk])
            LabMembership.objects.filter(pk=self.member.pk).update(
                status=LabMembership.Status.ENDED, active_marker=None, ended_at=self.now, end_reason="LEFT",
            )
            new = LabMembership.objects.create(user=self.actor, lab=self.lab)
            fresh = self.submit(membership_id=new.pk)
            with self.assertRaises(ResourceNotFound):
                services.withdraw_leave(**self.target(pending))
            for expected in ({old.pk, pending.pk}, set()):
                self.assertEqual(lifecycle.terminate_membership_leaves(
                    ctx=ctx, membership_id=self.member.pk,
                ).changed_ids, expected)
            old.refresh_from_db()
            self.assertEqual((old.status, old.effective_end_at, old.termination_reason),
                             (Status.TERMINATED, self.now, "MEMBER_EXIT"))
            admin = self.context(self.admin, ActorRole.PLATFORM_ADMIN, self.lab)
            Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED, archived_at=self.now)
            with self.assertRaises(AccessDenied):
                lifecycle.terminate_lab_leaves(ctx=admin, lab_id=self.other.pk)
            for expected in ({fresh.pk}, set()):
                self.assertEqual(lifecycle.terminate_lab_leaves(ctx=admin, lab_id=self.lab.pk).changed_ids, expected)
            fresh.refresh_from_db()
            self.assertEqual((fresh.status, fresh.effective_end_at, fresh.terminated_at),
                             (Status.TERMINATED, self.start, self.now))
            other.refresh_from_db()
            self.assertEqual(other.status, Status.APPROVED)

    def test_removed_member_and_wrong_scope(self):
        row = self.row(Status.PENDING)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.leader.pk])
            LabMembership.objects.filter(pk=self.member.pk).update(
                status=LabMembership.Status.ENDED, active_marker=None, ended_at=self.now, end_reason="REMOVED",
            )
            for lab in (self.other, self.lab):
                ctx = self.context(self.leader, ActorRole.LEADER, lab)
                if lab == self.other:
                    with self.assertRaises(AccessDenied):
                        lifecycle.terminate_membership_leaves(ctx=ctx, membership_id=self.member.pk)
                else:
                    self.assertEqual(lifecycle.terminate_membership_leaves(
                        ctx=ctx, membership_id=self.member.pk,
                    ).changed_ids, {row.pk})
        row.refresh_from_db()
        self.assertEqual((row.status, row.termination_reason), (Status.TERMINATED, "MEMBER_REMOVED"))

    def test_due_before_disable_and_no_repeat(self):
        expired = self.row(Status.PENDING, start=self.now)
        completed = self.row(start=self.now - timedelta(minutes=2), cutoff=self.now)
        cancelled = self.row(Status.PENDING)
        kept = self.row()
        ctx = self.context(self.admin, ActorRole.PLATFORM_ADMIN)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.admin.pk])
            User.objects.filter(pk=self.actor.pk).update(is_active=False)
            result = lifecycle.cancel_disabled_user_pending(ctx=ctx, user_id=self.actor.pk)
            self.assertEqual(result.due_ids, {expired.pk, completed.pk})
            self.assertEqual(result.changed_ids, {cancelled.pk})
            repeat = lifecycle.cancel_disabled_user_pending(ctx=ctx, user_id=self.actor.pk)
            self.assertFalse(repeat.due_ids or repeat.changed_ids)
        for row, status in ((expired, Status.EXPIRED), (completed, Status.COMPLETED), (kept, Status.APPROVED)):
            cutoff = row.effective_end_at
            row.refresh_from_db()
            self.assertEqual((row.status, row.effective_end_at, row.terminated_at), (status, cutoff, None))

    def test_history_across_exit_without_leaking_other_applications(self):
        pending = self.row(Status.PENDING, start=self.now)
        rejected = self.row(Status.REJECTED)
        rejected.review_reason = "review"
        rejected.save()
        self.row(member=LabMembership.objects.get(user=self.leader, lab=self.lab))
        ctx = self.context(self.actor, ActorRole.MEMBER, self.lab)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk])
            LabMembership.objects.filter(pk=self.member.pk).update(
                status="ENDED", active_marker=None, ended_at=self.now, end_reason="LEFT",
            )
            with self.assertRaises(AccessDenied):
                lifecycle.terminate_membership_leaves(ctx=self.context(
                    self.leader, ActorRole.LEADER, self.lab,
                ), membership_id=self.member.pk)
            result = lifecycle.terminate_membership_leaves(ctx=ctx, membership_id=self.member.pk)
            self.assertEqual(result.due_ids, {pending.pk})
            self.assertFalse(result.changed_ids)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", name="renamed")
        rows = {r["id"]: r for r in list_my_leave_history(ctx=self.ctx)}
        self.assertEqual(set(rows), {pending.pk, rejected.pk})
        self.assertEqual(rows[pending.pk]["status"], Status.EXPIRED)
        self.assertEqual(rows[rejected.pk], dict(
            id=rejected.pk, lab_name_snapshot=self.lab.name, start_at=self.start, end_at=self.end,
            effective_end_at=self.end, status=Status.REJECTED, reason="private",
            reviewed_at=None, review_reason="review",
        ))
        User.objects.filter(pk=self.actor.pk).update(is_active=False)
        with self.assertRaises(AuthRequired):
            list_my_leave_history(ctx=self.ctx)

    def test_no_other_effective_reviewer(self):
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        with business_transaction(), self.assertRaises(StateConflict):
            self.submit()
        self.assertFalse(LeaveRequest.objects.exists())

    def test_lock_and_rollback(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.submit()
        with self.assertRaises(RuntimeError), business_transaction():
            self.submit()
            raise RuntimeError("downstream failure")
        self.assertFalse(LeaveRequest.objects.exists())

    def test_concurrent_submit(self):
        barrier = Barrier(2)

        def attempt():
            try:
                connection.ensure_connection()
                thread_id = connection.connection.thread_id()
                barrier.wait(timeout=10)
                with business_transaction():
                    self.submit()
                return thread_id, "created"
            except StateConflict:
                return thread_id, "conflict"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(attempt) for _ in range(2)]
            first, second = [future.result(timeout=30) for future in results]
        self.assertNotEqual(first[0], second[0])
        self.assertEqual({first[1], second[1]}, {"created", "conflict"})
        self.assertEqual(LeaveRequest.objects.count(), 1)
