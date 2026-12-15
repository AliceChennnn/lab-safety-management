"""M2.A9.1: real AUTH and ORG transactions, including both logout orders."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import connections, transaction

from accounts.models import User
from accounts.services import change_password, logout_current
from audit.models import AuditLog, Result
from audit.services import Action
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, ResourceNotFound, StateConflict
from common.models import SystemWriteLock
from common.transactions import business_transaction, lock_users
from org.models import LabJoinRequest, LabMembership
from org.permissions import require_lab_leader
from workflows import org
from workflows.test_org_mysql import OrgWorkflowFixture


class OrgRevocationTests(OrgWorkflowFixture):
    def setUp(self):
        super().setUp()
        self.request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)

    def approve(self, ctx):
        return org.approve_lab_join_request(
            request_ctx=ctx, lab_id=self.lab.pk, request_id=self.request.pk,
        )

    def compete(self, first, second, model, key, *, audits, error=None, advance=None):
        """Hold the real outer commit. Common transaction tests supply 1205 controls."""
        held, attempted, acquired, release = Event(), Event(), Event(), Event()
        existing = set(AuditLog.objects.values_list("pk", flat=True))
        ids = {}

        def worker(holder, operation):
            db = connections["default"]
            locked = False

            def observe(execute, sql, params, many, context):
                nonlocal locked
                match = (
                    "FOR UPDATE" in sql and db.ops.quote_name(model._meta.db_table) in sql
                    and key in params
                )
                if match and not holder:
                    attempted.set()
                result = execute(sql, params, many, context)
                if match:
                    locked = True
                    if not holder:
                        acquired.set()
                return result

            try:
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = 10")
                    cursor.execute("SELECT CONNECTION_ID()")
                    ids[holder] = cursor.fetchone()[0]
                commit = db.commit

                def pause_before_commit():
                    self.assertTrue(locked, "Missing expected locking read before commit")
                    held.set()
                    self.assertTrue(release.wait(15), "Commit barrier timed out")
                    return commit()

                with db.execute_wrapper(observe):
                    if holder:
                        with patch.object(db, "commit", side_effect=pause_before_commit):
                            return operation()
                    self.assertTrue(held.wait(10))
                    if error is None:
                        return operation()
                    with self.assertRaises(error):
                        operation()
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(worker, True, first)
            b = pool.submit(worker, False, second)
            try:
                self.assertTrue(held.wait(10))
                self.assertTrue(attempted.wait(10))
                self.assertNotEqual(ids[True], ids[False])
                self.assertFalse(acquired.wait(0.1))
                self.assertFalse(b.done())
                if advance:
                    advance()
            finally:
                release.set()
                try:
                    a.result(timeout=20)
                finally:
                    b.result(timeout=20)
        self.assertTrue(acquired.is_set())
        self.assertCountEqual(
            AuditLog.objects.exclude(pk__in=existing).values_list("request_id", flat=True),
            [ctx.request_id for ctx in audits],
        )

    def assert_denied(self, ctx, reason="AUTH_REQUIRED"):
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.action, log.result, log.reason_code),
                         (Action.LAB_JOIN_APPROVED, Result.DENIED, reason))
        actor = (None, ActorRole.ANONYMOUS) if reason == "AUTH_REQUIRED" else (
            ctx.actor_id, ActorRole.BUSINESS_USER
        )
        self.assertEqual((log.actor_id, log.actor_role), actor)
        self.assertEqual((log.scope, log.lab_id, log.target_type, log.target_id),
                         (Scope.PLATFORM, None, "", None))
        self.assertEqual((log.before_data, log.after_data, log.detail), (None, None, ""))

    def assert_auth_success(self, ctx, action):
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.actor_id, log.action, log.result), (ctx.actor_id, action, Result.SUCCESS))

    def assert_approved(self, ctx, *, logged_out=False):
        member = LabMembership.objects.get(user=self.applicant, lab=self.lab)
        self.assertEqual((member.role, member.status), (LabMembership.Role.MEMBER, LabMembership.Status.ACTIVE))
        self.assert_event(
            ctx, self.request, Action.LAB_JOIN_APPROVED, ActorRole.LEADER, [self.applicant.pk],
            "approved", approval={"created_membership_id": member.pk}, logged_out=logged_out,
        )
        self.assertEqual((self.request.reviewed_by_id, self.request.created_membership_id),
                         (ctx.actor_id, member.pk))

    def test_c01_logout_commits_before_waiting_join_approval(self):
        ctx = self.login(self.leader)
        logout = replace(ctx, request_id=uuid4().hex)
        before = self.business_snapshot()
        self.compete(lambda: logout_current(logout), lambda: self.approve(ctx),
                     User, self.leader.pk, audits=[logout, ctx], error=AuthRequired)
        self.assertFalse(Session.objects.filter(pk=ctx.session_key).exists())
        self.assertEqual(self.business_snapshot(), before)
        self.assert_auth_success(logout, Action.LOGOUT)
        self.assert_denied(ctx)

    def test_c02_join_approval_commits_before_waiting_logout(self):
        ctx = self.login(self.leader)
        logout = replace(ctx, request_id=uuid4().hex)
        self.compete(lambda: self.approve(ctx), lambda: logout_current(logout),
                     User, self.leader.pk, audits=[ctx, logout])
        self.assert_approved(ctx, logged_out=True)
        self.assert_auth_success(logout, Action.LOGOUT)
        self.request = LabJoinRequest.objects.create(
            lab=self.lab, applicant=User.objects.create_user(username="next"),
        )
        retry = replace(ctx, request_id=uuid4().hex)
        before = self.protected_snapshot()
        with self.assertRaises(AuthRequired):
            self.approve(retry)
        self.assert_denied(retry)
        self.assert_protected_state(before)

    def check_loss(self, changes, error, reason):
        self.second_leader()
        ctx = self.login(self.leader)
        membership = require_lab_leader(self.leader.pk, self.lab.pk)
        expected = self.protected_snapshot()
        row = next(row for row in expected["LabMembership"] if row["id"] == membership.pk)
        row.update(changes)

        def revoke():
            # Controlled fixture transition only. M3 lifecycle workflows are out of scope.
            with business_transaction():
                lock_users(user_ids=[self.leader.pk])
                LabMembership.objects.select_for_update().get(pk=membership.pk)
                LabMembership.objects.filter(pk=membership.pk).update(**changes)

        self.compete(revoke, lambda: self.approve(ctx), SystemWriteLock, 1, audits=[ctx], error=error)
        self.assert_protected_state(expected)
        self.assert_denied(ctx, reason)

    def test_c03_demoted_leader(self):
        self.check_loss({"role": LabMembership.Role.MEMBER}, AccessDenied, "PERMISSION_DENIED")

    def test_c03_ended_membership(self):
        self.check_loss({"status": LabMembership.Status.ENDED, "active_marker": None},
                        ResourceNotFound, "RESOURCE_NOT_FOUND")

    def test_c04_idle_deadline_while_waiting_for_request_lock(self):
        ctx = self.login(self.leader)
        session = Session.objects.get(pk=ctx.session_key)
        cutoff = datetime.fromisoformat(session.get_decoded()["last_activity_at"]) + timedelta(minutes=30)
        self.assertEqual(session.expire_date, cutoff)
        # Isolate idle validation from the physical Session expiry.
        Session.objects.filter(pk=session.pk).update(expire_date=cutoff + timedelta(minutes=1))
        before = self.protected_snapshot()

        def hold_request():
            with transaction.atomic():
                LabJoinRequest.objects.select_for_update().get(pk=self.request.pk)

        with patch("workflows.org_context.timezone") as clock:
            clock.now.return_value = cutoff - timedelta(seconds=1)

            def advance():
                clock.now.assert_not_called()
                clock.now.return_value = cutoff

            self.compete(hold_request, lambda: self.approve(ctx), LabJoinRequest, self.request.pk,
                         audits=[ctx], error=AuthRequired, advance=advance)
            clock.now.assert_called_once()
        self.assert_protected_state(before)
        self.assert_denied(ctx)

    def test_c05_password_change_revokes_waiting_session(self):
        secret = uuid4().hex
        self.leader.set_password(secret)
        self.leader.save(update_fields=["password"])
        change = self.login_with_password(self.leader, secret)
        ctx = self.login_with_password(self.leader, secret)
        self.assertTrue(change.session_key != ctx.session_key)
        version = self.leader.session_version
        before = self.business_snapshot()
        old = self.session_snapshot(ctx)
        self.compete(
            lambda: change_password(change, old_password=secret, new_password="Aa1" + uuid4().hex),
            lambda: self.approve(ctx), User, self.leader.pk, audits=[change, ctx], error=AuthRequired,
        )
        self.leader.refresh_from_db()
        self.assertEqual(self.leader.session_version, version + 1)
        self.assert_auth_success(change, Action.CHANGE_PASSWORD)
        self.assert_denied(ctx)
        if Session.objects.filter(pk=ctx.session_key).exists():
            self.assertTrue(self.session_snapshot(ctx) == old)
        retry = replace(change, request_id=uuid4().hex)
        with self.assertRaises(AuthRequired):
            self.approve(retry)
        self.assert_denied(retry)
        self.assertEqual(self.business_snapshot(), before)

    def test_c06_concurrent_approvals_have_one_durable_outcome(self):
        winner = self.login(self.leader)
        loser = self.login(self.second_leader())
        before = self.session_snapshot(loser)
        self.compete(lambda: self.approve(winner), lambda: self.approve(loser),
                     SystemWriteLock, 1, audits=[winner, loser], error=StateConflict)
        self.assert_approved(winner)
        self.assertTrue(self.session_snapshot(loser) == before)
        log = AuditLog.objects.get(request_id=loser.request_id)
        self.assertEqual((log.actor_id, log.actor_role, log.action, log.result, log.reason_code),
                         (loser.actor_id, ActorRole.LEADER, Action.LAB_JOIN_APPROVED,
                          Result.DENIED, "STATE_CONFLICT"))
        self.assertEqual((log.scope, log.lab_id, log.target_type, log.target_id),
                         (Scope.LAB, self.lab.pk, "LAB_JOIN_REQUEST", self.request.pk))
        self.assertEqual(AuditLog.objects.filter(action=Action.LAB_JOIN_APPROVED).count(), 2)
