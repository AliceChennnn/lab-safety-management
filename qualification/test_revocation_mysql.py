from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_denial, record_event
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .lifecycle import expire_membership_qualifications, invalidate_ended_membership_qualifications
from .models import Qualification
from .revocation import REVOKED_REASON, revoke_qualification


class QualificationRevocationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.member_user = User.objects.create(username="revoke-member")
        self.leader_user = User.objects.create(username="revoke-leader")
        self.lab = Lab.objects.create(name="revoke-lab", created_by=self.leader_user)
        self.member = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        self.leader = LabMembership.objects.create(
            user=self.leader_user, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.leader_ctx = OperationContext(
            self.leader_user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "revoke-request", "revoke-event", None,
        )
        self.member_ctx = OperationContext(
            self.member_user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "revoke-request", "revoke-event", None,
        )

    def category(self, name="category", lab=None):
        return EquipmentCategory.objects.create(lab=lab or self.lab, name=name)

    def grant(self, membership=None, category=None, *, expires=None, status="ACTIVE", valid_from=None):
        category = category or self.category()
        membership = membership or self.member
        return Qualification.objects.create(
            membership=membership, category=category, status=status,
            active_marker=1 if status == "ACTIVE" else None,
            valid_from=valid_from or (self.now - timedelta(days=5)), expires_at=expires,
            granted_by=self.leader_user, granted_at=self.now - timedelta(days=5),
            trainer="trainer", training_date=(self.now - timedelta(days=5)).date(),
            training_evidence="private training evidence", training_version=1,
            lab_name_snapshot="original lab", category_name_snapshot="original category",
        )

    def revoke(self, row, ctx=None):
        with business_transaction():
            lock_users(user_ids={(ctx or self.leader_ctx).actor_id, row.membership.user_id})
            return revoke_qualification(ctx=ctx or self.leader_ctx, qualification_id=row.pk)

    def test_permanent_and_temporary_active_qualifications_revoke_with_history_preserved(self):
        permanent = self.grant(expires=None)
        temporary = self.grant(expires=self.now + timedelta(days=2))
        for row in (permanent, temporary):
            with self.subTest(pk=row.pk):
                result = self.revoke(row)
                self.assertTrue(result.changed)
                self.assertEqual((result.status, result.invalidated_reason), ("REVOKED", REVOKED_REASON))
                self.assertEqual(result.invalidated_at, self.now)
        for row, expires in ((permanent, None), (temporary, self.now + timedelta(days=2))):
            row.refresh_from_db()
            self.assertEqual(
                (row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
                ("REVOKED", None, self.now, "REVOKED"),
            )
            self.assertEqual(row.expires_at, expires)
            self.assertEqual(row.granted_by_id, self.leader_user.pk)
            self.assertEqual(row.granted_at, self.now - timedelta(days=5))
            self.assertEqual(row.training_evidence, "private training evidence")
            self.assertEqual((row.lab_name_snapshot, row.category_name_snapshot),
                             ("original lab", "original category"))

    def test_due_active_qualification_uses_natural_expiry_not_revocation(self):
        expires = self.now - timedelta(minutes=1)
        row = self.grant(expires=expires)
        result = self.revoke(row)
        self.assertTrue(result.changed)
        self.assertEqual((result.status, result.invalidated_at, result.invalidated_reason),
                         ("EXPIRED", expires, "EXPIRED"))
        row.refresh_from_db()
        self.assertEqual(
            (row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
            ("EXPIRED", None, expires, "EXPIRED"),
        )
        with self.assertRaises(StateConflict):
            self.revoke(row, ctx=replace(self.leader_ctx, now=self.now + timedelta(minutes=1)))

    def test_not_yet_valid_qualification_is_not_revoked(self):
        row = self.grant(valid_from=self.now + timedelta(minutes=1), expires=self.now + timedelta(days=1))
        with self.assertRaises(StateConflict):
            self.revoke(row)
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker, row.invalidated_reason), ("ACTIVE", 1, ""))

    def test_permissions_and_cross_lab_targets_are_rejected_without_changes(self):
        row = self.grant()
        other_lab = Lab.objects.create(name="other-lab", created_by=self.leader_user)
        other_leader = User.objects.create(username="other-leader")
        LabMembership.objects.create(user=other_leader, lab=other_lab, role=LabMembership.Role.LEADER)
        other_ctx = replace(self.leader_ctx, actor_id=other_leader.pk, lab_id=other_lab.pk)
        disabled_leader = User.objects.create(username="disabled-leader", is_active=False)
        LabMembership.objects.create(user=disabled_leader, lab=self.lab, role=LabMembership.Role.LEADER)

        cases = (
            (self.member_ctx, AccessDenied),
            (replace(self.leader_ctx, actor_id=self.member_user.pk), AccessDenied),
            (other_ctx, ResourceNotFound),
            (replace(self.leader_ctx, actor_id=disabled_leader.pk), ResourceNotFound),
        )
        for ctx, expected in cases:
            with self.subTest(ctx=ctx):
                with business_transaction():
                    lock_users(user_ids={ctx.actor_id, self.member_user.pk})
                    with self.assertRaises(expected):
                        revoke_qualification(ctx=ctx, qualification_id=row.pk)
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker), ("ACTIVE", 1))

    def test_target_membership_and_category_must_bind_to_same_lab(self):
        foreign_lab = Lab.objects.create(name="foreign-lab", created_by=self.leader_user)
        foreign_category = self.category("foreign-category", foreign_lab)
        mismatched = Qualification.objects.create(
            membership=self.member, category=foreign_category, granted_by=self.leader_user,
            granted_at=self.now, trainer="trainer", training_date=self.now.date(),
            training_evidence="private", training_version=1,
            lab_name_snapshot="x", category_name_snapshot="y",
        )
        with self.assertRaises(StateConflict):
            self.revoke(mismatched)
        mismatched.refresh_from_db()
        self.assertEqual(mismatched.status, "ACTIVE")

        foreign_member = LabMembership.objects.create(
            user=User.objects.create(username="foreign-member"), lab=foreign_lab,
        )
        local_category = self.category("local-category")
        foreign_target = Qualification.objects.create(
            membership=foreign_member, category=local_category, granted_by=self.leader_user,
            granted_at=self.now, trainer="trainer", training_date=self.now.date(),
            training_evidence="private", training_version=1,
            lab_name_snapshot="x", category_name_snapshot="y",
        )
        with self.assertRaises(ResourceNotFound):
            self.revoke(foreign_target)
        foreign_target.refresh_from_db()
        self.assertEqual(foreign_target.status, "ACTIVE")

    def test_repeat_call_is_idempotent_and_terminal_states_are_isolated(self):
        row = self.grant()
        with business_transaction():
            lock_users(user_ids=[self.leader_ctx.actor_id, self.member_user.pk])
            first = revoke_qualification(ctx=self.leader_ctx, qualification_id=row.pk)
            self.assertTrue(first.changed)
            log = record_event(
                ctx=self.leader_ctx, action=Action.QUALIFICATION_REVOKED,
                target_type="QUALIFICATION", target_id=row.pk, result=Result.SUCCESS,
                before_data={"status": "ACTIVE"},
                after_data={"status": "REVOKED", "invalidated_reason": "REVOKED"},
            )
            self.assertIsNotNone(log)
        later = replace(self.leader_ctx, now=self.now + timedelta(minutes=10))
        with business_transaction():
            lock_users(user_ids=[later.actor_id, self.member_user.pk])
            second = revoke_qualification(ctx=later, qualification_id=row.pk)
        self.assertFalse(second.changed)
        self.assertEqual((second.status, second.invalidated_at, second.invalidated_reason),
                         ("REVOKED", self.now, "REVOKED"))
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").count(), 1)

        for status in ("EXPIRED", "INVALIDATED", "SUPERSEDED"):
            terminal = self.grant(status=status)
            with self.assertRaises(StateConflict):
                self.revoke(terminal)
            terminal.refresh_from_db()
            self.assertEqual((terminal.status, terminal.invalidated_at), (status, None))

    def test_leader_may_revoke_own_qualification_without_cross_approval_rule(self):
        row = self.grant(membership=self.leader)
        result = self.revoke(row)
        self.assertTrue(result.changed)
        self.assertEqual(result.status, "REVOKED")
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker, row.invalidated_reason),
                         ("REVOKED", None, "REVOKED"))

    def test_invalid_ids_are_rejected(self):
        with business_transaction():
            lock_users(user_ids=[self.leader_ctx.actor_id, self.member_user.pk])
            for value in (0, -1, True, "1", 2**63, None):
                with self.subTest(value=value):
                    with self.assertRaises(InvalidInput):
                        revoke_qualification(ctx=self.leader_ctx, qualification_id=value)
            with self.assertRaises(ResourceNotFound):
                revoke_qualification(ctx=self.leader_ctx, qualification_id=2**62)

    def test_revocation_audit_contract_and_snapshot_rejections(self):
        valid_ctx = self.leader_ctx
        before, after = {"status": "ACTIVE"}, {"status": "REVOKED", "invalidated_reason": "REVOKED"}
        with business_transaction():
            log = record_event(
                ctx=valid_ctx, action=Action.QUALIFICATION_REVOKED, target_type="QUALIFICATION",
                target_id=1, result=Result.SUCCESS, before_data=before, after_data=after,
            )
            self.assertEqual(
                (log.action, log.result, log.actor_id, log.actor_role, log.scope, log.lab_id,
                 log.target_type, log.target_id, log.reason_code, log.before_data, log.after_data),
                ("QUALIFICATION_REVOKED", "SUCCESS", self.leader_user.pk, "LEADER", "LAB",
                 self.lab.pk, "QUALIFICATION", 1, "", before, after),
            )
            system_ctx = OperationContext(
                None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk, self.now,
                "revoke-request", "revoke-event", None,
            )
            platform_ctx = OperationContext(
                self.leader_user.pk, ActorRole.LEADER, Scope.PLATFORM, None, self.now,
                "revoke-request", "revoke-event", None,
            )
            invalid_cases = (
                (replace(valid_ctx, actor_role=ActorRole.MEMBER, actor_id=self.member_user.pk), "QUALIFICATION", 1, Result.SUCCESS, None, before, after),
                (system_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, before, after),
                (platform_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, before, after),
                (valid_ctx, "QUALIFICATION", 1, Result.SUCCESS, "REVOKED", before, after),
                (valid_ctx, "QUALIFICATION_REQUEST", 1, Result.SUCCESS, None, before, after),
                (valid_ctx, "QUALIFICATION", 0, Result.SUCCESS, None, before, after),
                (valid_ctx, "QUALIFICATION", 1, Result.DENIED, None, before, after),
                (valid_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, {"status": "PENDING"}, after),
                (valid_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, before, {"status": "REVOKED"}),
                (valid_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, before,
                 {"status": "REVOKED", "invalidated_reason": "REVOKED", "note": "free text"}),
                (valid_ctx, "QUALIFICATION", 1, Result.SUCCESS, None, before,
                 {"status": "REVOKED", "invalidated_reason": "REVOKED", "training_evidence": "private"}),
            )
            for ctx, target_type, target_id, result, reason, before_data, after_data in invalid_cases:
                with self.subTest(target=target_type, result=result, reason=reason, after=after_data):
                    with self.assertRaises(ValueError):
                        record_event(
                            ctx=ctx, action=Action.QUALIFICATION_REVOKED, target_type=target_type,
                            target_id=target_id, result=result, reason_code=reason,
                            before_data=before_data, after_data=after_data,
                        )
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").count(), 1)

    def test_revocation_denial_audit_contract_rejects_invalid_metadata(self):
        valid = DeniedAuditContext(
            self.leader_user.pk, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
            self.now, "revoke-denial-request", "192.0.2.61",
        )
        denied = record_denial(
            ctx=valid, action=Action.QUALIFICATION_REVOKED, result=Result.DENIED,
            reason_code="STATE_CONFLICT",
        )
        self.assertEqual(
            (denied.action, denied.result, denied.reason_code, denied.actor_id, denied.actor_role,
             denied.scope, denied.lab_id, denied.target_type, denied.target_id),
            ("QUALIFICATION_REVOKED", "DENIED", "STATE_CONFLICT", self.leader_user.pk,
             "BUSINESS_USER", "PLATFORM", None, "", None),
        )
        failed = record_denial(
            ctx=valid, action=Action.QUALIFICATION_REVOKED, result=Result.FAILED,
            reason_code="TRANSACTION_MANAGEMENT_ERROR",
        )
        self.assertEqual((failed.result, failed.reason_code), ("FAILED", "TRANSACTION_MANAGEMENT_ERROR"))
        invalid_cases = (
            (self.leader_ctx, "QUALIFICATION", None, Result.DENIED, "STATE_CONFLICT"),
            (valid, "QUALIFICATION", 1, Result.DENIED, "STATE_CONFLICT"),
            (valid, None, None, Result.DENIED, "REVOKED"),
            (valid, None, None, Result.FAILED, "STATE_CONFLICT"),
        )
        for ctx, target_type, target_id, result, reason in invalid_cases:
            with self.subTest(ctx=type(ctx).__name__, target=target_id, result=result, reason=reason):
                with self.assertRaises(ValueError):
                    record_denial(
                        ctx=ctx, action=Action.QUALIFICATION_REVOKED, result=result,
                        reason_code=reason, target_type=target_type, target_id=target_id,
                    )
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").count(), 2)

    def test_outer_transaction_rollback_reverts_revocation_and_audit(self):
        row = self.grant()
        with self.assertRaises(RuntimeError):
            with business_transaction():
                lock_users(user_ids=[self.leader_ctx.actor_id, self.member_user.pk])
                revoke_qualification(ctx=self.leader_ctx, qualification_id=row.pk)
                record_event(
                    ctx=self.leader_ctx, action=Action.QUALIFICATION_REVOKED,
                    target_type="QUALIFICATION", target_id=row.pk, result=Result.SUCCESS,
                    before_data={"status": "ACTIVE"},
                    after_data={"status": "REVOKED", "invalidated_reason": "REVOKED"},
                )
                raise RuntimeError("rollback")
        row.refresh_from_db()
        self.assertEqual((row.status, row.active_marker, row.invalidated_at, row.invalidated_reason),
                         ("ACTIVE", 1, None, ""))
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_REVOKED").exists())

    def test_existing_expiry_and_invalidation_interfaces_ignore_revoked_rows(self):
        revoked = self.grant()
        self.revoke(revoked)
        remaining = self.grant()
        due = self.grant(expires=self.now - timedelta(minutes=1))
        system_ctx = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk, self.now,
            "expire-request", "expire-event", None,
        )
        with business_transaction():
            lock_users(user_ids=[self.member_user.pk])
            self.assertEqual(expire_membership_qualifications(ctx=system_ctx, membership_id=self.member.pk),
                             frozenset({due.pk}))
            self.member.status = LabMembership.Status.ENDED
            self.member.active_marker = None
            self.member.ended_at = self.now
            self.member.end_reason = "LEFT"
            self.member.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))
            changes = invalidate_ended_membership_qualifications(
                ctx=self.member_ctx, membership_id=self.member.pk,
            )
            self.assertEqual(changes.expired_ids, frozenset())
            self.assertEqual(changes.invalidated_ids, frozenset({remaining.pk}))
            self.assertEqual(changes.request_ids, frozenset())
        revoked.refresh_from_db()
        remaining.refresh_from_db()
        due.refresh_from_db()
        self.assertEqual(
            (revoked.status, revoked.active_marker, revoked.invalidated_at, revoked.invalidated_reason),
            ("REVOKED", None, self.now, "REVOKED"),
        )
        self.assertEqual((remaining.status, remaining.invalidated_reason), ("INVALIDATED", "MEMBER_EXIT"))
        self.assertEqual((due.status, due.invalidated_at, due.invalidated_reason),
                         ("EXPIRED", due.expires_at, "EXPIRED"))

    def test_existing_qualification_lifecycle_audit_contracts_are_preserved(self):
        system_ctx = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk, self.now,
            "revoke-request", "revoke-event", None,
        )
        with business_transaction():
            record_event(
                ctx=system_ctx, action=Action.QUALIFICATION_EXPIRED,
                target_type="QUALIFICATION", target_id=1, result=Result.SUCCESS,
                before_data={"status": "ACTIVE"}, after_data={"status": "EXPIRED"},
            )
            record_event(
                ctx=self.member_ctx, action=Action.QUALIFICATION_INVALIDATED,
                target_type="QUALIFICATION", target_id=2, result=Result.SUCCESS,
                before_data={"status": "ACTIVE"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"},
            )
            with self.assertRaises(ValueError):
                record_event(
                    ctx=self.leader_ctx, action=Action.QUALIFICATION_EXPIRED,
                    target_type="QUALIFICATION", target_id=1, result=Result.SUCCESS,
                    before_data={"status": "ACTIVE"}, after_data={"status": "EXPIRED"},
                )
        self.assertEqual(AuditLog.objects.filter(action__in=(
            "QUALIFICATION_EXPIRED", "QUALIFICATION_INVALIDATED",
        )).count(), 2)