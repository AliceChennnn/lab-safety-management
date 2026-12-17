from dataclasses import replace
from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_savepoint, business_transaction
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase, MySQLTransactionTestCase

from .lifecycle import invalidate_ended_membership_qualifications
from .models import Qualification, QualificationRequest


class QualificationPolicyContractTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.member_user = User.objects.create(username="policy-contract-member")
        self.leader = User.objects.create(username="policy-contract-leader")
        self.admin = User.objects.create(
            username="policy-contract-admin", account_type=User.AccountType.ADMIN,
        )
        self.lab = Lab.objects.create(name="policy-contract-lab", created_by=self.leader)
        self.membership = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="policy-category")
        self.leader_ctx = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "policy-request", "policy-event", None,
        )
        self.member_ctx = OperationContext(
            self.member_user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "policy-request", "policy-event", None,
        )
        self.admin_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "policy-request", "policy-event", None,
        )
        self.system_ctx = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk,
            self.now, "policy-request", "policy-event", None,
        )

    def _request(self, *, status="PENDING", invalidated_reason=""):
        return QualificationRequest.objects.create(
            requested_by=self.member_user,
            beneficiary_membership=self.membership,
            category=self.category,
            trainer="trainer",
            training_date=self.now.date(),
            training_evidence="private evidence",
            expected_training_version=1,
            status=status,
            invalidated_reason=invalidated_reason,
        )

    def _grant(self):
        return Qualification.objects.create(
            membership=self.membership,
            category=self.category,
            valid_from=self.now - timedelta(days=1),
            expires_at=self.now + timedelta(days=30),
            granted_by=self.leader,
            granted_at=self.now - timedelta(days=1),
            trainer="trainer",
            training_date=(self.now - timedelta(days=1)).date(),
            training_evidence="private evidence",
            training_version=1,
            lab_name_snapshot=self.lab.name,
            category_name_snapshot=self.category.name,
        )

    def test_request_invalidated_reason_persists_and_defaults_empty(self):
        pending = self._request()
        invalidated = self._request(status="INVALIDATED", invalidated_reason="POLICY_CHANGED")
        pending.refresh_from_db()
        invalidated.refresh_from_db()
        self.assertEqual((pending.status, pending.invalidated_reason), ("PENDING", ""))
        self.assertEqual((invalidated.status, invalidated.invalidated_reason),
                         ("INVALIDATED", "POLICY_CHANGED"))

    def test_policy_changed_audits_accept_exact_leader_lab_contracts(self):
        grant = self._grant()
        request = self._request()
        with business_transaction():
            for action, target_type, target_id, before in (
                (Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", grant.pk, "ACTIVE"),
                (Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", request.pk, "PENDING"),
            ):
                row = record_event(
                    ctx=self.leader_ctx,
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    result=Result.SUCCESS,
                    reason_code=None,
                    before_data={"status": before},
                    after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
                )
                self.assertEqual(
                    (row.action, row.actor_id, row.actor_role, row.scope, row.lab_id,
                     row.target_type, row.target_id, row.result, row.reason_code,
                     row.before_data, row.after_data),
                    (action.value, self.leader.pk, "LEADER", "LAB", self.lab.pk,
                     target_type, target_id, "SUCCESS", "",
                     {"status": before},
                     {"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"}),
                )
        self.assertEqual(AuditLog.objects.count(), 2)

    def test_policy_changed_rejects_wrong_roles_scope_targets_and_snapshots(self):
        grant = self._grant()
        request = self._request()
        with business_transaction():
            for action, target_type, target_id, before in (
                (Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", grant.pk, "ACTIVE"),
                (Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", request.pk, "PENDING"),
            ):
                base = dict(
                    ctx=self.leader_ctx,
                    action=action,
                    target_type=target_type,
                    target_id=target_id,
                    result=Result.SUCCESS,
                    reason_code=None,
                    before_data={"status": before},
                    after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
                )
                wrong_target_type = "QUALIFICATION_REQUEST" if target_type == "QUALIFICATION" else "QUALIFICATION"
                invalid_changes = (
                    {"ctx": self.member_ctx},
                    {"ctx": self.admin_ctx},
                    {"ctx": self.system_ctx},
                    {"ctx": replace(self.leader_ctx, scope=Scope.PLATFORM, lab_id=None)},
                    {"reason_code": "POLICY_CHANGED"},
                    {"target_type": wrong_target_type},
                    {"target_type": ""},
                    {"target_id": 0},
                    {"target_id": True},
                    {"target_id": None},
                    {"result": Result.DENIED},
                    {"result": Result.FAILED},
                    {"before_data": {"status": "INVALIDATED"}},
                    {"before_data": {"status": before, "extra": True}},
                    {"before_data": None},
                    {"after_data": {"status": "INVALIDATED"}},
                    {"after_data": {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}},
                    {"after_data": {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}},
                    {"after_data": {"status": "INVALIDATED", "invalidated_reason": "REVOKED"}},
                    {"after_data": {"status": "REVOKED", "invalidated_reason": "POLICY_CHANGED"}},
                    {"after_data": {"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED", "note": "x"}},
                    {"after_data": {"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED", "training_evidence": "private"}},
                )
                for change in invalid_changes:
                    with self.subTest(action=action.value, change=change), self.assertRaises(ValueError):
                        record_event(**(base | change))
        self.assertFalse(AuditLog.objects.exists())

    def test_existing_qualification_lifecycle_audit_contracts_remain_compatible(self):
        with business_transaction():
            rows = (
                (self.system_ctx, Action.QUALIFICATION_EXPIRED, "QUALIFICATION", "ACTIVE",
                 {"status": "EXPIRED"}),
                (self.member_ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}),
                (self.leader_ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_REMOVED"}),
                (self.admin_ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE",
                 {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}),
                (self.leader_ctx, Action.QUALIFICATION_REVOKED, "QUALIFICATION", "ACTIVE",
                 {"status": "REVOKED", "invalidated_reason": "REVOKED"}),
                (self.member_ctx, Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", "PENDING",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}),
                (self.leader_ctx, Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", "PENDING",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_REMOVED"}),
                (self.admin_ctx, Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", "PENDING",
                 {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}),
            )
            for ctx, action, target_type, before, after in rows:
                row = record_event(
                    ctx=ctx, action=action, target_type=target_type, target_id=1,
                    result=Result.SUCCESS, before_data={"status": before}, after_data=after,
                )
                self.assertEqual((row.action, row.actor_role, row.before_data, row.after_data),
                                 (action.value, ctx.actor_role.value, {"status": before}, after))
            for ctx, action, target_type, before, after in (
                (self.leader_ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}),
                (self.admin_ctx, Action.QUALIFICATION_REQUEST_INVALIDATED, "QUALIFICATION_REQUEST", "PENDING",
                 {"status": "INVALIDATED", "invalidated_reason": "MEMBER_REMOVED"}),
                (self.system_ctx, Action.QUALIFICATION_INVALIDATED, "QUALIFICATION", "ACTIVE",
                 {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}),
            ):
                with self.assertRaises(ValueError):
                    record_event(
                        ctx=ctx, action=action, target_type=target_type, target_id=1,
                        result=Result.SUCCESS, before_data={"status": before}, after_data=after,
                    )
        self.assertEqual(AuditLog.objects.count(), len(rows))

    def test_membership_invalidation_persists_request_reason_without_changing_semantics(self):
        cases = (
            ("MEMBER_EXIT", "LEFT", self.member_ctx),
            ("MEMBER_REMOVED", "REMOVED", self.leader_ctx),
        )
        for reason, end_reason, ctx in cases:
            with self.subTest(reason=reason):
                user = User.objects.create(username=f"lifecycle-{reason.lower()}")
                if reason == "MEMBER_EXIT":
                    ctx = replace(ctx, actor_id=user.pk)
                membership = LabMembership.objects.create(user=user, lab=self.lab)
                category = EquipmentCategory.objects.create(lab=self.lab, name=f"category-{reason.lower()}")
                request = QualificationRequest.objects.create(
                    requested_by=user, beneficiary_membership=membership, category=category,
                    trainer="trainer", training_date=self.now.date(), training_evidence="private",
                    expected_training_version=1,
                )
                with business_transaction():
                    membership.status = "ENDED"
                    membership.active_marker = None
                    membership.ended_at = self.now
                    membership.end_reason = end_reason
                    membership.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))
                    changes = invalidate_ended_membership_qualifications(
                        ctx=ctx, membership_id=membership.pk,
                    )
                    self.assertEqual(changes.request_ids, frozenset({request.pk}))
                request.refresh_from_db()
                self.assertEqual((request.status, request.invalidated_reason), ("INVALIDATED", reason))

        dissolve_lab = Lab.objects.create(name="policy-dissolve-lab", created_by=self.leader)
        dissolve_member_user = User.objects.create(username="policy-dissolve-member")
        dissolve_membership = LabMembership.objects.create(user=dissolve_member_user, lab=dissolve_lab)
        dissolve_category = EquipmentCategory.objects.create(lab=dissolve_lab, name="dissolve-category")
        dissolve_request = QualificationRequest.objects.create(
            requested_by=dissolve_member_user, beneficiary_membership=dissolve_membership,
            category=dissolve_category, trainer="trainer", training_date=self.now.date(),
            training_evidence="private", expected_training_version=1,
        )
        with business_transaction():
            dissolve_lab.status, dissolve_lab.archived_at = "ARCHIVED", self.now
            dissolve_lab.save(update_fields=("status", "archived_at"))
            dissolve_membership.status = "ENDED"
            dissolve_membership.active_marker = None
            dissolve_membership.ended_at = self.now
            dissolve_membership.end_reason = "LAB_DISSOLVED"
            dissolve_membership.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))
            changes = invalidate_ended_membership_qualifications(
                ctx=replace(self.admin_ctx, lab_id=dissolve_lab.pk),
                membership_id=dissolve_membership.pk,
            )
            self.assertEqual(changes.request_ids, frozenset({dissolve_request.pk}))
        dissolve_request.refresh_from_db()
        self.assertEqual((dissolve_request.status, dissolve_request.invalidated_reason),
                         ("INVALIDATED", "LAB_DISSOLVED"))

    def test_policy_audit_savepoint_rolls_back_on_error(self):
        with business_transaction():
            with self.assertRaises(StateConflict):
                with business_savepoint():
                    record_event(
                        ctx=self.leader_ctx,
                        action=Action.QUALIFICATION_REQUEST_INVALIDATED,
                        target_type="QUALIFICATION_REQUEST",
                        target_id=1,
                        result=Result.SUCCESS,
                        before_data={"status": "PENDING"},
                        after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
                    )
                    raise StateConflict()
            self.assertFalse(AuditLog.objects.exists())
            record_event(
                ctx=self.leader_ctx,
                action=Action.QUALIFICATION_REQUEST_INVALIDATED,
                target_type="QUALIFICATION_REQUEST",
                target_id=1,
                result=Result.SUCCESS,
                before_data={"status": "PENDING"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
            )
        self.assertEqual(AuditLog.objects.count(), 1)


class QualificationRequestPolicyFieldMigrationTests(MySQLTransactionTestCase):
    def test_incremental_migration_preserves_existing_rows_and_defaults_empty(self):
        executor = MigrationExecutor(connection)
        executor.migrate([("qualification", "0001_initial")])
        old_apps = executor.loader.project_state([("qualification", "0001_initial")]).apps
        OldRequest = old_apps.get_model("qualification", "QualificationRequest")
        now = timezone.now()
        user = User.objects.create(username="migration-member")
        leader = User.objects.create(username="migration-leader")
        lab = Lab.objects.create(name="migration-lab", created_by=leader)
        membership = LabMembership.objects.create(user=user, lab=lab)
        category = EquipmentCategory.objects.create(lab=lab, name="migration-category")
        old_rows = []
        for status in ("PENDING", "APPROVED", "REJECTED", "INVALIDATED"):
            old_rows.append(OldRequest.objects.create(
                requested_by_id=user.pk,
                beneficiary_membership_id=membership.pk,
                category_id=category.pk,
                trainer="trainer",
                training_date=now.date(),
                training_evidence="historical evidence",
                expected_training_version=1,
                status=status,
            ))
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([("qualification", "0002_qualificationrequest_invalidated_reason")])
            for old_row, expected_status in zip(old_rows, ("PENDING", "APPROVED", "REJECTED", "INVALIDATED")):
                row = QualificationRequest.objects.get(pk=old_row.pk)
                self.assertEqual((row.status, row.invalidated_reason), (expected_status, ""))
            new_row = QualificationRequest.objects.create(
                requested_by=user, beneficiary_membership=membership, category=category,
                trainer="trainer", training_date=now.date(), training_evidence="new evidence",
                expected_training_version=1, status="INVALIDATED",
                invalidated_reason="POLICY_CHANGED",
            )
            new_row.refresh_from_db()
            self.assertEqual((new_row.status, new_row.invalidated_reason),
                             ("INVALIDATED", "POLICY_CHANGED"))
        finally:
            MigrationExecutor(connection).migrate(
                [("qualification", "0002_qualificationrequest_invalidated_reason")]
            )