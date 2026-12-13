from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, StateConflict
from common.models import SystemWriteLock
from common.transactions import TransactionOutcome, business_transaction, lock_users
from notice.models import Notification
from notice.services import NotificationContractError, create_notification, create_notifications
from org.models import Lab, LabCreationRequest, LabMembership
from org.services import (
    approve_lab_creation_request,
    reject_lab_creation_request,
    submit_lab_creation_request,
)
from tests.mysql import BusinessMySQLTestCase


class LabCreationServiceMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, LabCreationRequest, Lab, LabMembership, Notification)
        self.applicant = User.objects.create_user(username="creation-applicant")
        self.admin = User.objects.create_user(username="creation-admin", account_type=User.AccountType.ADMIN)
        self.other_admin = User.objects.create_user(username="creation-other-admin", account_type=User.AccountType.ADMIN)
        self.disabled_admin = User.objects.create_user(
            username="creation-disabled-admin", account_type=User.AccountType.ADMIN, is_active=False
        )

    def context(self, actor, role):
        # Controlled test context. AUTH and Session revalidation are exercised by the future workflow.
        return OperationContext(
            actor_id=actor.pk, actor_role=role, scope=Scope.PLATFORM, lab_id=None,
            now=timezone.now(), request_id="org-creation-mysql", event_key="org-creation-test",
            source_ip=None,
        )

    @contextmanager
    def locked(self, actor, role=ActorRole.PLATFORM_ADMIN, *, creation_id=None, recipient_ids=()):
        with business_transaction() as receipt:
            user_ids = [actor.pk, *recipient_ids]
            if creation_id is not None:
                applicant_id = LabCreationRequest.objects.values_list("applicant_id", flat=True).get(pk=creation_id)
                user_ids.append(applicant_id)
            lock_users(user_ids=user_ids)
            if creation_id is not None:
                LabCreationRequest.objects.select_for_update().get(pk=creation_id)
            yield self.context(actor, role), receipt

    def submit(self):
        with self.locked(self.applicant, ActorRole.BUSINESS_USER) as (ctx, _):
            return submit_lab_creation_request(ctx=ctx, proposed_name="Materials", proposed_description="Safety lab")

    def assert_no_lab(self):
        self.assertFalse(Lab.objects.exists())
        self.assertFalse(LabMembership.objects.exists())

    def notice_fields(self, request, ctx, *, event_type, occurrence, purpose):
        event_key = f"lab_creation_request:{request.pk}:{occurrence}:{purpose}"
        return {
            "event_type": event_type,
            "event_key": event_key,
            "data": {},
            "ctx": replace(ctx, event_key=event_key),
            "target_type": "LAB_CREATION_REQUEST",
            "target_id": request.pk,
        }

    def test_submit_creates_pending_requests_with_no_lab_or_same_name_restriction(self):
        with self.locked(self.applicant, ActorRole.BUSINESS_USER) as (ctx, receipt):
            request = submit_lab_creation_request(ctx=ctx, proposed_name="  材料实验室  ", proposed_description=" 原文 ")
            duplicate = submit_lab_creation_request(ctx=ctx, proposed_name="材料实验室")
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        request.refresh_from_db()
        self.assertEqual(request.applicant_id, self.applicant.pk)
        self.assertEqual(request.status, LabCreationRequest.Status.PENDING)
        self.assertEqual(request.proposed_name, "材料实验室")
        self.assertEqual(request.proposed_description, " 原文 ")
        self.assertEqual(request.created_at, ctx.now)
        self.assertIsNone(request.reviewed_by_id)
        self.assertIsNone(request.created_lab_id)
        self.assertEqual(duplicate.proposed_description, "")
        self.assertEqual(LabCreationRequest.objects.filter(proposed_name="材料实验室").count(), 2)
        self.assert_no_lab()

    def test_local_member_with_django_admin_flags_has_no_platform_review_authority(self):
        request = self.submit()
        lab = Lab.objects.create(name="Existing lab", created_by=self.applicant)
        LabMembership.objects.create(lab=lab, user=self.applicant)
        User.objects.filter(pk=self.applicant.pk).update(is_staff=True, is_superuser=True)
        with self.locked(self.applicant, creation_id=request.pk) as (ctx, _):
            with self.assertRaises(AccessDenied):
                approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            with self.assertRaises(AccessDenied):
                reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="Reason")
        request.refresh_from_db()
        self.assertEqual(request.status, LabCreationRequest.Status.PENDING)
        self.assertEqual(Lab.objects.count(), 1)

    def test_disabled_admin_cannot_review(self):
        request = self.submit()
        with self.locked(self.disabled_admin, creation_id=request.pk) as (ctx, _):
            with self.assertRaises(AccessDenied):
                approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            with self.assertRaises(AccessDenied):
                reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="Reason")
        request.refresh_from_db()
        self.assertEqual(request.status, LabCreationRequest.Status.PENDING)
        self.assert_no_lab()

    def test_admin_and_disabled_business_cannot_submit(self):
        disabled_business = User.objects.create_user(username="creation-disabled-user", is_active=False)
        for actor in (self.admin, disabled_business):
            with (
                self.subTest(actor=actor.username),
                self.locked(actor, ActorRole.BUSINESS_USER) as (ctx, _),
                self.assertRaises(AccessDenied),
            ):
                submit_lab_creation_request(ctx=ctx, proposed_name="Materials")
        self.assertFalse(LabCreationRequest.objects.exists())

    def test_disabled_applicant_cannot_be_approved_but_can_receive_a_formal_rejection(self):
        request = self.submit()
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        with self.locked(self.admin, creation_id=request.pk) as (ctx, _):
            with self.assertRaises(StateConflict):
                approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            request.refresh_from_db()
            self.assertEqual(request.status, LabCreationRequest.Status.PENDING)
            result = reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="Account disabled")
        self.assertEqual(result.status, LabCreationRequest.Status.REJECTED)
        self.assert_no_lab()

    def test_admin_account_as_applicant_cannot_gain_membership(self):
        request = LabCreationRequest.objects.create(applicant=self.admin, proposed_name="Invalid applicant")
        with self.locked(self.other_admin, creation_id=request.pk) as (ctx, _), self.assertRaises(StateConflict):
            approve_lab_creation_request(ctx=ctx, request_id=request.pk)
        self.assert_no_lab()

    def test_approve_creates_lab_and_first_leader_for_persisted_applicant(self):
        request = self.submit()
        with self.locked(self.admin, creation_id=request.pk) as (ctx, receipt):
            with self.assertRaises(TypeError):
                approve_lab_creation_request(ctx=ctx, request_id=request.pk, applicant_id=self.admin.pk)
            result = approve_lab_creation_request(ctx=ctx, request_id=request.pk)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        request.refresh_from_db()
        self.assertEqual(result.pk, request.pk)
        self.assertEqual(request.status, LabCreationRequest.Status.APPROVED)
        self.assertEqual(request.reviewed_by_id, self.admin.pk)
        self.assertEqual(request.reviewed_at, ctx.now)
        self.assertEqual(request.review_reason, "")
        lab = Lab.objects.get()
        self.assertEqual(request.created_lab_id, lab.pk)
        self.assertEqual(lab.created_by_id, self.applicant.pk)
        self.assertEqual(lab.name, request.proposed_name)
        self.assertEqual(lab.description, request.proposed_description)
        self.assertEqual(lab.status, Lab.Status.ACTIVE)
        self.assertEqual(lab.created_at, ctx.now)
        membership = LabMembership.objects.get()
        self.assertEqual(membership.user_id, self.applicant.pk)
        self.assertEqual(membership.lab_id, lab.pk)
        self.assertEqual(membership.role, LabMembership.Role.LEADER)
        self.assertEqual(membership.status, LabMembership.Status.ACTIVE)
        self.assertEqual(membership.active_marker, 1)
        self.assertEqual(membership.joined_at, ctx.now)

    def test_approve_rejects_invalid_persisted_text_without_changing_any_rows(self):
        cases = (
            ("blank name", {"proposed_name": " \t\n"}),
            ("description too long", {"proposed_description": "文" * 2001}),
        )
        for case, fields in cases:
            with self.subTest(case=case):
                request = LabCreationRequest.objects.create(
                    applicant=self.applicant, **({"proposed_name": "Materials"} | fields)
                )
                before = LabCreationRequest.objects.values().get(pk=request.pk)
                with self.locked(self.admin, creation_id=request.pk) as (ctx, _):
                    with self.assertRaises(StateConflict):
                        approve_lab_creation_request(ctx=ctx, request_id=request.pk)
                self.assertEqual(LabCreationRequest.objects.values().get(pk=request.pk), before)
                self.assert_no_lab()

    def test_approve_preserves_valid_persisted_text_at_model_limits(self):
        name, description = " " + "科" * 98 + "\t", " " + "文" * 1998 + "\n"
        request = LabCreationRequest.objects.create(
            applicant=self.applicant, proposed_name=name, proposed_description=description
        )
        with self.locked(self.admin, creation_id=request.pk) as (ctx, receipt):
            approve_lab_creation_request(ctx=ctx, request_id=request.pk)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        request.refresh_from_db()
        self.assertEqual(request.status, LabCreationRequest.Status.APPROVED)
        self.assertEqual((request.proposed_name, request.proposed_description), (name, description))
        lab = Lab.objects.get(pk=request.created_lab_id)
        self.assertEqual((lab.name, lab.description), (name, description))
        self.assertEqual(LabMembership.objects.get(lab=lab).user_id, self.applicant.pk)

    def test_either_review_preserves_pending_request_with_partial_review_history(self):
        for reviewed in ({"reviewed_at": timezone.now()}, {"review_reason": "Existing reason"}):
            with self.subTest(fields=reviewed):
                request = LabCreationRequest.objects.create(
                    applicant=self.applicant, proposed_name="Materials", **reviewed
                )
                before = LabCreationRequest.objects.values().get(pk=request.pk)
                with self.locked(self.admin, creation_id=request.pk) as (ctx, _):
                    with self.assertRaises(StateConflict):
                        approve_lab_creation_request(ctx=ctx, request_id=request.pk)
                    self.assertEqual(LabCreationRequest.objects.values().get(pk=request.pk), before)
                    with self.assertRaises(StateConflict):
                        reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="New reason")
                    self.assertEqual(LabCreationRequest.objects.values().get(pk=request.pk), before)
                self.assert_no_lab()

    def test_reject_records_reason_reviewer_and_time_without_lab(self):
        request = self.submit()
        with self.locked(self.admin, creation_id=request.pk) as (ctx, receipt):
            result = reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="  Need details  ")
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        request.refresh_from_db()
        self.assertEqual(result.pk, request.pk)
        self.assertEqual(request.status, LabCreationRequest.Status.REJECTED)
        self.assertEqual(request.reviewed_by_id, self.admin.pk)
        self.assertEqual(request.reviewed_at, ctx.now)
        self.assertEqual(request.review_reason, "Need details")
        self.assertIsNone(request.created_lab_id)
        self.assert_no_lab()

    def test_terminal_requests_disallow_either_review_and_preserve_history(self):
        approved, rejected, invalidated = [self.submit() for _ in range(3)]
        with self.locked(self.admin, creation_id=approved.pk) as (ctx, _):
            approve_lab_creation_request(ctx=ctx, request_id=approved.pk)
        with self.locked(self.admin, creation_id=rejected.pk) as (ctx, _):
            reject_lab_creation_request(ctx=ctx, request_id=rejected.pk, review_reason="Original reason")
        LabCreationRequest.objects.filter(pk=invalidated.pk).update(status=LabCreationRequest.Status.INVALIDATED)
        for request in (approved, rejected, invalidated):
            before = LabCreationRequest.objects.values().get(pk=request.pk)
            with self.subTest(status=before["status"]), self.locked(self.other_admin, creation_id=request.pk) as (ctx, _):
                with self.assertRaises(StateConflict):
                    approve_lab_creation_request(ctx=ctx, request_id=request.pk)
                with self.assertRaises(StateConflict):
                    reject_lab_creation_request(ctx=ctx, request_id=request.pk, review_reason="Change history")
                self.assertEqual(LabCreationRequest.objects.values().get(pk=request.pk), before)
        self.assertEqual(Lab.objects.count(), 1)
        self.assertEqual(LabMembership.objects.count(), 1)

    def test_all_writes_require_public_transaction(self):
        request = self.submit()
        business = self.context(self.applicant, ActorRole.BUSINESS_USER)
        admin = self.context(self.admin, ActorRole.PLATFORM_ADMIN)
        for service, fields in (
            (submit_lab_creation_request, {"ctx": business, "proposed_name": "Materials"}),
            (approve_lab_creation_request, {"ctx": admin, "request_id": request.pk}),
            (reject_lab_creation_request, {"ctx": admin, "request_id": request.pk, "review_reason": "Reason"}),
        ):
            with self.subTest(service=service.__name__):
                with self.assertRaises(TransactionManagementError):
                    service(**fields)
                with transaction.atomic(), self.assertRaises(TransactionManagementError):
                    service(**fields)
        self.assertEqual(LabCreationRequest.objects.get().status, LabCreationRequest.Status.PENDING)
        self.assert_no_lab()

    def test_caller_rollback_reverts_entire_approval(self):
        request = self.submit()
        with (
            self.assertRaisesMessage(RuntimeError, "caller abort"),
            self.locked(self.admin, creation_id=request.pk) as (ctx, receipt),
        ):
            approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            raise RuntimeError("caller abort")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        request.refresh_from_db()
        self.assertEqual(request.status, LabCreationRequest.Status.PENDING)
        self.assertIsNone(request.reviewed_by_id)
        self.assertIsNone(request.created_lab_id)
        self.assert_no_lab()

    def test_membership_constraint_failure_rolls_back_lab_and_propagates(self):
        request = self.submit()
        create = LabMembership.objects.create

        def violate_active_marker(**fields):
            return create(**(fields | {"active_marker": None}))

        with self.locked(self.admin, creation_id=request.pk) as (ctx, _):
            with (
                patch.object(LabMembership.objects, "create", side_effect=violate_active_marker),
                self.assertRaises(IntegrityError),
            ):
                approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            # Inspect within the outer transaction to verify the service savepoint was rolled back.
            self.assert_no_lab()
            request.refresh_from_db()
            self.assertEqual(request.status, LabCreationRequest.Status.PENDING)

    def test_two_mysql_connections_can_only_approve_once(self):
        request = self.submit()
        lock_attempted = Event()
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            primary_id = cursor.fetchone()[0]

        def observe_global_lock(execute, sql, params, many, context):
            if SystemWriteLock._meta.db_table in sql and "FOR UPDATE" in sql:
                lock_attempted.set()
            return execute(sql, params, many, context)

        def compete():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [5])
                    cursor.execute("SELECT CONNECTION_ID()")
                    self.assertNotEqual(cursor.fetchone()[0], primary_id)
                with (
                    connection.execute_wrapper(observe_global_lock),
                    self.locked(self.other_admin, creation_id=request.pk) as (ctx, _),
                ):
                    approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.locked(self.admin, creation_id=request.pk) as (ctx, receipt):
                competitor = executor.submit(compete)
                if not lock_attempted.wait(timeout=4):
                    if competitor.done():
                        competitor.result()
                    self.fail("Competing connection did not attempt the public write lock.")
                with self.assertRaises(TimeoutError):
                    competitor.result(timeout=0.2)
                approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
            with self.assertRaises(StateConflict):
                competitor.result(timeout=10)
        request.refresh_from_db()
        self.assertEqual(request.reviewed_by_id, self.admin.pk)
        self.assertEqual(Lab.objects.count(), 1)
        self.assertEqual(LabMembership.objects.count(), 1)

    def test_real_notices_use_actual_recipients_target_and_scope(self):
        with self.locked(
            self.applicant, ActorRole.BUSINESS_USER, recipient_ids=(self.admin.pk, self.other_admin.pk)
        ) as (ctx, _):
            pending = submit_lab_creation_request(ctx=ctx, proposed_name="Materials")
            fields = self.notice_fields(pending, ctx, event_type="LAB_CREATION_SUBMITTED", occurrence=1, purpose="submitted")
            recipients = [self.admin.pk, self.other_admin.pk]
            notices = create_notifications(recipient_ids=recipients, **fields)
            replay = create_notifications(recipient_ids=recipients, **fields)
            self.assertEqual([notice.pk for notice in notices], [notice.pk for notice in replay])
        with self.locked(self.admin, creation_id=pending.pk) as (ctx, _):
            approved = approve_lab_creation_request(ctx=ctx, request_id=pending.pk)
            approval_ctx = replace(ctx, scope=Scope.LAB, lab_id=approved.created_lab_id)
            create_notification(
                recipient_id=approved.applicant_id,
                **self.notice_fields(approved, approval_ctx, event_type="LAB_CREATION_APPROVED", occurrence=2, purpose="approved"),
            )
        pending_rejection = self.submit()
        with self.locked(self.admin, creation_id=pending_rejection.pk) as (ctx, _):
            rejected = reject_lab_creation_request(ctx=ctx, request_id=pending_rejection.pk, review_reason="Reason")
            create_notification(
                recipient_id=rejected.applicant_id,
                **self.notice_fields(rejected, ctx, event_type="LAB_CREATION_REJECTED", occurrence=2, purpose="rejected"),
            )
        self.assertCountEqual(
            Notification.objects.values_list("event_type", "recipient_id", "lab_id", "target_type", "target_id"),
            [
                ("LAB_CREATION_SUBMITTED", self.admin.pk, None, "LAB_CREATION_REQUEST", approved.pk),
                ("LAB_CREATION_SUBMITTED", self.other_admin.pk, None, "LAB_CREATION_REQUEST", approved.pk),
                ("LAB_CREATION_APPROVED", self.applicant.pk, approved.created_lab_id, "LAB_CREATION_REQUEST", approved.pk),
                ("LAB_CREATION_REJECTED", self.applicant.pk, None, "LAB_CREATION_REQUEST", rejected.pk),
            ],
        )

    def test_rollback_removes_successful_notice_and_submission(self):
        with (
            self.assertRaisesMessage(RuntimeError, "caller abort"),
            self.locked(self.applicant, ActorRole.BUSINESS_USER, recipient_ids=(self.admin.pk,)) as (ctx, receipt),
        ):
            request = submit_lab_creation_request(ctx=ctx, proposed_name="Materials")
            create_notification(
                recipient_id=self.admin.pk,
                **self.notice_fields(request, ctx, event_type="LAB_CREATION_SUBMITTED", occurrence=1, purpose="submitted"),
            )
            self.assertTrue(Notification.objects.exists())
            raise RuntimeError("caller abort")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertFalse(LabCreationRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_required_notice_contract_failure_rolls_back_approval(self):
        request = self.submit()
        with self.assertRaises(NotificationContractError), self.locked(self.admin, creation_id=request.pk) as (ctx, receipt):
            approved = approve_lab_creation_request(ctx=ctx, request_id=request.pk)
            create_notification(
                recipient_id=approved.applicant_id,
                **self.notice_fields(approved, ctx, event_type="LAB_CREATION_APPROVED", occurrence=2, purpose="approved"),
            )
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertEqual(LabCreationRequest.objects.get(pk=request.pk).status, LabCreationRequest.Status.PENDING)
        self.assertFalse(Notification.objects.exists())
        self.assert_no_lab()
