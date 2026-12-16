from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .lifecycle import expire_membership_qualifications, invalidate_ended_membership_qualifications
from .models import Qualification, QualificationRequest


class MembershipLifecycleTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.user = User.objects.create(username="lifecycle-member")
        self.leader = User.objects.create(username="lifecycle-leader")
        self.lab = Lab.objects.create(name="lab", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.user, lab=self.lab)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.ctx = OperationContext(self.user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
                                    self.now, "req", "event", None)

    def category(self, name, lab=None):
        return EquipmentCategory.objects.create(lab=lab or self.lab, name=name)

    def grant(self, member, category, *, expires=None, status="ACTIVE"):
        return Qualification.objects.create(
            membership=member, category=category, status=status,
            active_marker=1 if status == "ACTIVE" else None,
            valid_from=self.now - timedelta(days=5), expires_at=expires,
            granted_by=self.leader, granted_at=self.now - timedelta(days=5), trainer="trainer",
            training_date=(self.now - timedelta(days=5)).date(), training_evidence="private",
            training_version=1, lab_name_snapshot="old lab", category_name_snapshot="old category",
        )

    def request(self, member, category):
        return QualificationRequest.objects.create(
            requested_by=member.user, beneficiary_membership=member, category=category,
            trainer="trainer", training_date=self.now.date(), training_evidence="private", expected_training_version=1,
        )

    def end(self, reason="LEFT"):
        self.member.status = "ENDED"
        self.member.active_marker = None
        self.member.ended_at = self.now
        self.member.end_reason = reason
        self.member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])

    def test_exit_partitions_expired_and_invalidated_and_preserves_other_memberships(self):
        due = self.grant(self.member, self.category("due"), expires=self.now)
        active = self.grant(self.member, self.category("active"))
        old = self.grant(self.member, self.category("old"), status="REVOKED")
        request = self.request(self.member, self.category("pending"))
        other_lab = Lab.objects.create(name="other", created_by=self.leader)
        other_member = LabMembership.objects.create(user=self.user, lab=other_lab)
        other = self.grant(other_member, self.category("other", other_lab))
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            self.end()
            newer = LabMembership.objects.create(user=self.user, lab=self.lab)
            new_grant = self.grant(newer, self.category("new"))
            changes = invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk)
            self.assertEqual(changes.expired_ids, frozenset({due.pk}))
            self.assertEqual(changes.invalidated_ids, frozenset({active.pk}))
            self.assertEqual(changes.request_ids, frozenset({request.pk}))
            self.assertFalse(invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk).invalidated_ids)
        for row in (due, active, old, other, new_grant, request):
            row.refresh_from_db()
        self.assertEqual((due.status, due.active_marker, due.invalidated_at, due.invalidated_reason),
                         ("EXPIRED", None, self.now, "EXPIRED"))
        self.assertEqual((active.status, active.active_marker, active.invalidated_at, active.invalidated_reason),
                         ("INVALIDATED", None, self.now, "MEMBER_EXIT"))
        self.assertEqual((old.status, other.status, new_grant.status, request.status),
                         ("REVOKED", "ACTIVE", "ACTIVE", "INVALIDATED"))
        self.assertEqual((active.training_evidence, active.lab_name_snapshot), ("private", "old lab"))

    def test_removal_checks_actual_leader_and_termination_fact(self):
        active = self.grant(self.member, self.category("active"))
        ctx = replace(self.ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER)
        with business_transaction():
            lock_users(user_ids=[self.user.pk, self.leader.pk])
            with self.assertRaises(AccessDenied):
                invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
            self.end("REMOVED")
            with self.assertRaises(AccessDenied):
                invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk)
            with self.assertRaises(AccessDenied):
                invalidate_ended_membership_qualifications(ctx=replace(ctx, lab_id=self.lab.pk + 1000), membership_id=self.member.pk)
            changes = invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
            self.assertEqual(changes.invalidated_ids, frozenset({active.pk}))
        active.refresh_from_db()
        self.assertEqual(active.invalidated_reason, "MEMBER_REMOVED")

    def test_due_facts_can_commit_outside_rejected_membership_savepoint(self):
        from common.transactions import business_savepoint

        due = self.grant(self.member, self.category("due"), expires=self.now)
        system = replace(self.ctx, actor_id=None, actor_role=ActorRole.SYSTEM)
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            self.assertEqual(expire_membership_qualifications(ctx=system, membership_id=self.member.pk), frozenset({due.pk}))
            with self.assertRaises(StateConflict):
                with business_savepoint():
                    raise StateConflict()
            self.assertEqual(expire_membership_qualifications(ctx=system, membership_id=self.member.pk), frozenset())
        due.refresh_from_db()
        self.assertEqual((due.status, due.active_marker), ("EXPIRED", None))

    def test_outer_rollback_and_inconsistent_category_rejected(self):
        row = self.grant(self.member, self.category("active"))
        with self.assertRaises(RuntimeError):
            with business_transaction():
                lock_users(user_ids=[self.user.pk])
                self.end()
                invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk)
                raise RuntimeError("rollback")
        row.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual((row.status, self.member.status), ("ACTIVE", "ACTIVE"))
        other_lab = Lab.objects.create(name="other", created_by=self.leader)
        self.request(self.member, self.category("other", other_lab))
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            self.end()
            with self.assertRaises(StateConflict):
                invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk)
        row.refresh_from_db()
        self.assertEqual(row.status, "ACTIVE")

    def test_mismatched_requester_is_rejected_without_partial_changes(self):
        row = self.grant(self.member, self.category("grant"))
        request = self.request(self.member, self.category("request"))
        request.requested_by = self.leader
        request.save(update_fields=["requested_by"])
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            self.end()
            with self.assertRaises(StateConflict):
                invalidate_ended_membership_qualifications(ctx=self.ctx, membership_id=self.member.pk)
        row.refresh_from_db()
        request.refresh_from_db()
        self.assertEqual((row.status, request.status), ("ACTIVE", "PENDING"))

    def test_audit_actual_identity_and_strict_snapshots(self):
        with business_transaction():
            for action, role, actor, before, after, target in (
                (Action.QUALIFICATION_EXPIRED, ActorRole.SYSTEM, None, "ACTIVE", {"status": "EXPIRED"}, "QUALIFICATION"),
                (Action.QUALIFICATION_INVALIDATED, ActorRole.MEMBER, self.user.pk, "ACTIVE", {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}, "QUALIFICATION"),
                (Action.QUALIFICATION_REQUEST_INVALIDATED, ActorRole.LEADER, self.leader.pk, "PENDING", {"status": "INVALIDATED", "invalidated_reason": "MEMBER_REMOVED"}, "QUALIFICATION_REQUEST"),
            ):
                ctx = replace(self.ctx, actor_id=actor, actor_role=role)
                record_event(ctx=ctx, action=action, target_type=target, target_id=1, result=Result.SUCCESS,
                             before_data={"status": before}, after_data=after)
                with self.assertRaises(ValueError):
                    record_event(ctx=ctx, action=action, target_type=target, target_id=1, result=Result.SUCCESS,
                                 before_data={"status": before}, after_data={**after, "training_evidence": "private"})
                if role is not ActorRole.SYSTEM:
                    with self.assertRaises(ValueError):
                        record_event(ctx=replace(ctx, actor_id=None, actor_role=ActorRole.SYSTEM), action=action,
                                     target_type=target, target_id=1, result=Result.SUCCESS,
                                     before_data={"status": before}, after_data=after)
        self.assertEqual(AuditLog.objects.count(), 3)

    def test_lab_dissolution_covers_both_roles_due_and_other_lab(self):
        admin = User.objects.create(username="dissolution-admin", account_type=User.AccountType.ADMIN)
        ctx = replace(self.ctx, actor_id=admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)
        leader_member = LabMembership.objects.get(user=self.leader, lab=self.lab)
        due = self.grant(self.member, self.category("due"), expires=self.now)
        active = self.grant(self.member, self.category("active"))
        leader_grant = self.grant(leader_member, self.category("leader"))
        request = self.request(leader_member, self.category("request"))
        old = self.grant(self.member, self.category("old"), status="REVOKED")
        other_lab = Lab.objects.create(name="other", created_by=self.leader)
        other_member = LabMembership.objects.create(user=self.user, lab=other_lab)
        other = self.grant(other_member, self.category("other", other_lab))
        with business_transaction():
            lock_users(user_ids=[admin.pk, self.user.pk, self.leader.pk])
            self.lab.status = "ARCHIVED"
            self.lab.archived_at = self.now
            self.lab.save(update_fields=["status", "archived_at"])
            for member in (self.member, leader_member):
                member.status, member.active_marker = "ENDED", None
                member.ended_at, member.end_reason = self.now, "LAB_DISSOLVED"
                member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])
            first = invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
            second = invalidate_ended_membership_qualifications(ctx=ctx, membership_id=leader_member.pk)
            self.assertEqual((first.expired_ids, first.invalidated_ids), (frozenset({due.pk}), frozenset({active.pk})))
            self.assertEqual((second.invalidated_ids, second.request_ids),
                             (frozenset({leader_grant.pk}), frozenset({request.pk})))
            again = invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
            self.assertEqual((again.expired_ids, again.invalidated_ids, again.request_ids),
                             (frozenset(), frozenset(), frozenset()))
        for row in (due, active, leader_grant, request, old, other):
            row.refresh_from_db()
        self.assertEqual((due.status, active.status, active.invalidated_reason, leader_grant.invalidated_reason),
                         ("EXPIRED", "INVALIDATED", "LAB_DISSOLVED", "LAB_DISSOLVED"))
        self.assertEqual((request.status, old.status, other.status), ("INVALIDATED", "REVOKED", "ACTIVE"))

    def test_lab_dissolution_rejects_forged_facts_and_rolls_back(self):
        admin = User.objects.create(username="archive-admin", account_type=User.AccountType.ADMIN)
        ctx = replace(self.ctx, actor_id=admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)
        row = self.grant(self.member, self.category("active"))
        with self.assertRaises(RuntimeError):
            with business_transaction():
                lock_users(user_ids=[admin.pk, self.user.pk])
                self.end("LAB_DISSOLVED")
                with self.assertRaises(AccessDenied):
                    invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
                self.lab.status, self.lab.archived_at = "ARCHIVED", self.now
                self.lab.save(update_fields=["status", "archived_at"])
                for invalid in (replace(ctx, now=self.now + timedelta(seconds=1)),
                                replace(ctx, lab_id=self.lab.pk + 1000),
                                replace(ctx, actor_id=self.leader.pk)):
                    with self.assertRaises(AccessDenied):
                        invalidate_ended_membership_qualifications(ctx=invalid, membership_id=self.member.pk)
                self.member.end_reason = "LEFT"
                self.member.save(update_fields=["end_reason"])
                with self.assertRaises(AccessDenied):
                    invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk)
                self.member.end_reason = "LAB_DISSOLVED"
                self.member.save(update_fields=["end_reason"])
                self.assertEqual(invalidate_ended_membership_qualifications(ctx=ctx, membership_id=self.member.pk).invalidated_ids,
                                 frozenset({row.pk}))
                raise RuntimeError("rollback")
        row.refresh_from_db()
        self.lab.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual((row.status, self.lab.status, self.member.status), ("ACTIVE", "ACTIVE", "ACTIVE"))

    def test_lab_dissolution_audit_role_reason_and_fields(self):
        admin = User.objects.create(username="audit-admin", account_type=User.AccountType.ADMIN)
        ctx = replace(self.ctx, actor_id=admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)
        after = {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}
        with business_transaction():
            for action, target, before in (
                (Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE"),
                (Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", "PENDING"),
            ):
                record_event(ctx=ctx, action=action, target_type=target, target_id=1, result=Result.SUCCESS,
                             before_data={"status": before}, after_data=after)
                for invalid_ctx, invalid_after in ((replace(ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER), after),
                                                   (ctx, {**after, "invalidated_reason": "MEMBER_REMOVED"}),
                                                   (ctx, {**after, "training_evidence": "private"})):
                    with self.assertRaises(ValueError):
                        record_event(ctx=invalid_ctx, action=action, target_type=target, target_id=1,
                                     result=Result.SUCCESS, before_data={"status": before}, after_data=invalid_after)
