from dataclasses import replace
from datetime import timedelta
from threading import Event, Thread

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import ResourceNotFound, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Qualification
from .revocation import REVOKED_REASON, revoke_qualification


class QualificationRevocationReviewMySQLTests(BusinessMySQLTestCase):
    def test_foreign_locked_target_does_not_block_out_of_scope_rejection(self):
        from django.db import close_old_connections, transaction

        foreign_lab = Lab.objects.create(name="foreign lock", created_by=self.leader_user)
        foreign_member = LabMembership.objects.create(user=self.member_user, lab=foreign_lab)
        foreign_category = EquipmentCategory.objects.create(lab=foreign_lab, name="foreign")
        row = Qualification.objects.create(
            membership=foreign_member, category=foreign_category, status="ACTIVE", active_marker=1,
            valid_from=self.now - timedelta(days=1), granted_by=self.leader_user, granted_at=self.now,
            trainer="trainer", training_date=self.now.date(), training_evidence="private", training_version=1,
            lab_name_snapshot="foreign", category_name_snapshot="foreign",
        )
        locked, release, finished = Event(), Event(), Event()
        errors = []

        def hold():
            close_old_connections()
            try:
                with transaction.atomic():
                    Qualification.objects.select_for_update().get(pk=row.pk)
                    LabMembership.objects.select_for_update().get(pk=foreign_member.pk)
                    EquipmentCategory.objects.select_for_update().get(pk=foreign_category.pk)
                    locked.set()
                    if not release.wait(10):
                        raise RuntimeError("lock holder timed out")
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        def attempt():
            close_old_connections()
            try:
                with business_transaction():
                    with self.assertRaises(ResourceNotFound):
                        revoke_qualification(ctx=self.ctx, qualification_id=row.pk)
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()
                close_old_connections()

        holder = Thread(target=hold)
        worker = Thread(target=attempt)
        holder.start()
        try:
            self.assertTrue(locked.wait(5), "foreign connection never acquired the row lock")
            worker.start()
            self.assertTrue(finished.wait(3), "cross-lab rejection waited for the foreign row lock")
        finally:
            release.set()
            holder.join(10)
            if worker.ident is not None:
                worker.join(10)
        self.assertFalse(holder.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        row.refresh_from_db()
        self.assertEqual(row.status, "ACTIVE")
    def setUp(self):
        super().setUp()
        self.now = timezone.now().replace(microsecond=654321)
        self.member_user = User.objects.create(username="review-revoke-member")
        self.leader_user = User.objects.create(username="review-revoke-leader")
        self.lab = Lab.objects.create(name="Review revoke lab", created_by=self.leader_user)
        self.original_membership = LabMembership.objects.create(
            user=self.member_user, lab=self.lab,
        )
        self.leader_membership = LabMembership.objects.create(
            user=self.leader_user, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.ctx = OperationContext(
            self.leader_user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "review-revoke-request", "review-revoke-event", None,
        )

    def category(self, name):
        return EquipmentCategory.objects.create(lab=self.lab, name=name)

    def grant(self, membership, category_name):
        category = self.category(category_name)
        return Qualification.objects.create(
            membership=membership, category=category, status=Qualification.Status.ACTIVE,
            active_marker=1, valid_from=self.now - timedelta(days=3),
            expires_at=self.now + timedelta(days=30), granted_by=self.leader_user,
            granted_at=self.now - timedelta(days=3), trainer="trainer",
            training_date=(self.now - timedelta(days=3)).date(),
            training_evidence="private history evidence", training_version=1,
            lab_name_snapshot="original lab", category_name_snapshot="original category",
        )

    def end_membership(self, membership, *, at=None):
        membership.status = LabMembership.Status.ENDED
        membership.active_marker = None
        membership.ended_at = self.now if at is None else at
        membership.end_reason = "LEFT"
        membership.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))

    def revoke(self, row, *, ctx=None):
        target_ctx = ctx or self.ctx
        with business_transaction():
            lock_users(user_ids=(target_ctx.actor_id, row.membership.user_id))
            return revoke_qualification(ctx=target_ctx, qualification_id=row.pk)

    def test_ended_original_membership_rejects_legacy_active_qualification(self):
        legacy = self.grant(self.original_membership, "legacy-ended")
        self.end_membership(self.original_membership)
        with self.assertRaises(StateConflict):
            self.revoke(legacy)
        legacy.refresh_from_db()
        self.assertEqual(
            (legacy.status, legacy.active_marker, legacy.invalidated_at, legacy.invalidated_reason),
            ("ACTIVE", 1, None, ""),
        )
        self.assertEqual(legacy.training_evidence, "private history evidence")
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())

    def test_rejoined_new_membership_does_not_revalidate_old_ended_membership_grant(self):
        old_grant = self.grant(self.original_membership, "old-grant")
        self.end_membership(self.original_membership)
        new_membership = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        self.assertNotEqual(new_membership.pk, self.original_membership.pk)
        with self.assertRaises(StateConflict):
            self.revoke(old_grant)
        old_grant.refresh_from_db()
        new_membership.refresh_from_db()
        self.assertEqual(
            (old_grant.membership_id, old_grant.status, old_grant.active_marker),
            (self.original_membership.pk, "ACTIVE", 1),
        )
        self.assertEqual(new_membership.status, LabMembership.Status.ACTIVE)
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())

    def test_new_membership_qualification_revokes_without_touching_old_grant(self):
        old_grant = self.grant(self.original_membership, "old-grant")
        self.end_membership(self.original_membership)
        new_membership = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        new_grant = self.grant(new_membership, "new-grant")
        result = self.revoke(new_grant)
        self.assertTrue(result.changed)
        self.assertEqual(
            (result.qualification_id, result.status, result.invalidated_at, result.invalidated_reason),
            (new_grant.pk, "REVOKED", self.now, "REVOKED"),
        )
        new_grant.refresh_from_db()
        old_grant.refresh_from_db()
        self.assertEqual(
            (new_grant.status, new_grant.active_marker, new_grant.invalidated_reason),
            ("REVOKED", None, REVOKED_REASON),
        )
        self.assertEqual(
            (old_grant.membership_id, old_grant.status, old_grant.active_marker),
            (self.original_membership.pk, "ACTIVE", 1),
        )

    def test_disabled_target_account_with_active_membership_still_revokes(self):
        row = self.grant(self.original_membership, "disabled-target")
        self.member_user.is_active = False
        self.member_user.save(update_fields=("is_active",))
        result = self.revoke(row)
        self.assertTrue(result.changed)
        self.assertEqual((result.status, result.invalidated_reason), ("REVOKED", REVOKED_REASON))
        row.refresh_from_db()
        self.assertEqual(
            (row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
            ("REVOKED", None, self.now, "REVOKED"),
        )
        self.assertEqual(row.membership.status, LabMembership.Status.ACTIVE)

    def test_revoked_idempotent_receipt_keeps_first_fact_after_membership_ends(self):
        row = self.grant(self.original_membership, "revoked-history")
        with business_transaction():
            lock_users(user_ids=(self.leader_user.pk, self.member_user.pk))
            first = revoke_qualification(ctx=self.ctx, qualification_id=row.pk)
            self.assertTrue(first.changed)
            record_event(
                ctx=self.ctx, action=Action.QUALIFICATION_REVOKED,
                target_type="QUALIFICATION", target_id=row.pk, result=Result.SUCCESS,
                before_data={"status": "ACTIVE"},
                after_data={"status": "REVOKED", "invalidated_reason": "REVOKED"},
            )
        self.end_membership(self.original_membership, at=self.now + timedelta(minutes=1))
        later_ctx = replace(self.ctx, now=self.now + timedelta(minutes=10))
        second = self.revoke(row, ctx=later_ctx)
        self.assertFalse(second.changed)
        self.assertEqual(
            (second.qualification_id, second.status, second.invalidated_at, second.invalidated_reason),
            (row.pk, "REVOKED", self.now, "REVOKED"),
        )
        row.refresh_from_db()
        self.assertEqual(
            (row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
            ("REVOKED", None, self.now, "REVOKED"),
        )
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").count(), 1)
