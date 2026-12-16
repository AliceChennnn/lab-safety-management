from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied
from common.transactions import business_transaction, lock_users
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .lifecycle import (
    invalidate_demoted_leader_requests,
    invalidate_dissolved_lab_requests,
    invalidate_ended_membership_requests,
)
from .models import EquipmentPolicyRequest


class EquipmentAuthorityInvalidationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.subject = User.objects.create(username="authority-subject")
        self.leader = User.objects.create(username="authority-leader")
        self.admin = User.objects.create(username="authority-admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="lab", created_by=self.subject)
        self.member = LabMembership.objects.create(user=self.subject, lab=self.lab,
                                                   joined_at=self.now - timedelta(days=3))
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.ctx = OperationContext(self.subject.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
                                    self.now, "authority", "authority", None)

    def request(self, *, user=None, lab=None, created=None, status="PENDING",
                kind=EquipmentPolicyRequest.Kind.CREATE_CATEGORY):
        values = dict(lab=lab or self.lab, requested_by=user or self.subject,
                      request_type=kind,
                      target_type=(EquipmentPolicyRequest.Target.CATEGORY
                                   if kind == EquipmentPolicyRequest.Kind.CREATE_CATEGORY
                                   else EquipmentPolicyRequest.Target.EQUIPMENT),
                      proposed_changes={}, reason="test",
                      created_at=created or self.now - timedelta(days=1), status=status)
        if kind == EquipmentPolicyRequest.Kind.ADD_EQUIPMENT:
            values["expected_category_version"] = 1
        if status == "APPROVED":
            values.update(reviewed_by=self.leader, reviewed_at=self.now, target_id=19)
        if status == "REJECTED":
            values.update(reviewed_by=self.leader, reviewed_at=self.now, review_reason="no")
        return EquipmentPolicyRequest.objects.create(**values)

    def end(self, reason):
        self.member.status = "ENDED"
        self.member.active_marker = None
        self.member.ended_at = self.now
        self.member.end_reason = reason
        self.member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])

    def test_exit_limits_requests_and_is_idempotent_after_rejoin(self):
        target = self.request()
        historical = self.request(created=self.member.joined_at - timedelta(days=1))
        other = self.request(user=self.leader)
        old_statuses = [self.request(status=s) for s in ("APPROVED", "REJECTED", "INVALIDATED")]
        lab2 = Lab.objects.create(name="other", created_by=self.subject)
        elsewhere = self.request(lab=lab2)
        with business_transaction():
            lock_users(user_ids=[self.subject.pk])
            self.end("LEFT")
            self.assertEqual(invalidate_ended_membership_requests(ctx=self.ctx, membership_id=self.member.pk), [target.pk])
            self.assertEqual(invalidate_ended_membership_requests(ctx=self.ctx, membership_id=self.member.pk), [])
            LabMembership.objects.create(user=self.subject, lab=self.lab, joined_at=self.now)
        for row in [target, historical, other, elsewhere, *old_statuses]:
            row.refresh_from_db()
        self.assertEqual(target.status, "INVALIDATED")
        self.assertEqual([historical.status, other.status, elsewhere.status], ["PENDING"] * 3)
        self.assertEqual([row.status for row in old_statuses], ["APPROVED", "REJECTED", "INVALIDATED"])

    def test_removal_checks_facts_role_scope_and_rollback(self):
        row = self.request()
        leader_ctx = replace(self.ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER)
        with self.assertRaises(RuntimeError):
            with business_transaction():
                lock_users(user_ids=[self.subject.pk, self.leader.pk])
                with self.assertRaises(AccessDenied):
                    invalidate_ended_membership_requests(ctx=leader_ctx, membership_id=self.member.pk)
                self.end("REMOVED")
                for invalid_ctx in (self.ctx, replace(leader_ctx, lab_id=self.lab.pk + 1000),
                                    replace(leader_ctx, now=self.now + timedelta(seconds=1))):
                    with self.assertRaises(AccessDenied):
                        invalidate_ended_membership_requests(ctx=invalid_ctx, membership_id=self.member.pk)
                self.assertEqual(invalidate_ended_membership_requests(ctx=leader_ctx, membership_id=self.member.pk), [row.pk])
                raise RuntimeError("rollback")
        row.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual((row.status, self.member.status), ("PENDING", "ACTIVE"))

    def test_demotion_requires_matching_real_audit_and_never_restores(self):
        row = self.request()
        ctx = replace(self.ctx, actor_id=self.admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)
        with business_transaction():
            lock_users(user_ids=[self.subject.pk, self.admin.pk])
            self.member.role = "LEADER"
            self.member.save(update_fields=["role"])
            with self.assertRaises(AccessDenied):
                invalidate_demoted_leader_requests(ctx=ctx, membership_id=self.member.pk)
            self.member.role = "MEMBER"
            self.member.save(update_fields=["role"])
            with self.assertRaises(AccessDenied):
                invalidate_demoted_leader_requests(ctx=ctx, membership_id=self.member.pk)
            record_event(ctx=ctx, action=Action.LAB_LEADER_REMOVED, target_type="LAB_MEMBERSHIP",
                         target_id=self.member.pk, result=Result.SUCCESS,
                         before_data={"role": "LEADER"}, after_data={"role": "MEMBER"})
            for bad in (replace(ctx, request_id="different"), replace(ctx, now=self.now + timedelta(seconds=1)),
                        replace(ctx, lab_id=self.lab.pk + 1000)):
                with self.assertRaises(AccessDenied):
                    invalidate_demoted_leader_requests(ctx=bad, membership_id=self.member.pk)
            self.assertEqual(invalidate_demoted_leader_requests(ctx=ctx, membership_id=self.member.pk), [row.pk])
            self.assertEqual(invalidate_demoted_leader_requests(ctx=ctx, membership_id=self.member.pk), [])
            self.member.role = "LEADER"
            self.member.save(update_fields=["role"])
        row.refresh_from_db()
        self.assertEqual(row.status, "INVALIDATED")

    def test_dissolution_invalidates_every_lab_pending_request_and_never_revives(self):
        first = self.request()
        second = self.request(kind=EquipmentPolicyRequest.Kind.ADD_EQUIPMENT)
        leader_request = self.request(user=self.leader)
        terminal = [self.request(status=status) for status in ("APPROVED", "REJECTED", "INVALIDATED")]
        other_lab = Lab.objects.create(name="other", created_by=self.subject)
        other_request = self.request(lab=other_lab)
        admin_ctx = replace(self.ctx, actor_id=self.admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)

        with business_transaction():
            lock_users(user_ids=[self.admin.pk, self.subject.pk, self.leader.pk])
            self.lab.status = Lab.Status.ARCHIVED
            self.lab.archived_at = self.now
            self.lab.save(update_fields=["status", "archived_at"])
            self.assertEqual(
                invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk),
                [first.pk, second.pk, leader_request.pk],
            )
            self.assertEqual(invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk), [])
            self.member.status = LabMembership.Status.ENDED
            self.member.active_marker = None
            self.member.ended_at = self.now
            self.member.end_reason = "LAB_DISSOLVED"
            self.member.save(update_fields=["status", "active_marker", "ended_at", "end_reason"])
            LabMembership.objects.create(user=self.subject, lab=self.lab, joined_at=self.now)

        for row in (first, second, leader_request):
            row.refresh_from_db()
            self.assertEqual(row.status, EquipmentPolicyRequest.Status.INVALIDATED)
        for row in [*terminal, other_request]:
            row.refresh_from_db()
        self.assertEqual([row.status for row in terminal], ["APPROVED", "REJECTED", "INVALIDATED"])
        self.assertEqual(other_request.status, "PENDING")

    def test_dissolution_rejects_forged_archive_identity_scope_and_time(self):
        row = self.request()
        admin_ctx = replace(self.ctx, actor_id=self.admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)
        leader_ctx = replace(self.ctx, actor_id=self.leader.pk, actor_role=ActorRole.LEADER)
        other_lab = Lab.objects.create(name="other", created_by=self.subject)

        with business_transaction():
            lock_users(user_ids=[self.admin.pk, self.leader.pk])
            with self.assertRaises(AccessDenied):
                invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk)

            self.lab.status = Lab.Status.ARCHIVED
            self.lab.archived_at = self.now - timedelta(seconds=1)
            self.lab.save(update_fields=["status", "archived_at"])
            with self.assertRaises(AccessDenied):
                invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk)

            self.lab.archived_at = self.now
            self.lab.save(update_fields=["archived_at"])
            for bad_ctx in (
                leader_ctx,
                replace(admin_ctx, actor_id=self.subject.pk, actor_role=ActorRole.MEMBER),
                replace(admin_ctx, lab_id=other_lab.pk),
            ):
                with self.assertRaises(AccessDenied):
                    invalidate_dissolved_lab_requests(ctx=bad_ctx, lab_id=self.lab.pk)

            self.admin.is_active = False
            self.admin.save(update_fields=["is_active"])
            with self.assertRaises(AccessDenied):
                invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk)

        row.refresh_from_db()
        self.assertEqual(row.status, "PENDING")

    def test_dissolution_business_change_rolls_back_when_audit_composition_fails(self):
        row = self.request()
        admin_ctx = replace(self.ctx, actor_id=self.admin.pk, actor_role=ActorRole.PLATFORM_ADMIN)

        with self.assertRaises(ValueError):
            with business_transaction():
                self.lab.status = Lab.Status.ARCHIVED
                self.lab.archived_at = self.now
                self.lab.save(update_fields=["status", "archived_at"])
                self.assertEqual(
                    invalidate_dissolved_lab_requests(ctx=admin_ctx, lab_id=self.lab.pk), [row.pk],
                )
                record_event(
                    ctx=admin_ctx, action=Action.EQUIPMENT_POLICY_INVALIDATED,
                    target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk, result=Result.SUCCESS,
                    before_data={"status": "PENDING"}, after_data={"status": "NOT_A_REAL_TRANSITION"},
                )

        row.refresh_from_db()
        self.lab.refresh_from_db()
        self.assertEqual(row.status, "PENDING")
        self.assertEqual(self.lab.status, Lab.Status.ACTIVE)

    def test_legacy_count_interface_remains_compatible(self):
        from equipment import services

        row = self.request()
        with business_transaction():
            count = services.invalidate_creation_requests(
                lab_id=self.lab.pk, requester_user_id=self.subject.pk,
            )
        row.refresh_from_db()
        self.assertEqual(count, 1)
        self.assertEqual(row.status, "INVALIDATED")

    def test_invalidation_audit_accepts_actual_actors_only_for_that_action(self):
        with business_transaction():
            for role, actor in ((ActorRole.MEMBER, self.subject.pk), (ActorRole.LEADER, self.leader.pk),
                                (ActorRole.PLATFORM_ADMIN, self.admin.pk)):
                ctx = replace(self.ctx, actor_id=actor, actor_role=role)
                record_event(ctx=ctx, action=Action.EQUIPMENT_POLICY_INVALIDATED,
                             target_type="EQUIPMENT_POLICY_REQUEST", target_id=1, result=Result.SUCCESS,
                             before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"})
                if role is not ActorRole.LEADER:
                    with self.assertRaises(ValueError):
                        record_event(ctx=ctx, action=Action.EQUIPMENT_POLICY_REJECTED,
                                     target_type="EQUIPMENT_POLICY_REQUEST", target_id=1, result=Result.SUCCESS,
                                     before_data={"status": "PENDING"}, after_data={"status": "REJECTED"})
            with self.assertRaises(ValueError):
                record_event(ctx=replace(self.ctx, actor_id=None, actor_role=ActorRole.SYSTEM),
                             action=Action.EQUIPMENT_POLICY_INVALIDATED, target_type="EQUIPMENT_POLICY_REQUEST",
                             target_id=1, result=Result.SUCCESS, before_data={"status": "PENDING"},
                             after_data={"status": "INVALIDATED"})
        self.assertEqual(AuditLog.objects.count(), 3)
