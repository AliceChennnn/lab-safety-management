from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from accounts.models import User
from accounts.permissions import require_authenticated
from accounts.services import LoginRequest, authenticate_login
from audit import services as audit
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, CommitOutcomeUnknown, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from notice.events import EVENTS
from notice.models import Notification
from notice.services import NotificationContractError
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from . import equipment as workflow


class EquipmentWorkflowTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.actor = User.objects.create_user(username="leader")
        self.lab = Lab.objects.create(name="Lab", created_by=self.actor)
        self.member = LabMembership.objects.create(user=self.actor, lab=self.lab, role="LEADER")
        self.ctx = self.login(self.actor)

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        login = authenticate_login(
            username=user.username, password=secret, expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def second(self):
        other = User.objects.create_user(username="reviewer")
        LabMembership.objects.create(user=other, lab=self.lab, role="LEADER")
        return self.login(other)

    def create(self, **kwargs):
        return workflow.create_category(**(dict(
            request_ctx=self.ctx, lab_id=self.lab.pk, name="new", reason="New teaching lab",
            requires_qualification=False, description="private description",
        ) | kwargs))

    def log(self, ctx):
        return AuditLog.objects.get(request_id=ctx.request_id)

    def test_direct_and_sole_paths_log_persisted_safety_fields_only(self):
        category = self.create()
        log = self.log(self.ctx)
        self.assertEqual((log.action, log.target_id, log.actor_id, log.lab_id),
                         ("EQUIPMENT_CATEGORY_CREATED", category.pk, self.actor.pk, self.lab.pk))
        self.assertEqual(log.after_data, {
            "requires_qualification": False, "approval_mode": "AUTO", "approval_path": "SOLE_LEADER",
            "reason": "New teaching lab",
        })
        self.assertFalse(Notification.objects.exists())
        ctx = replace(self.ctx, request_id=uuid4().hex)
        category = self.create(request_ctx=ctx, requires_qualification=True)
        self.assertEqual(self.log(ctx).after_data["approval_path"], "DIRECT")
        ctx = replace(ctx, request_id=uuid4().hex)
        item = workflow.add_equipment(request_ctx=ctx, lab_id=self.lab.pk, category_id=category.pk,
                                      name="test", asset_code="A", reason="Teaching")
        log = self.log(ctx)
        self.assertEqual((log.action, log.target_id, log.after_data["category_id"]),
                         ("EQUIPMENT_CREATED", item.pk, category.pk))

    def test_ordinary_edits_log_changed_field_names_only(self):
        category = self.create()
        item = Equipment.objects.create(category=category, lab=self.lab, name="test", asset_code="A")
        ctx = replace(self.ctx, request_id=uuid4().hex)
        workflow.edit_equipment_details(request_ctx=ctx, lab_id=self.lab.pk, equipment_id=item.pk,
                                        name="test", location="private room", description="")
        self.assertEqual(self.log(ctx).after_data, {"changed_fields": ["location"]})
        ctx = replace(ctx, request_id=uuid4().hex)
        workflow.edit_category_details(request_ctx=ctx, lab_id=self.lab.pk, category_id=category.pk,
                                       name="renamed", description="")
        self.assertEqual(self.log(ctx).after_data, {"changed_fields": ["name", "description"]})

    def test_revoked_session_denial_is_anonymous(self):
        Session.objects.filter(pk=self.ctx.session_key).delete()
        with self.assertRaises(AuthRequired):
            self.create()
        log = self.log(self.ctx)
        self.assertEqual((log.actor_id, log.lab_id, log.result), (None, None, "DENIED"))

    def test_session_version_revoked_while_equipment_waits_for_user_lock(self):
        self.second()
        waiting = Event()
        session_before = Session.objects.values("session_data", "expire_date").get(pk=self.ctx.session_key)
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            owner_connection_id = cursor.fetchone()[0]

        def observe_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and User._meta.db_table in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    worker_connection_id = cursor.fetchone()[0]
                with connection.execute_wrapper(observe_lock):
                    try:
                        self.create()
                    except Exception as error:
                        return worker_connection_id, error
                return worker_connection_id, None
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                actor = User.objects.select_for_update().get(pk=self.actor.pk)
                pending = pool.submit(submit)
                reached_lock = waiting.wait(10)
                if pending.done():
                    self.fail(f"Workflow exited before the account lock: {pending.result()!r}")
                self.assertTrue(reached_lock, "Workflow did not reach the account lock")
                actor.session_version += 1
                actor.save(update_fields=["session_version"])
            worker_connection_id, error = pending.result(timeout=20)

        self.assertNotEqual(worker_connection_id, owner_connection_id)
        self.assertIsInstance(error, AuthRequired)
        with self.assertRaises(AuthRequired):
            require_authenticated(self.ctx)
        self.assertEqual(Session.objects.values("session_data", "expire_date").get(pk=self.ctx.session_key),
                         session_before)
        self.assertFalse(EquipmentCategory.objects.exists())
        self.assertFalse(Equipment.objects.exists())
        self.assertFalse(EquipmentPolicyRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        logs = list(AuditLog.objects.filter(request_id=self.ctx.request_id))
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0].actor_id, logs[0].result, logs[0].reason_code),
                         (None, "DENIED", "AUTH_REQUIRED"))

    def test_demoted_leader_cannot_create(self):
        self.member.role = "MEMBER"
        self.member.save()
        with self.assertRaises(AccessDenied):
            self.create()
        self.assertEqual(self.log(self.ctx).actor_role, "BUSINESS_USER")
        self.assertFalse(EquipmentCategory.objects.exists())

    def test_foreign_category_never_appears_in_denial(self):
        lab = Lab.objects.create(name="Other", created_by=self.actor)
        category = EquipmentCategory.objects.create(lab=lab, name="Foreign")
        with self.assertRaises(ResourceNotFound):
            workflow.add_equipment(request_ctx=self.ctx, lab_id=self.lab.pk, category_id=category.pk,
                                   name="test", asset_code="A", reason="New")
        self.assertIsNone(self.log(self.ctx).target_id)

    def test_missing_template_rolls_back_session_request_and_success(self):
        self.second()
        before = Session.objects.get(pk=self.ctx.session_key)
        events = {key: val for key, val in EVENTS.items() if key != "EQUIPMENT_POLICY_SUBMITTED"}
        with patch("notice.services.EVENTS", events), self.assertRaises(NotificationContractError):
            self.create()
        self.assertFalse(EquipmentPolicyRequest.objects.exists())
        self.assertEqual(self.log(self.ctx).result, "FAILED")
        self.assertEqual(Session.objects.get(pk=self.ctx.session_key).expire_date, before.expire_date)

    def test_approval_notifications_exclude_self_and_use_actual_request(self):
        other = self.second()
        req = self.create()
        self.assertEqual(Notification.objects.get().recipient_id, other.actor_id)
        self.assertEqual(self.log(self.ctx).action, "EQUIPMENT_POLICY_SUBMITTED")
        result = workflow.approve_creation_request(request_ctx=other, lab_id=self.lab.pk, request_id=req.pk)
        self.assertEqual(result.status, "APPROVED")
        log = self.log(other)
        self.assertEqual((log.target_id, log.after_data["target_id"]), (req.pk, result.target_id))
        notice = Notification.objects.get(recipient=self.actor)
        self.assertEqual((notice.event_key, notice.target_id), (f"equipment_policy_request:{req.pk}:2:approved", req.pk))

    def test_reject_and_self_review_denial(self):
        other = self.second()
        req = self.create()
        with self.assertRaises(AccessDenied):
            workflow.approve_creation_request(request_ctx=self.ctx, lab_id=self.lab.pk, request_id=req.pk)
        result = workflow.reject_creation_request(request_ctx=other, lab_id=self.lab.pk,
                                                  request_id=req.pk, reason="No")
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(self.log(other).action, "EQUIPMENT_POLICY_REJECTED")
        self.assertFalse(EquipmentCategory.objects.exists())

    def test_stale_equipment_request_invalidated_not_approved(self):
        other = self.second()
        category = EquipmentCategory.objects.create(lab=self.lab, name="C", requires_qualification=False)
        req = workflow.add_equipment(request_ctx=self.ctx, lab_id=self.lab.pk, category_id=category.pk,
                                     name="test", asset_code="A", reason="New")
        category.policy_version += 1
        category.save()
        result = workflow.approve_creation_request(request_ctx=other, lab_id=self.lab.pk, request_id=req.pk)
        self.assertEqual(result.status, "INVALIDATED")
        self.assertEqual(self.log(other).action, "EQUIPMENT_POLICY_INVALIDATED")
        self.assertFalse(Equipment.objects.exists())
        notification = Notification.objects.get(recipient_id=self.actor.pk, event_type="EQUIPMENT_POLICY_INVALIDATED")
        self.assertEqual((notification.lab_id, notification.target_type, notification.target_id, notification.event_key),
                         (self.lab.pk, "EQUIPMENT_POLICY_REQUEST", req.pk,
                          f"equipment_policy_request:{req.pk}:2:invalidated"))

    def _leave_and_rejoin_as_leader(self):
        now = timezone.now()
        old_joined_at = now - timedelta(days=3)
        legacy_created_at = now - timedelta(days=2)
        ended_at = now - timedelta(days=1)
        rejoined_at = now - timedelta(minutes=30)
        LabMembership.objects.filter(pk=self.member.pk).update(
            joined_at=old_joined_at,
            ended_at=ended_at,
            status=LabMembership.Status.ENDED,
            active_marker=None,
            end_reason="LEFT",
        )
        self.member.refresh_from_db()
        membership = LabMembership.objects.create(
            user=self.actor,
            lab=self.lab,
            role=LabMembership.Role.LEADER,
            joined_at=rejoined_at,
        )
        return legacy_created_at, ended_at, membership

    @staticmethod
    def _backdate_request(request, created_at):
        EquipmentPolicyRequest.objects.filter(pk=request.pk).update(created_at=created_at)
        request.refresh_from_db()

    def test_legacy_membership_requests_are_invalidated_by_approve_and_reject(self):
        reviewer = self.second()
        legacy_created_at, _, membership = self._leave_and_rejoin_as_leader()

        approve_request = self.create(name="legacy-approve")
        reject_context = replace(self.ctx, request_id=uuid4().hex)
        reject_request = self.create(request_ctx=reject_context, name="legacy-reject")
        self._backdate_request(approve_request, legacy_created_at)
        self._backdate_request(reject_request, legacy_created_at)

        approve_context = replace(reviewer, request_id=uuid4().hex)
        approved_result = workflow.approve_creation_request(
            request_ctx=approve_context, lab_id=self.lab.pk, request_id=approve_request.pk,
        )
        self.assertEqual(approved_result.status, "INVALIDATED")
        approve_request.refresh_from_db()
        self.assertEqual(approve_request.status, "INVALIDATED")
        self.assertIsNone(approve_request.target_id)
        self.assertEqual(self.log(approve_context).action, "EQUIPMENT_POLICY_INVALIDATED")

        reject_review_context = replace(reviewer, request_id=uuid4().hex)
        rejected_result = workflow.reject_creation_request(
            request_ctx=reject_review_context, lab_id=self.lab.pk,
            request_id=reject_request.pk, reason="must not become a new rejection",
        )
        self.assertEqual(rejected_result.status, "INVALIDATED")
        reject_request.refresh_from_db()
        self.assertEqual(reject_request.status, "INVALIDATED")
        self.assertEqual(reject_request.review_reason, "")
        self.assertIsNone(reject_request.reviewed_by_id)
        self.assertIsNone(reject_request.reviewed_at)
        self.assertEqual(self.log(reject_review_context).action, "EQUIPMENT_POLICY_INVALIDATED")

        self.assertFalse(EquipmentCategory.objects.exists())
        self.assertFalse(Equipment.objects.exists())
        self.assertEqual(
            Notification.objects.filter(
                event_type="EQUIPMENT_POLICY_INVALIDATED",
                recipient_id=self.actor.pk,
                target_id__in=[approve_request.pk, reject_request.pk],
            ).count(),
            2,
        )

        current_context = replace(self.ctx, request_id=uuid4().hex)
        current_request = self.create(request_ctx=current_context, name="current-membership")
        current_review_context = replace(reviewer, request_id=uuid4().hex)
        current_result = workflow.approve_creation_request(
            request_ctx=current_review_context, lab_id=self.lab.pk, request_id=current_request.pk,
        )
        self.assertEqual(current_result.status, "APPROVED")
        self.assertTrue(EquipmentCategory.objects.filter(pk=current_result.target_id).exists())
        self.assertGreaterEqual(current_request.created_at, membership.joined_at)

    def test_terminal_request_from_previous_membership_is_not_modified(self):
        reviewer = self.second()
        request = self.create()
        legacy_created_at, ended_at, _ = self._leave_and_rejoin_as_leader()
        request.status = EquipmentPolicyRequest.Status.REJECTED
        request.review_reason = "already reviewed"
        request.reviewed_by_id = reviewer.actor_id
        request.reviewed_at = ended_at
        request.save(update_fields=["status", "review_reason", "reviewed_by", "reviewed_at"])
        self._backdate_request(request, legacy_created_at)

        review_context = replace(reviewer, request_id=uuid4().hex)
        with self.assertRaises(StateConflict):
            workflow.approve_creation_request(
                request_ctx=review_context, lab_id=self.lab.pk, request_id=request.pk,
            )
        request.refresh_from_db()
        self.assertEqual(request.status, "REJECTED")
        self.assertEqual(request.review_reason, "already reviewed")
        self.assertEqual(request.reviewed_by_id, reviewer.actor_id)
        self.assertEqual(request.reviewed_at, ended_at)
        self.assertFalse(EquipmentCategory.objects.exists())

    def test_legacy_membership_invalidation_audit_failure_rolls_back(self):
        reviewer = self.second()
        request = self.create()
        legacy_created_at, _, _ = self._leave_and_rejoin_as_leader()
        self._backdate_request(request, legacy_created_at)
        review_context = replace(reviewer, request_id=uuid4().hex)

        with patch("audit.services.record_event", side_effect=RuntimeError("injected audit failure")):
            with self.assertRaises(RuntimeError):
                workflow.approve_creation_request(
                    request_ctx=review_context, lab_id=self.lab.pk, request_id=request.pk,
                )

        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        self.assertFalse(
            AuditLog.objects.filter(
                action="EQUIPMENT_POLICY_INVALIDATED", result="SUCCESS", target_id=request.pk,
            ).exists()
        )
        self.assertFalse(EquipmentCategory.objects.exists())

    def test_legacy_membership_invalidation_notice_failure_rolls_back(self):
        reviewer = self.second()
        request = self.create()
        legacy_created_at, _, _ = self._leave_and_rejoin_as_leader()
        self._backdate_request(request, legacy_created_at)
        review_context = replace(reviewer, request_id=uuid4().hex)

        with patch(
            "notice.services.create_notifications",
            side_effect=NotificationContractError("injected notice failure"),
        ):
            with self.assertRaises(NotificationContractError):
                workflow.approve_creation_request(
                    request_ctx=review_context, lab_id=self.lab.pk, request_id=request.pk,
                )

        request.refresh_from_db()
        self.assertEqual(request.status, "PENDING")
        self.assertFalse(
            Notification.objects.filter(event_type="EQUIPMENT_POLICY_INVALIDATED", target_id=request.pk).exists()
        )
        self.assertFalse(EquipmentCategory.objects.exists())
        self.assertEqual(self.log(review_context).result, "FAILED")

    def test_notification_failure_rolls_back_approval_and_target(self):
        other = self.second()
        req = self.create()
        with patch("notice.services.create_notifications", return_value=[]), self.assertRaises(NotificationContractError):
            workflow.approve_creation_request(request_ctx=other, lab_id=self.lab.pk, request_id=req.pk)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")
        self.assertFalse(EquipmentCategory.objects.exists())
        self.assertEqual(self.log(other).result, "FAILED")

    def test_audit_failure_rolls_back_creation(self):
        with patch("audit.services.record_event", side_effect=RuntimeError()), self.assertRaises(RuntimeError):
            self.create()
        self.assertFalse(EquipmentCategory.objects.exists())
        self.assertEqual(self.log(self.ctx).result, "FAILED")

    def test_no_other_effective_leader(self):
        other = self.second()
        User.objects.filter(pk=other.actor_id).update(is_active=False)
        with self.assertRaises(StateConflict):
            self.create()
        self.assertFalse(EquipmentPolicyRequest.objects.exists())

    def test_ambiguous_commit_keeps_success_only(self):
        commit = connection.commit

        def lose_ack():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with (patch.object(connection, "commit", side_effect=lose_ack),
              self.assertLogs("common.transactions", "ERROR"), self.assertRaises(CommitOutcomeUnknown)):
            self.create()
        self.assertEqual(self.log(self.ctx).result, "SUCCESS")
        self.assertEqual(EquipmentCategory.objects.count(), 1)

    def test_nested_caller_not_independently_audited(self):
        with transaction.atomic(), self.assertRaises(transaction.TransactionManagementError):
            self.create()
        self.assertFalse(AuditLog.objects.filter(request_id=self.ctx.request_id).exists())

    def test_reject_wrong_role_type_and_unlisted_snapshot(self):
        ctx = OperationContext(self.actor.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, timezone.now(), "r", "e", None)
        event = dict(ctx=ctx, action="EQUIPMENT_POLICY_SUBMITTED", result="SUCCESS",
                     target_type="EQUIPMENT_POLICY_REQUEST", target_id=1, after_data={"status": "PENDING"})
        with business_transaction():
            for change in ({"ctx": replace(ctx, actor_role=ActorRole.MEMBER)}, {"target_id": True},
                           {"target_type": "USER"}, {"after_data": {"status": "PENDING", "text": "secret"}},
                           {"before_data": {}}, {"result": "FAILED"}):
                with self.assertRaises(ValueError):
                    audit.record_event(**(event | change))

    def test_confirmed_rollback_classifies_transaction_management_error(self):
        error = transaction.TransactionManagementError("injected")
        with (patch("audit.services.record_event", side_effect=error),
              self.assertRaises(transaction.TransactionManagementError)):
            self.create()
        self.assertEqual(self.log(self.ctx).reason_code, "TRANSACTION_MANAGEMENT_ERROR")
        self.assertFalse(EquipmentCategory.objects.exists())

    def test_post_commit_error_does_not_record_failure(self):
        from common.exceptions import PostCommitError

        write = audit.record_event

        def callback():
            raise RuntimeError("injected")

        def record(**kwargs):
            transaction.on_commit(callback)
            return write(**kwargs)

        with patch("audit.services.record_event", side_effect=record), self.assertRaises(PostCommitError):
            self.create()
        self.assertEqual(self.log(self.ctx).result, "SUCCESS")
        self.assertEqual(EquipmentCategory.objects.count(), 1)

    def test_equipment_approval_binds_real_category_and_other_leaders(self):
        other = self.second()
        third = User.objects.create_user(username="third")
        LabMembership.objects.create(user=third, lab=self.lab, role="LEADER")
        category = EquipmentCategory.objects.create(lab=self.lab, name="C", requires_qualification=False)
        req = workflow.add_equipment(request_ctx=self.ctx, lab_id=self.lab.pk, category_id=category.pk,
                                     name="test", asset_code="A", reason="New")
        self.assertEqual(set(Notification.objects.values_list("recipient_id", flat=True)),
                         {third.pk, other.actor_id})
        result = workflow.approve_creation_request(request_ctx=other, lab_id=self.lab.pk, request_id=req.pk)
        item = Equipment.objects.get()
        self.assertEqual((result.target_id, item.category_id), (item.pk, category.pk))
        self.assertEqual(self.log(other).after_data, {"status": "APPROVED", "target_id": item.pk})

    def test_wrong_object_returned_by_creation_service_rolls_back(self):
        existing = EquipmentCategory.objects.create(lab=self.lab, name="unrelated")
        with patch("equipment.services.create_category", return_value=existing), self.assertRaises(StateConflict):
            self.create()
        self.assertEqual(self.log(self.ctx).result, "DENIED")

    def test_notification_failure_after_insert_rolls_back_all_rows(self):
        from notice.services import create_notifications

        self.second()

        def fail_after_write(**kwargs):
            create_notifications(**kwargs)
            raise NotificationContractError("injected")

        with (patch("notice.services.create_notifications", side_effect=fail_after_write),
              self.assertRaises(NotificationContractError)):
            self.create()
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(EquipmentPolicyRequest.objects.exists())
        self.assertEqual(self.log(self.ctx).result, "FAILED")
