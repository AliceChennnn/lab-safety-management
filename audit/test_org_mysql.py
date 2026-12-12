from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_savepoint, business_transaction
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership, LabRequestStatus
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class OrgAuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(AuditLog, LabCreationRequest, LabJoinRequest, LabMembership)
        self.applicant = User.objects.create(username="applicant")
        self.admin = User.objects.create(username="admin", account_type=User.AccountType.ADMIN)
        self.leader = User.objects.create(username="leader")
        self.lab = Lab.objects.create(name="Existing lab", created_by=self.leader)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        self.submission = OperationContext(
            self.applicant.pk, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
            timezone.now(), "audit-submit", "audit-submit", "192.0.2.1",
        )
        self.creation_review = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
            timezone.now(), "audit-review", "audit-review", None,
        )
        self.join_submission = OperationContext(
            self.applicant.pk, ActorRole.BUSINESS_USER, Scope.LAB, self.lab.pk,
            timezone.now(), "join-submit", "join-submit", None,
        )
        self.join_review = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            timezone.now(), "join-review", "join-review", None,
        )

    def assert_success_log(self, log, *, ctx, action, target_type, request, before, after):
        log.refresh_from_db()
        self.assertEqual(
            (log.action, log.target_type, log.target_id, log.result, log.before_data, log.after_data),
            (action, target_type, request.pk, Result.SUCCESS, before, after),
        )
        self.assertEqual(
            (log.actor_id, log.actor_role, log.scope, log.lab_id, log.request_id, log.occurred_at, log.source_ip),
            (ctx.actor_id, ctx.actor_role, ctx.scope, ctx.lab_id, ctx.request_id, ctx.now, ctx.source_ip),
        )
        self.assertEqual(log.reason_code, "")
        self.assertEqual(log.detail, "")

    def test_creation_submission_approval_and_rejection_are_platform_logs(self):
        target = "LAB_CREATION_REQUEST"
        pending = {"status": LabRequestStatus.PENDING}
        decisions = (
            (Action.LAB_CREATION_APPROVED, LabRequestStatus.APPROVED),
            (Action.LAB_CREATION_REJECTED, LabRequestStatus.REJECTED),
        )
        for action, status in decisions:
            with self.subTest(action=action):
                with business_transaction(), business_savepoint():
                    request = LabCreationRequest.objects.create(
                        applicant=self.applicant, proposed_name="Proposed lab",
                        proposed_description="Private description",
                    )
                    submitted = record_event(
                        ctx=self.submission, action=Action.LAB_CREATION_SUBMITTED, result=Result.SUCCESS,
                        target_type=target, target_id=request.pk, after_data=pending,
                    )
                self.assert_success_log(
                    submitted, ctx=self.submission, action=Action.LAB_CREATION_SUBMITTED,
                    target_type=target, request=request, before=None, after=pending,
                )

                with business_transaction(), business_savepoint():
                    request = LabCreationRequest.objects.select_for_update().get(pk=request.pk)
                    after = {"status": status}
                    if status == LabRequestStatus.APPROVED:
                        request.created_lab = Lab.objects.create(name="Approved lab", created_by=self.applicant)
                        after["created_lab_id"] = request.created_lab_id
                    else:
                        request.review_reason = "Private review text"
                    request.status = status
                    request.reviewed_by = self.admin
                    request.save()
                    reviewed = record_event(
                        ctx=self.creation_review, action=action, result=Result.SUCCESS,
                        target_type=target, target_id=request.pk, before_data=pending, after_data=after,
                    )
                request.refresh_from_db()
                self.assertEqual(request.status, status)
                self.assert_success_log(
                    reviewed, ctx=self.creation_review, action=action,
                    target_type=target, request=request, before=pending, after=after,
                )

    def test_join_submission_approval_and_rejection_are_lab_logs(self):
        target = "LAB_JOIN_REQUEST"
        pending = {"status": LabRequestStatus.PENDING}
        decisions = (
            (Action.LAB_JOIN_REJECTED, LabRequestStatus.REJECTED),
            (Action.LAB_JOIN_APPROVED, LabRequestStatus.APPROVED),
        )
        for action, status in decisions:
            with self.subTest(action=action):
                with business_transaction(), business_savepoint():
                    request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
                    submitted = record_event(
                        ctx=self.join_submission, action=Action.LAB_JOIN_SUBMITTED, result=Result.SUCCESS,
                        target_type=target, target_id=request.pk, after_data=pending,
                    )
                self.assert_success_log(
                    submitted, ctx=self.join_submission, action=Action.LAB_JOIN_SUBMITTED,
                    target_type=target, request=request, before=None, after=pending,
                )

                with business_transaction(), business_savepoint():
                    request = LabJoinRequest.objects.select_for_update().get(pk=request.pk)
                    after = {"status": status}
                    if status == LabRequestStatus.APPROVED:
                        request.created_membership = LabMembership.objects.create(user=self.applicant, lab=self.lab)
                        after["created_membership_id"] = request.created_membership_id
                    else:
                        request.review_reason = "Private review text"
                    request.status = status
                    request.reviewed_by = self.leader
                    request.save()
                    reviewed = record_event(
                        ctx=self.join_review, action=action, result=Result.SUCCESS,
                        target_type=target, target_id=request.pk, before_data=pending, after_data=after,
                    )
                request.refresh_from_db()
                self.assertEqual(request.status, status)
                self.assert_success_log(
                    reviewed, ctx=self.join_review, action=action,
                    target_type=target, request=request, before=pending, after=after,
                )

    def test_rollback_removes_success_and_independent_denial_persists(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        denied_ctx = DeniedAuditContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.join_review.now, self.join_review.request_id, None,
        )
        with self.assertRaises(StateConflict), business_transaction(), business_savepoint():
            locked = LabJoinRequest.objects.select_for_update().get(pk=request.pk)
            locked.status = LabRequestStatus.REJECTED
            locked.save(update_fields=["status"])
            record_event(
                ctx=self.join_review, action=Action.LAB_JOIN_REJECTED, result=Result.SUCCESS,
                target_type="LAB_JOIN_REQUEST", target_id=request.pk,
                before_data={"status": LabRequestStatus.PENDING}, after_data={"status": LabRequestStatus.REJECTED},
            )
            with self.assertRaises(ValueError):
                record_denial(ctx=denied_ctx, action=Action.LAB_JOIN_REJECTED, result=Result.DENIED,
                              reason_code="STATE_CONFLICT")
            raise StateConflict()

        request.refresh_from_db()
        self.assertEqual(request.status, LabRequestStatus.PENDING)
        self.assertFalse(AuditLog.objects.exists())
        denial = record_denial(
            ctx=denied_ctx, action=Action.LAB_JOIN_REJECTED, result=Result.DENIED, reason_code="STATE_CONFLICT",
            target_type="LAB_JOIN_REQUEST", target_id=request.pk,
        )
        self.assertEqual(AuditLog.objects.count(), 1)
        denial.refresh_from_db()
        self.assertEqual(
            (denial.result, denial.reason_code, denial.target_id, denial.lab_id),
            (Result.DENIED, "STATE_CONFLICT", request.pk, self.lab.pk),
        )
        self.assertIsNone(denial.before_data)
        self.assertIsNone(denial.after_data)

    def test_audit_insert_failure_rolls_back_business_write(self):
        missing_actor = OperationContext(
            2**63 - 1, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
            self.submission.now, "audit-failure", "audit-failure", None,
        )
        with self.assertRaises(IntegrityError), business_transaction(), business_savepoint():
            request = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="Proposed lab")
            record_event(
                ctx=missing_actor, action=Action.LAB_CREATION_SUBMITTED, result=Result.SUCCESS,
                target_type="LAB_CREATION_REQUEST", target_id=request.pk, after_data={"status": "PENDING"},
            )

        self.assertFalse(LabCreationRequest.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        failed = record_denial(
            ctx=DeniedAuditContext(
                self.applicant.pk, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
                self.submission.now, self.submission.request_id, None,
            ),
            action=Action.LAB_CREATION_SUBMITTED, result=Result.FAILED, reason_code="SERVICE_UNAVAILABLE",
        )
        failed.refresh_from_db()
        self.assertEqual((failed.result, failed.reason_code), (Result.FAILED, "SERVICE_UNAVAILABLE"))
        self.assertIsNone(failed.target_id)

    def test_success_rejects_plain_atomic_without_public_write_lock(self):
        request = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="Proposed lab")
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            record_event(
                ctx=self.submission, action=Action.LAB_CREATION_SUBMITTED, result=Result.SUCCESS,
                target_type="LAB_CREATION_REQUEST", target_id=request.pk, after_data={"status": "PENDING"},
            )
        self.assertFalse(AuditLog.objects.exists())
