from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connection
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, StateConflict
from common.transactions import business_savepoint, business_transaction
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .lifecycle import expire_qualifications
from .models import Qualification
from .selectors import list_due_qualification_ids


class QualificationExpiryTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now().replace(microsecond=0)
        self.user = User.objects.create(username="expiry-member")
        self.leader = User.objects.create(username="expiry-leader")
        self.lab = Lab.objects.create(name="expiry-lab", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        self.leader_member = LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.system = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk, self.now, "req", "event", None,
        )

    def category(self, name, lab=None):
        return EquipmentCategory.objects.create(lab=lab or self.lab, name=name)

    def grant(self, member, category, *, expires=None, status="ACTIVE", snapshot="snapshot"):
        return Qualification.objects.create(
            membership=member,
            category=category,
            status=status,
            active_marker=1 if status == "ACTIVE" else None,
            valid_from=self.now - timedelta(days=5),
            expires_at=expires,
            granted_by=self.leader,
            granted_at=self.now - timedelta(days=5),
            trainer="trainer",
            training_date=(self.now - timedelta(days=5)).date(),
            training_evidence=snapshot,
            training_version=1,
            lab_name_snapshot="lab snapshot",
            category_name_snapshot="category snapshot",
        )

    def snapshot_of(self, row):
        return (
            row.status,
            row.active_marker,
            row.invalidated_at,
            row.invalidated_reason or None,
        )

    def test_candidate_query_bounds_order_cursor_limit_and_lab_scope(self):
        first = self.grant(self.member, self.category("first"), expires=self.now)
        second = self.grant(self.member, self.category("second"), expires=self.now - timedelta(hours=1))
        third = self.grant(self.member, self.category("third"), expires=self.now - timedelta(seconds=1))
        future = self.grant(self.member, self.category("future"), expires=self.now + timedelta(seconds=1))
        permanent = self.grant(self.member, self.category("permanent"), expires=None)
        revoked = self.grant(self.member, self.category("revoked"), expires=self.now, status="REVOKED")
        invalidated = self.grant(
            self.member, self.category("invalidated"), expires=self.now, status="INVALIDATED",
        )
        superseded = self.grant(
            self.member, self.category("superseded"), expires=self.now, status="SUPERSEDED",
        )
        other_lab = Lab.objects.create(name="other-lab", created_by=self.leader)
        other_member = LabMembership.objects.create(user=self.user, lab=other_lab)
        other = self.grant(
            other_member, self.category("other", other_lab), expires=self.now - timedelta(seconds=1),
        )

        self.assertEqual(
            list_due_qualification_ids(now=self.now, lab_id=self.lab.pk),
            [first.pk, second.pk, third.pk],
        )
        self.assertEqual(list_due_qualification_ids(now=self.now, limit=2), [first.pk, second.pk])
        self.assertEqual(
            list_due_qualification_ids(
                now=self.now, lab_id=self.lab.pk, after_id=second.pk, limit=2,
            ),
            [third.pk],
        )
        self.assertEqual(list_due_qualification_ids(now=self.now), [first.pk, second.pk, third.pk, other.pk])
        self.assertEqual(list_due_qualification_ids(now=self.now, lab_id=other_lab.pk), [other.pk])
        self.assertNotIn(future.pk, list_due_qualification_ids(now=self.now, limit=100))
        self.assertNotIn(permanent.pk, list_due_qualification_ids(now=self.now, limit=100))
        self.assertNotIn(revoked.pk, list_due_qualification_ids(now=self.now, limit=100))
        self.assertNotIn(invalidated.pk, list_due_qualification_ids(now=self.now, limit=100))
        self.assertNotIn(superseded.pk, list_due_qualification_ids(now=self.now, limit=100))
        self.assertEqual(list_due_qualification_ids(now=self.now - timedelta(days=10)), [])

    def test_candidate_query_includes_archived_lab_ended_membership_and_disabled_account(self):
        row = self.grant(self.member, self.category("historical"), expires=self.now - timedelta(minutes=1))
        self.lab.status = "ARCHIVED"
        self.lab.archived_at = self.now
        self.lab.save(update_fields=["status", "archived_at"])
        self.member.status = "ENDED"
        self.member.active_marker = None
        self.member.ended_at = self.now
        self.member.end_reason = "LEFT"
        self.member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        self.assertEqual(list_due_qualification_ids(now=self.now, lab_id=self.lab.pk), [row.pk])
        self.assertEqual(list_due_qualification_ids(now=self.now), [row.pk])

    def test_candidate_query_validates_inputs(self):
        valid = dict(now=self.now, lab_id=self.lab.pk, after_id=0, limit=100)
        bad_values = (
            {"now": timezone.now().replace(tzinfo=None)},
            {"now": "2026-01-01T00:00:00Z"},
            {"lab_id": 0},
            {"lab_id": True},
            {"lab_id": 2**63},
            {"after_id": -1},
            {"after_id": True},
            {"after_id": 2**63},
            {"limit": 0},
            {"limit": True},
            {"limit": 2**63},
        )
        for changes in bad_values:
            with self.subTest(changes=changes), self.assertRaises(InvalidInput):
                list_due_qualification_ids(**(valid | changes))

    def test_materialize_due_only_preserves_history_and_is_idempotent(self):
        due_early = self.grant(
            self.member, self.category("due-early"), expires=self.now - timedelta(hours=2),
            snapshot="private-training-evidence",
        )
        due_boundary = self.grant(self.member, self.category("due-boundary"), expires=self.now)
        future = self.grant(self.member, self.category("future"), expires=self.now + timedelta(seconds=1))
        permanent = self.grant(self.member, self.category("permanent"), expires=None)
        revoked = self.grant(self.member, self.category("revoked"), expires=self.now, status="REVOKED")
        invalidated = self.grant(
            self.member, self.category("invalidated"), expires=self.now, status="INVALIDATED",
        )
        superseded = self.grant(
            self.member, self.category("superseded"), expires=self.now, status="SUPERSEDED",
        )
        other_lab = Lab.objects.create(name="other-lab", created_by=self.leader)
        other_member = LabMembership.objects.create(user=self.user, lab=other_lab)
        other = self.grant(other_member, self.category("other", other_lab), expires=self.now)

        before_terminal = {row.pk: self.snapshot_of(row) for row in (revoked, invalidated, superseded, future, permanent, other)}
        with business_transaction():
            changed = expire_qualifications(
                ctx=self.system,
                qualification_ids=[
                    future.pk, revoked.pk, due_boundary.pk, permanent.pk,
                    due_early.pk, other.pk, 2**62,
                ],
            )
            self.assertEqual(changed, [due_early.pk, due_boundary.pk])
            self.assertEqual(expire_qualifications(ctx=self.system, qualification_ids=[due_early.pk]), [])
        for row in (due_early, due_boundary):
            row.refresh_from_db()
            self.assertEqual(row.status, Qualification.Status.EXPIRED)
            self.assertIsNone(row.active_marker)
            self.assertEqual(row.invalidated_at, row.expires_at)
            self.assertEqual(row.invalidated_reason, "EXPIRED")
            self.assertEqual(row.training_evidence, "private-training-evidence" if row == due_early else "snapshot")
            self.assertEqual(row.lab_name_snapshot, "lab snapshot")
            self.assertEqual(row.category_name_snapshot, "category snapshot")
            self.assertEqual(row.granted_by_id, self.leader.pk)
        for row in (revoked, invalidated, superseded, future, permanent, other):
            row.refresh_from_db()
            self.assertEqual(self.snapshot_of(row), before_terminal[row.pk])
        self.assertEqual(
            list_due_qualification_ids(now=self.now, lab_id=self.lab.pk),
            [],
        )
        self.assertEqual(
            list_due_qualification_ids(now=self.now + timedelta(seconds=1), lab_id=self.lab.pk),
            [future.pk],
        )

    def test_materialize_archived_lab_ended_membership_and_disabled_account(self):
        row = self.grant(self.member, self.category("historical"), expires=self.now - timedelta(minutes=1))
        self.lab.status = "ARCHIVED"
        self.lab.archived_at = self.now
        self.lab.save(update_fields=["status", "archived_at"])
        self.member.status = "ENDED"
        self.member.active_marker = None
        self.member.ended_at = self.now
        self.member.end_reason = "LEFT"
        self.member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        with business_transaction():
            changed = expire_qualifications(ctx=self.system, qualification_ids=[row.pk])
            self.assertEqual(changed, [row.pk])
        row.refresh_from_db()
        self.assertEqual(row.status, Qualification.Status.EXPIRED)
        self.assertIsNone(row.active_marker)
        self.assertEqual(row.invalidated_at, self.now - timedelta(minutes=1))
        self.assertEqual(row.invalidated_reason, "EXPIRED")

    def test_materialize_rejects_wrong_context_and_bad_ids(self):
        row = self.grant(self.member, self.category("row"), expires=self.now)
        wrong_contexts = (
            OperationContext(self.user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk, self.now, "req", "event", None),
            OperationContext(self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, self.now, "req", "event", None),
            OperationContext(None, ActorRole.SYSTEM, Scope.PLATFORM, None, self.now, "req", "event", None),
        )
        for ctx in wrong_contexts:
            with self.subTest(ctx=ctx), business_transaction(), self.assertRaises(AccessDenied):
                expire_qualifications(ctx=ctx, qualification_ids=[row.pk])
        with self.assertRaises(InvalidInput):
            expire_qualifications(ctx=None, qualification_ids=[row.pk])
        for bad_ids in (None, row.pk, "1", {True}, {0}, {-1}, {2**63}, {"1"}, [row.pk, None]):
            with self.subTest(bad_ids=bad_ids), business_transaction(), self.assertRaises(InvalidInput):
                expire_qualifications(ctx=self.system, qualification_ids=bad_ids)
        with business_transaction():
            self.assertEqual(expire_qualifications(ctx=self.system, qualification_ids=[]), [])
        row.refresh_from_db()
        self.assertEqual(self.snapshot_of(row), ("ACTIVE", 1, None, None))

    def test_materialize_fails_closed_on_cross_lab_category_without_partial_change(self):
        first = self.grant(self.member, self.category("good"), expires=self.now)
        other_lab = Lab.objects.create(name="other-lab", created_by=self.leader)
        malformed = self.grant(self.member, self.category("bad", other_lab), expires=self.now)

        with business_transaction():
            with self.assertRaises(StateConflict):
                expire_qualifications(ctx=self.system, qualification_ids=[first.pk, malformed.pk])
        first.refresh_from_db()
        malformed.refresh_from_db()
        self.assertEqual(self.snapshot_of(first), ("ACTIVE", 1, None, None))
        self.assertEqual(self.snapshot_of(malformed), ("ACTIVE", 1, None, None))

    def test_outer_transaction_rollback_reverts_materialized_expiry(self):
        row = self.grant(self.member, self.category("rollback"), expires=self.now)
        with self.assertRaises(RuntimeError):
            with business_transaction():
                self.assertEqual(expire_qualifications(ctx=self.system, qualification_ids=[row.pk]), [row.pk])
                raise RuntimeError("rollback")
        row.refresh_from_db()
        self.assertEqual(self.snapshot_of(row), ("ACTIVE", 1, None, None))

    def test_expiry_before_rejected_savepoint_survives_outer_commit(self):
        row = self.grant(self.member, self.category("independent"), expires=self.now)
        with business_transaction():
            self.assertEqual(expire_qualifications(ctx=self.system, qualification_ids=[row.pk]), [row.pk])
            with self.assertRaises(StateConflict):
                with business_savepoint():
                    raise StateConflict()
        row.refresh_from_db()
        self.assertEqual(row.status, Qualification.Status.EXPIRED)
        self.assertIsNone(row.active_marker)

    def test_concurrent_materialization_changes_once_on_separate_connections(self):
        row = self.grant(self.member, self.category("concurrent"), expires=self.now)
        barrier = Barrier(2)

        def attempt():
            try:
                connection.ensure_connection()
                thread_id = connection.connection.thread_id()
                barrier.wait(timeout=10)
                with business_transaction():
                    changed = expire_qualifications(ctx=self.system, qualification_ids=[row.pk])
                return thread_id, tuple(changed)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt) for _ in range(2)]
            results = [future.result(timeout=30) for future in futures]
        self.assertNotEqual(results[0][0], results[1][0])
        self.assertEqual(sorted(result[1] for result in results), [(), (row.pk,)])
        row.refresh_from_db()
        self.assertEqual(row.status, Qualification.Status.EXPIRED)
        self.assertIsNone(row.active_marker)