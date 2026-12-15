from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import OperationalError, connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit import services as audit
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError, ResourceNotFound, StateConflict,
)
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from notice.models import Notification
from notice.services import NotificationContractError, NotificationEventConflict, create_notifications
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from tests.mysql import BusinessMySQLTestCase

from . import qualification as workflow

_QUAL_ACTIONS = (
    "QUALIFICATION_SUBMITTED", "QUALIFICATION_APPROVED", "QUALIFICATION_REJECTED", "QUALIFICATION_GRANTED",
)


def _last_activity(session):
    return parse_datetime(session.get_decoded().get("last_activity_at"))


class QualificationWorkflowTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_ctx = self.login("owner")
        self.member, self.member_ctx = self.login("member")
        self.lab = Lab.objects.create(name="Lab", created_by=self.owner)
        self.leader = LabMembership.objects.create(lab=self.lab, user=self.owner, role="LEADER")
        self.membership = LabMembership.objects.create(lab=self.lab, user=self.member, role="MEMBER")
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Category", training_version=2)
        self.training = dict(trainer="private trainer", training_date=timezone.localdate(),
                             training_evidence="private evidence")

    def login(self, username):
        secret = uuid4().hex
        user = User.objects.create_user(username=username, password=secret)
        login = authenticate_login(username=username, password=secret, expected_type="BUSINESS",
                                   request_ctx=LoginRequest(uuid4().hex, None))
        return user, RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def fresh(self, ctx):
        return replace(ctx, request_id=uuid4().hex)

    def submit(self, ctx=None, **overrides):
        fields = dict(request_ctx=ctx or self.member_ctx, lab_id=self.lab.pk, category_id=self.category.pk,
                      **self.training)
        return workflow.submit_qualification_request(**(fields | overrides))

    def approve(self, ctx=None, **overrides):
        return workflow.approve_qualification_request(
            **dict(request_ctx=self.fresh(ctx or self.owner_ctx), lab_id=self.lab.pk) | overrides)

    def reject(self, ctx=None, **overrides):
        return workflow.reject_qualification_request(
            **dict(request_ctx=self.fresh(ctx or self.owner_ctx), lab_id=self.lab.pk, review_reason="private reason")
            | overrides)

    def grant(self, ctx=None, **overrides):
        return workflow.grant_qualification(
            **dict(request_ctx=self.fresh(ctx or self.owner_ctx), lab_id=self.lab.pk,
                   beneficiary_membership_id=self.membership.pk, category_id=self.category.pk, **self.training)
            | overrides)

    def other_member(self, username="second"):
        return self.login(username)

    # --- normal paths -------------------------------------------------------------------

    def test_submission_and_approval_bind_real_beneficiary_and_notifications(self):
        request = self.submit()
        self.assertEqual((request.status, request.beneficiary_membership_id, request.requested_by_id),
                         ("PENDING", self.membership.pk, self.member.pk))
        notice = Notification.objects.get(event_type="QUALIFICATION_SUBMITTED")
        self.assertEqual((notice.recipient_id, notice.target_type, notice.target_id, notice.lab_id),
                         (self.owner.pk, "QUALIFICATION_REQUEST", request.pk, self.lab.pk))
        self.assertEqual(notice.event_key, f"qualification_request:{request.pk}:1:submitted")
        result = self.approve(request_id=request.pk)
        self.assertEqual(result.status, "APPROVED")
        grant = Qualification.objects.get(pk=result.granted_qualification_id)
        self.assertEqual((grant.membership_id, grant.category_id, grant.training_version),
                         (self.membership.pk, self.category.pk, 2))
        self.assertEqual((grant.granted_by_id, grant.granted_at), (self.owner.pk, result.reviewed_at))
        notice = Notification.objects.get(event_type="QUALIFICATION_APPROVED")
        self.assertEqual((notice.recipient_id, notice.target_id), (self.member.pk, request.pk))
        self.assertEqual(notice.event_key, f"qualification_request:{request.pk}:2:approved")
        for log in AuditLog.objects.filter(action__in=_QUAL_ACTIONS):
            self.assertNotIn("private", str(log.before_data) + str(log.after_data))

    def test_rejection_and_direct_grant(self):
        request = self.submit()
        result = self.reject(request_id=request.pk)
        self.assertEqual((result.status, result.review_reason), ("REJECTED", "private reason"))
        self.assertEqual(Notification.objects.get(event_type="QUALIFICATION_REJECTED").recipient_id, self.member.pk)
        self.assertFalse(Qualification.objects.exists())
        grant = self.grant()
        self.assertEqual((grant.membership_id, grant.category_id), (self.membership.pk, self.category.pk))
        self.assertEqual(Notification.objects.get(event_type="QUALIFICATION_GRANTED").recipient_id, self.member.pk)

    def test_sole_leader_self_grant_and_pending_self_approval_denied(self):
        request = self.submit(ctx=self.owner_ctx)
        # The review request reaches the only effective leader even when it is the applicant.
        self.assertEqual(Notification.objects.get(event_type="QUALIFICATION_SUBMITTED").recipient_id, self.owner.pk)
        with self.assertRaises(AccessDenied):
            self.approve(request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        grant = self.grant(beneficiary_membership_id=self.leader.pk)
        self.assertEqual(grant.membership_id, self.leader.pk)
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_GRANTED", result="SUCCESS").count(), 1)
        denied = AuditLog.objects.get(action="QUALIFICATION_APPROVED", result="DENIED")
        self.assertEqual((denied.actor_id, denied.reason_code, denied.target_type, denied.target_id),
                         (self.owner.pk, "PERMISSION_DENIED", "", None))

    def test_temporary_deadline_must_be_after_lock_time(self):
        deadline = timezone.now() + timedelta(days=3)
        request = self.submit(requested_expires_at=deadline)
        self.assertEqual(request.requested_expires_at, deadline)
        approved = self.approve(request_id=request.pk)
        self.assertEqual(Qualification.objects.get(pk=approved.granted_qualification_id).expires_at, deadline)

        another = EquipmentCategory.objects.create(lab=self.lab, name="Another")
        for value in (timezone.now() - timedelta(seconds=1), timezone.localdate()):
            with self.subTest(value=value), self.assertRaises(InvalidInput):
                self.submit(ctx=self.fresh(self.member_ctx), category_id=another.pk, requested_expires_at=value)
        self.assertFalse(QualificationRequest.objects.filter(category=another).exists())

        third = EquipmentCategory.objects.create(lab=self.lab, name="Third")
        with self.assertRaises(InvalidInput):
            self.grant(category_id=third.pk, expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(Qualification.objects.filter(category=third).exists())

    # --- role, separation of duty and object binding -------------------------------------

    def test_self_grant_needs_both_formal_and_effective_single_leader(self):
        colleague, _ = self.other_member("colleague")
        LabMembership.objects.create(lab=self.lab, user=colleague, role="LEADER")
        with self.assertRaises(AccessDenied):
            self.grant(beneficiary_membership_id=self.leader.pk)
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(Notification.objects.exists())
        # A disabled formal leader still precludes the exception while only one leader is effective.
        colleague.is_active = False
        colleague.save(update_fields=["is_active"])
        with self.assertRaises(AccessDenied):
            self.grant(beneficiary_membership_id=self.leader.pk)
        self.assertFalse(Qualification.objects.exists())

    def test_member_refusal_writes_independent_denial_and_no_business_write(self):
        request = self.submit()
        for call in (lambda: self.approve(ctx=self.member_ctx, request_id=request.pk),
                     lambda: self.reject(ctx=self.member_ctx, request_id=request.pk),
                     lambda: self.grant(ctx=self.member_ctx)):
            with self.subTest(call=call), self.assertRaises(AccessDenied):
                call()
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(Notification.objects.filter(
            event_type__in=["QUALIFICATION_APPROVED", "QUALIFICATION_REJECTED", "QUALIFICATION_GRANTED"]).exists())
        denied = AuditLog.objects.filter(actor=self.member, result="DENIED")
        self.assertEqual(set(denied.values_list("reason_code", flat=True)), {"PERMISSION_DENIED"})
        self.assertEqual(set(denied.values_list("scope", flat=True)), {"PLATFORM"})
        self.assertFalse(denied.exclude(lab=None).exists())
        self.assertFalse(denied.exclude(target_id=None).exists())

    def test_approval_rejects_role_and_beneficiary_tampering(self):
        request = self.submit()
        with self.assertRaises(AccessDenied):
            self.approve(ctx=self.member_ctx, request_id=request.pk)
        other = Lab.objects.create(name="Other", created_by=self.owner)
        LabMembership.objects.create(lab=other, user=self.owner, role="LEADER")
        with self.assertRaises(ResourceNotFound):
            workflow.approve_qualification_request(request_ctx=self.fresh(self.owner_ctx), lab_id=other.pk,
                                                   request_id=request.pk)
        with self.assertRaises(TypeError):
            workflow.approve_qualification_request(request_ctx=self.fresh(self.owner_ctx), lab_id=self.lab.pk,
                                                   request_id=request.pk, beneficiary_membership_id=self.leader.pk)
        with self.assertRaises(TypeError):
            workflow.approve_qualification_request(request_ctx=self.fresh(self.owner_ctx), lab_id=self.lab.pk,
                                                   request_id=request.pk, category_id=self.category.pk)
        self.assertFalse(Qualification.objects.exists())

    def test_grant_rejects_cross_lab_membership_and_category(self):
        other = Lab.objects.create(name="Other", created_by=self.owner)
        outsider, _ = self.other_member("outsider")
        foreign_membership = LabMembership.objects.create(lab=other, user=outsider)
        foreign_category = EquipmentCategory.objects.create(lab=other, name="Foreign")
        for kwargs in (dict(beneficiary_membership_id=foreign_membership.pk, category_id=self.category.pk),
                       dict(beneficiary_membership_id=self.membership.pk, category_id=foreign_category.pk)):
            with self.subTest(**kwargs), self.assertRaises(ResourceNotFound):
                self.grant(**kwargs)
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_category_without_requirement_is_refused(self):
        exempt = EquipmentCategory.objects.create(lab=self.lab, name="Exempt", requires_qualification=False)
        for call in (lambda: self.submit(category_id=exempt.pk), lambda: self.grant(category_id=exempt.pk)):
            with self.subTest(call=call), self.assertRaises(StateConflict):
                call()
        self.assertFalse(QualificationRequest.objects.exists())
        self.assertFalse(Qualification.objects.exists())

    def test_rejection_requires_a_reason_and_creates_no_grant(self):
        request = self.submit()
        for reason in ("", "   ", "x" * 501):
            with self.subTest(reason=reason), self.assertRaises(InvalidInput):
                self.reject(request_id=request.pk, review_reason=reason)
        request.refresh_from_db()
        self.assertEqual((request.status, request.reviewed_by_id, request.review_reason), ("PENDING", None, ""))
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(Notification.objects.filter(event_type="QUALIFICATION_REJECTED").exists())

    # --- duplicate acquisition, versions and membership history --------------------------

    def test_pending_and_existing_qualification_block_a_second_first_acquisition(self):
        request = self.submit()
        with self.assertRaises(StateConflict):
            self.submit(ctx=self.fresh(self.member_ctx))
        self.approve(request_id=request.pk)
        for call in (lambda: self.submit(ctx=self.fresh(self.member_ctx)), lambda: self.grant()):
            with self.subTest(call=call), self.assertRaises(StateConflict):
                call()
        self.assertEqual(Qualification.objects.count(), 1)

    def test_version_old_membership_and_foreign_targets_are_rejected(self):
        request = self.submit()
        self.category.training_version += 1
        self.category.save(update_fields=["training_version"])
        with self.assertRaises(StateConflict):
            self.approve(request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        self.membership.status = "ENDED"
        self.membership.active_marker = None
        self.membership.save(update_fields=["status", "active_marker"])
        LabMembership.objects.create(lab=self.lab, user=self.member)
        with self.assertRaises(ResourceNotFound):
            self.approve(request_id=request.pk)
        foreign = Lab.objects.create(name="Foreign", created_by=self.owner)
        category = EquipmentCategory.objects.create(lab=foreign, name="Foreign")
        with self.assertRaises(ResourceNotFound):
            self.submit(ctx=self.fresh(self.member_ctx), category_id=category.pk)
        self.assertFalse(Qualification.objects.exists())

    def test_rejoined_member_keeps_history_and_the_old_request_stays_unusable(self):
        request = self.submit()
        self.membership.status = "ENDED"
        self.membership.active_marker = None
        self.membership.save(update_fields=["status", "active_marker"])
        rejoined = LabMembership.objects.create(lab=self.lab, user=self.member)
        with self.assertRaises(ResourceNotFound):
            self.approve(request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        replacement = self.submit(ctx=self.fresh(self.member_ctx))
        self.assertEqual(replacement.beneficiary_membership_id, rejoined.pk)
        approved = self.approve(request_id=replacement.pk)
        stored = Qualification.objects.get(pk=approved.granted_qualification_id)
        self.assertEqual(stored.membership_id, rejoined.pk)
        self.assertFalse(Qualification.objects.filter(membership_id=self.membership.pk).exists())

    # --- notifications and audit --------------------------------------------------------

    def test_submission_notifies_every_effective_leader_only(self):
        active_leader, _ = self.other_member("active_leader")
        disabled_leader, _ = self.other_member("disabled_leader")
        former_leader, _ = self.other_member("former_leader")
        LabMembership.objects.create(lab=self.lab, user=active_leader, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=disabled_leader, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=former_leader, role="LEADER")
        User.objects.filter(pk=disabled_leader.pk).update(is_active=False)
        LabMembership.objects.filter(user=former_leader).update(status="ENDED", active_marker=None)
        request = self.submit()
        notice = Notification.objects.filter(event_type="QUALIFICATION_SUBMITTED", target_id=request.pk)
        self.assertCountEqual(notice.values_list("recipient_id", flat=True), [self.owner.pk, active_leader.pk])
        self.assertFalse(notice.filter(recipient_id__in=[disabled_leader.pk, former_leader.pk]).exists())
        self.assertFalse(notice.filter(recipient_id=self.member.pk).exists())

    def test_review_result_notifies_only_the_applicant(self):
        request = self.submit()
        Notification.objects.all().delete()
        self.approve(request_id=request.pk)
        notice = Notification.objects.get()
        self.assertEqual((notice.recipient_id, notice.event_type, notice.target_id, notice.target_type),
                         (self.member.pk, "QUALIFICATION_APPROVED", request.pk, "QUALIFICATION_REQUEST"))
        self.assertFalse(Notification.objects.filter(event_type="QUALIFICATION_GRANTED").exists())

    def test_success_audit_snapshots_cover_all_four_actions(self):
        second, second_ctx = self.other_member()
        second_membership = LabMembership.objects.create(lab=self.lab, user=second)
        approved = self.submit()
        grant = self.approve(request_id=approved.pk)
        rejected = self.submit(ctx=self.fresh(second_ctx))
        self.reject(request_id=rejected.pk)
        direct = self.grant(beneficiary_membership_id=second_membership.pk)
        logs = list(AuditLog.objects.filter(result="SUCCESS", action__in=_QUAL_ACTIONS))
        self.assertEqual(len(logs), 5)
        logs = {(log.action, log.target_id): log for log in logs}
        submitted = logs[("QUALIFICATION_SUBMITTED", approved.pk)]
        self.assertEqual((submitted.target_type, submitted.before_data, submitted.after_data),
                         ("QUALIFICATION_REQUEST", None, {"status": "PENDING"}))
        self.assertIn(("QUALIFICATION_SUBMITTED", rejected.pk), logs)
        approved_log = logs[("QUALIFICATION_APPROVED", approved.pk)]
        self.assertEqual((approved_log.target_type, approved_log.before_data, approved_log.after_data),
                         ("QUALIFICATION_REQUEST", {"status": "PENDING"},
                          {"status": "APPROVED", "qualification_id": grant.granted_qualification_id}))
        rejected_log = logs[("QUALIFICATION_REJECTED", rejected.pk)]
        self.assertEqual((rejected_log.before_data, rejected_log.after_data),
                         ({"status": "PENDING"}, {"status": "REJECTED"}))
        granted_log = logs[("QUALIFICATION_GRANTED", direct.pk)]
        self.assertEqual((granted_log.target_type, granted_log.before_data, granted_log.after_data),
                         ("QUALIFICATION", None, {"status": "ACTIVE"}))
        for key, log in logs.items():
            # Self-service submissions are written by a verified member; review and grant by a leader.
            role = "MEMBER" if key[0] == "QUALIFICATION_SUBMITTED" else "LEADER"
            self.assertEqual((log.scope, log.lab_id, log.actor_role, log.reason_code),
                             ("LAB", self.lab.pk, role, ""))
        # Approval already reports the grant, so it does not add a second GRANTED event.
        self.assertFalse(AuditLog.objects.filter(action="QUALIFICATION_GRANTED",
                                                 target_id=grant.granted_qualification_id).exists())

    def test_audit_snapshot_rejects_sensitive_and_wrong_fields(self):
        ctx = OperationContext(self.owner.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, timezone.now(), "x", "x", None)
        values = dict(ctx=ctx, action="QUALIFICATION_APPROVED", result="SUCCESS",
                      target_type="QUALIFICATION_REQUEST", target_id=1, before_data={"status": "PENDING"},
                      after_data={"status": "APPROVED", "qualification_id": 2})
        with business_transaction():
            for change in ({"after_data": {"status": "APPROVED", "qualification_id": 2, "training_evidence": "x"}},
                           {"after_data": {"status": "APPROVED", "qualification_id": True}},
                           {"ctx": replace(ctx, actor_role=ActorRole.MEMBER)}, {"target_type": "USER"},
                           {"target_type": "QUALIFICATION"}, {"before_data": {"status": "REJECTED"}},
                           {"reason_code": "x"}, {"result": "DENIED"}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    audit.record_event(**(values | change))

    def test_notification_key_conflict_rolls_back_approval(self):
        request = self.submit()
        Notification.objects.create(recipient=self.member, lab=self.lab, event_type="QUALIFICATION_REJECTED",
                                    event_key=f"qualification_request:{request.pk}:2:approved", title="Wrong",
                                    content="Wrong", target_type="QUALIFICATION_REQUEST", target_id=request.pk)
        with self.assertRaises(NotificationEventConflict):
            self.approve(request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(request_id=self.owner_ctx.request_id, result="SUCCESS").exists())

    def test_replay_preserves_original_notification_and_read_status(self):
        request = self.submit()
        row = Notification.objects.get(event_type="QUALIFICATION_SUBMITTED")
        row.read_at = timezone.now()
        row.save(update_fields=["read_at"])
        ctx = OperationContext(self.member.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk, timezone.now(), "replay",
                               row.event_key, None)
        with business_transaction():
            lock_users(user_ids=[self.owner.pk])
            replay = create_notifications(recipient_ids=[self.owner.pk], event_type=row.event_type,
                                          event_key=row.event_key, data={}, ctx=ctx,
                                          target_type="QUALIFICATION_REQUEST", target_id=request.pk)
        self.assertEqual((replay[0].pk, replay[0].created_at, replay[0].read_at),
                         (row.pk, row.created_at, row.read_at))
        self.assertEqual(Notification.objects.count(), 1)

    # --- atomicity, session renewal and failure handling --------------------------------

    def test_audit_and_notice_failure_roll_back_business_and_session(self):
        before = Session.objects.values("session_data", "expire_date").get(pk=self.member_ctx.session_key)
        for target in ("audit.services.record_event", "notice.services.create_notifications"):
            with self.subTest(target=target), patch(target, side_effect=RuntimeError), self.assertRaises(RuntimeError):
                self.submit(ctx=self.fresh(self.member_ctx))
            self.assertFalse(QualificationRequest.objects.exists())
            self.assertFalse(Notification.objects.exists())
            self.assertEqual(Session.objects.values("session_data", "expire_date").get(
                pk=self.member_ctx.session_key), before)

    def test_approval_notice_failure_rolls_back_grant_status_and_activity(self):
        request = self.submit()
        before = Session.objects.values("session_data", "expire_date").get(pk=self.owner_ctx.session_key)
        with patch("notice.services.create_notifications", side_effect=NotificationContractError), \
                self.assertRaises(NotificationContractError):
            self.approve(request_id=request.pk)
        request.refresh_from_db()
        self.assertEqual((request.status, request.granted_qualification_id), ("PENDING", None))
        self.assertFalse(Qualification.objects.exists())
        self.assertEqual(Session.objects.values("session_data", "expire_date").get(
            pk=self.owner_ctx.session_key), before)

    def test_successful_write_renews_the_locked_session_only(self):
        before = Session.objects.get(pk=self.member_ctx.session_key)
        self.submit()
        after = Session.objects.get(pk=self.member_ctx.session_key)
        self.assertGreater(after.expire_date, before.expire_date)
        self.assertGreater(_last_activity(after), _last_activity(before))

    def test_nested_workflow_does_not_write_independent_audit(self):
        with transaction.atomic(), self.assertRaises(transaction.TransactionManagementError):
            self.submit()
        self.assertFalse(AuditLog.objects.filter(request_id=self.member_ctx.request_id).exists())

    def test_invalid_session_and_direct_grant_duplicate(self):
        User.objects.filter(pk=self.member.pk).update(session_version=self.member.session_version + 1)
        with self.assertRaises(AuthRequired):
            self.submit()
        self.assertFalse(QualificationRequest.objects.exists())
        self.grant()
        with self.assertRaises(StateConflict):
            self.grant()
        self.assertEqual(Qualification.objects.count(), 1)

    # --- concurrency --------------------------------------------------------------------

    def test_duplicate_approval_on_two_connections_produces_one_grant(self):
        second, second_ctx = self.other_member()
        LabMembership.objects.create(user=second, lab=self.lab, role="LEADER")
        request = self.submit()
        barrier = Barrier(2)

        def approve(ctx):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    connection_id = cursor.fetchone()[0]
                barrier.wait(timeout=10)
                try:
                    workflow.approve_qualification_request(request_ctx=ctx, lab_id=self.lab.pk, request_id=request.pk)
                    outcome = "approved"
                except StateConflict:
                    outcome = "conflict"
                return connection_id, outcome
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result(timeout=30) for future in
                       (pool.submit(approve, self.owner_ctx), pool.submit(approve, second_ctx))]
        self.assertNotEqual(results[0][0], results[1][0])
        self.assertCountEqual([value for _, value in results], ["approved", "conflict"])
        self.assertEqual(Qualification.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(event_type="QUALIFICATION_APPROVED").count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_APPROVED", result="SUCCESS").count(), 1)

    def test_session_revocation_during_user_lock_wait_rejects_without_side_effects(self):
        waiting = Event()
        snapshot = Session.objects.values("session_data", "expire_date").get(pk=self.member_ctx.session_key)

        def observe(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and User._meta.db_table in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.execute_wrapper(observe):
                    try:
                        self.submit()
                    except Exception as error:
                        return error
                return None
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=self.member.pk)
                pending = pool.submit(submit)
                self.assertTrue(waiting.wait(10))
                self.assertFalse(pending.done())
                user.session_version += 1
                user.save(update_fields=["session_version"])
            error = pending.result(timeout=20)
        self.assertIsInstance(error, AuthRequired)
        self.assertEqual(Session.objects.values("session_data", "expire_date").get(
            pk=self.member_ctx.session_key), snapshot)
        self.assertFalse(QualificationRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        denial = AuditLog.objects.get(result="DENIED")
        self.assertEqual((denial.reason_code, denial.actor_id, denial.scope), ("AUTH_REQUIRED", None, "PLATFORM"))

    def test_leader_demoted_during_lock_wait_cannot_grant(self):
        waiting = Event()

        def observe(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and User._meta.db_table in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def grant():
            try:
                with connection.execute_wrapper(observe):
                    try:
                        self.grant()
                    except Exception as error:
                        return error
                return None
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                User.objects.select_for_update().get(pk=self.owner.pk)
                pending = pool.submit(grant)
                self.assertTrue(waiting.wait(10))
                self.assertFalse(pending.done())
                LabMembership.objects.filter(pk=self.leader.pk).update(role="MEMBER")
            error = pending.result(timeout=20)
        self.assertIsInstance(error, AccessDenied)
        self.assertFalse(Qualification.objects.exists())
        self.assertFalse(Notification.objects.exists())

    # --- transaction outcome -------------------------------------------------------------

    def test_unknown_commit_and_post_commit_errors_do_not_retry_or_audit_failure(self):
        real_commit = connection.commit

        def lost_ack():
            real_commit()
            raise OperationalError("injected")

        with (patch.object(connection, "commit", side_effect=lost_ack),
              self.assertLogs("common.transactions", "ERROR"), self.assertRaises(CommitOutcomeUnknown)):
            self.submit()
        self.assertEqual(QualificationRequest.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(request_id=self.member_ctx.request_id, result="SUCCESS").count(), 1)
        self.assertFalse(AuditLog.objects.filter(request_id=self.member_ctx.request_id, result="FAILED").exists())

        def notify_then_fail(**kwargs):
            transaction.on_commit(lambda: (_ for _ in ()).throw(RuntimeError("injected")))
            return create_notifications(**kwargs)

        with patch("notice.services.create_notifications", side_effect=notify_then_fail), \
                self.assertRaises(PostCommitError):
            self.approve(request_id=QualificationRequest.objects.get().pk)
        self.assertEqual(Qualification.objects.count(), 1)
        self.assertFalse(AuditLog.objects.filter(request_id=self.owner_ctx.request_id, result="FAILED").exists())