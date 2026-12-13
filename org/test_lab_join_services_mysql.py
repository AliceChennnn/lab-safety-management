from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from threading import Event
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.models import SystemWriteLock
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from notice.models import Notification
from notice.services import NotificationContractError, create_notification, create_notifications
from org.models import Lab, LabJoinRequest, LabMembership
from org.permissions import require_lab_member
from org.services import (
    approve_lab_join_request,
    reject_lab_join_request,
    submit_lab_join_request,
)
from tests.mysql import BusinessMySQLTestCase


class LabJoinServiceMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Lab, LabMembership, LabJoinRequest, Notification)
        self.applicant = User.objects.create_user(username="join-applicant")
        self.leader = User.objects.create_user(username="join-local-leader")
        self.other_leader = User.objects.create_user(username="join-other-leader")
        self.lab = Lab.objects.create(name="Materials", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Optics", created_by=self.other_leader)
        self.leader_membership = LabMembership.objects.create(
            lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER
        )
        LabMembership.objects.create(
            lab=self.other_lab, user=self.other_leader, role=LabMembership.Role.LEADER
        )

    def context(self, actor, role, lab_id):
        # Controlled metadata for ORG tests. Real Session revalidation belongs to A7.2.
        scope = Scope.LAB if role in (ActorRole.LEADER, ActorRole.MEMBER) else Scope.PLATFORM
        return OperationContext(
            actor_id=actor.pk, actor_role=role, scope=scope,
            lab_id=lab_id if scope is Scope.LAB else None,
            now=timezone.now(), request_id="org-join-mysql", event_key="org-join-test",
            source_ip=None,
        )

    @contextmanager
    def locked(self, actor, *, role=ActorRole.LEADER, lab_id=None, join_id=None, recipient_ids=()):
        if lab_id is None:
            lab_id = self.lab.pk
        with business_transaction() as receipt:
            user_ids = [actor.pk, *recipient_ids]
            applicant_id = None
            if join_id is not None:
                target = LabJoinRequest.objects.filter(pk=join_id, lab_id=lab_id)
                applicant_id = target.values_list("applicant_id", flat=True).first()
                if applicant_id is not None:
                    user_ids.append(applicant_id)
            lock_users(user_ids=user_ids)
            Lab.objects.select_for_update().filter(pk=lab_id).first()
            if join_id is not None:
                locked_applicant_id = target.select_for_update().values_list("applicant_id", flat=True).first()
                self.assertEqual(locked_applicant_id, applicant_id)
            list(LabMembership.objects.select_for_update().filter(lab_id=lab_id, user_id__in=user_ids))
            yield self.context(actor, role, lab_id), receipt

    def submit(self, *, lab=None):
        lab = self.lab if lab is None else lab
        with self.locked(self.applicant, role=ActorRole.BUSINESS_USER, lab_id=lab.pk) as (ctx, _):
            return submit_lab_join_request(ctx=ctx, lab_id=lab.pk)

    def assert_pending(self, request):
        request.refresh_from_db()
        self.assertEqual(request.status, LabJoinRequest.Status.PENDING)
        self.assertIsNone(request.reviewed_by_id)
        self.assertIsNone(request.reviewed_at)
        self.assertEqual(request.review_reason, "")
        self.assertIsNone(request.created_membership_id)

    def assert_review_denied(self, ctx, request_id, error):
        with self.assertRaises(error):
            approve_lab_join_request(ctx=ctx, request_id=request_id)
        with self.assertRaises(error):
            reject_lab_join_request(ctx=ctx, request_id=request_id, review_reason="Reason")

    def notice_fields(self, request, ctx, *, event_type, occurrence, purpose):
        event_key = f"lab_join_request:{request.pk}:{occurrence}:{purpose}"
        return {
            "event_type": event_type,
            "event_key": event_key,
            "data": {},
            "ctx": replace(ctx, scope=Scope.LAB, lab_id=request.lab_id, event_key=event_key),
            "target_type": "LAB_JOIN_REQUEST",
            "target_id": request.pk,
        }

    def test_business_nonmember_submits_without_gaining_lab_access(self):
        with self.locked(self.applicant, role=ActorRole.BUSINESS_USER) as (ctx, receipt):
            request = submit_lab_join_request(ctx=ctx, lab_id=self.lab.pk)
            self.assertIsNone(receipt.outcome)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assert_pending(request)
        self.assertEqual(request.applicant_id, self.applicant.pk)
        self.assertEqual(request.lab_id, self.lab.pk)
        self.assertEqual(request.created_at, ctx.now)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        with self.assertRaises(ResourceNotFound):
            require_lab_member(self.applicant.pk, self.lab.pk)

    def test_admin_disabled_and_missing_accounts_cannot_submit(self):
        admin = User.objects.create_user(username="join-admin", account_type=User.AccountType.ADMIN)
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        for actor in (admin, self.applicant):
            with self.subTest(actor=actor.pk), self.locked(actor, role=ActorRole.BUSINESS_USER) as (ctx, _):
                with self.assertRaises(AccessDenied):
                    submit_lab_join_request(ctx=ctx, lab_id=self.lab.pk)
                if actor == admin:
                    with self.assertRaises(AccessDenied):
                        submit_lab_join_request(
                            ctx=replace(ctx, actor_role=ActorRole.PLATFORM_ADMIN), lab_id=self.lab.pk
                        )
        with self.locked(self.applicant, role=ActorRole.BUSINESS_USER) as (ctx, _):
            with self.assertRaises(AccessDenied):
                submit_lab_join_request(ctx=replace(ctx, actor_id=2**63 - 1), lab_id=self.lab.pk)
        self.assertFalse(LabJoinRequest.objects.exists())

    def test_archived_and_missing_labs_cannot_receive_submissions(self):
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        for lab_id in (self.lab.pk, 2**63 - 1):
            with self.subTest(lab_id=lab_id), self.locked(
                self.applicant, role=ActorRole.BUSINESS_USER, lab_id=lab_id
            ) as (ctx, _):
                with self.assertRaises(ResourceNotFound):
                    submit_lab_join_request(ctx=ctx, lab_id=lab_id)
        self.assertFalse(LabJoinRequest.objects.exists())

    def test_current_local_member_cannot_submit(self):
        LabMembership.objects.create(user=self.applicant, lab=self.lab)
        with self.assertRaises(StateConflict):
            self.submit()
        self.assertFalse(LabJoinRequest.objects.exists())

    def test_same_lab_pending_request_cannot_be_duplicated(self):
        existing = self.submit()
        with self.assertRaises(StateConflict):
            self.submit()
        self.assertEqual(list(LabJoinRequest.objects.values_list("pk", flat=True)), [existing.pk])
        self.assert_pending(existing)

    def test_other_lab_membership_and_pending_application_are_independent(self):
        elsewhere = self.submit(lab=self.other_lab)
        elsewhere_membership = LabMembership.objects.create(
            user=self.applicant, lab=self.other_lab, role=LabMembership.Role.LEADER
        )
        local = self.submit()
        with self.locked(self.leader, join_id=local.pk) as (ctx, _):
            approved = approve_lab_join_request(ctx=ctx, request_id=local.pk)
        self.assert_pending(elsewhere)
        elsewhere_membership.refresh_from_db()
        self.assertEqual(elsewhere_membership.role, LabMembership.Role.LEADER)
        self.assertEqual(elsewhere_membership.status, LabMembership.Status.ACTIVE)
        self.assertEqual(approved.created_membership.lab_id, self.lab.pk)

    def test_review_requires_current_local_leader_even_with_django_admin_flags(self):
        request = self.submit()
        member = User.objects.create_user(username="join-member", is_staff=True, is_superuser=True)
        admin = User.objects.create_user(username="join-admin", account_type=User.AccountType.ADMIN)
        disabled = User.objects.create_user(username="join-disabled-leader", is_active=False)
        LabMembership.objects.create(user=member, lab=self.lab)
        for actor in (admin, disabled):
            LabMembership.objects.create(user=actor, lab=self.lab, role=LabMembership.Role.LEADER)
        cases = (
            (member, ActorRole.MEMBER, AccessDenied),
            (member, ActorRole.LEADER, AccessDenied),
            (self.other_leader, ActorRole.LEADER, ResourceNotFound),
            (admin, ActorRole.PLATFORM_ADMIN, AccessDenied),
            (admin, ActorRole.LEADER, ResourceNotFound),
            (disabled, ActorRole.LEADER, ResourceNotFound),
        )
        for actor, role, error in cases:
            with self.subTest(actor=actor.pk, role=role), self.locked(
                actor, role=role, join_id=request.pk
            ) as (ctx, _):
                self.assert_review_denied(ctx, request.pk, error)
        self.assert_pending(request)

    def test_cross_lab_and_missing_requests_use_same_error(self):
        request = self.submit()
        for request_id in (request.pk, 2**63 - 1):
            with self.subTest(request_id=request_id), self.locked(
                self.other_leader, lab_id=self.other_lab.pk, join_id=request_id
            ) as (ctx, _):
                self.assert_review_denied(ctx, request_id, ResourceNotFound)
        self.assert_pending(request)

    def test_archived_lab_prevents_approval_and_rejection(self):
        request = self.submit()
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        with self.locked(self.leader, join_id=request.pk) as (ctx, _):
            self.assert_review_denied(ctx, request.pk, ResourceNotFound)
        self.assert_pending(request)

    def test_disabled_applicant_cannot_be_approved_but_can_be_rejected(self):
        request = self.submit()
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        with self.locked(self.leader, join_id=request.pk) as (ctx, _):
            with self.assertRaises(StateConflict):
                approve_lab_join_request(ctx=ctx, request_id=request.pk)
            self.assert_pending(request)
            reject_lab_join_request(ctx=ctx, request_id=request.pk, review_reason="Reviewed")
        request.refresh_from_db()
        self.assertEqual(request.status, LabJoinRequest.Status.REJECTED)
        self.assertEqual(request.reviewed_by_id, self.leader.pk)
        self.assertIsNone(request.created_membership_id)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())

    def test_persisted_admin_applicant_cannot_be_approved(self):
        admin = User.objects.create_user(username="join-admin-applicant", account_type=User.AccountType.ADMIN)
        request = LabJoinRequest.objects.create(applicant=admin, lab=self.lab)
        with self.locked(self.leader, join_id=request.pk) as (ctx, _):
            with self.assertRaises(StateConflict):
                approve_lab_join_request(ctx=ctx, request_id=request.pk)
        self.assert_pending(request)
        self.assertFalse(LabMembership.objects.filter(user=admin).exists())

    def test_membership_created_after_submission_prevents_approval(self):
        request = self.submit()
        existing = LabMembership.objects.create(
            user=self.applicant, lab=self.lab, role=LabMembership.Role.LEADER
        )
        with self.locked(self.leader, join_id=request.pk) as (ctx, _):
            with self.assertRaises(StateConflict):
                approve_lab_join_request(ctx=ctx, request_id=request.pk)
        self.assert_pending(request)
        self.assertEqual(
            list(LabMembership.objects.filter(user=self.applicant).values_list("pk", "role")),
            [(existing.pk, LabMembership.Role.LEADER)],
        )

    def test_rejoining_creates_new_member_and_preserves_historical_membership_and_request(self):
        ended = LabMembership.objects.create(
            lab=self.lab, user=self.applicant, role=LabMembership.Role.LEADER,
            status=LabMembership.Status.ENDED, active_marker=None,
            ended_at=timezone.now(), end_reason="LEFT",
        )
        old_request = LabJoinRequest.objects.create(
            applicant=self.applicant, lab=self.lab, status=LabJoinRequest.Status.APPROVED,
            reviewed_by=self.leader, reviewed_at=ended.joined_at, created_membership=ended,
        )
        old_values = LabJoinRequest.objects.values().get(pk=old_request.pk)
        ended_values = LabMembership.objects.values().get(pk=ended.pk)
        request = self.submit()
        with self.locked(self.leader, join_id=request.pk) as (ctx, receipt):
            approved = approve_lab_join_request(ctx=ctx, request_id=request.pk)
            self.assertIsNone(receipt.outcome)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        approved.refresh_from_db()
        member = approved.created_membership
        self.assertEqual(approved.status, LabJoinRequest.Status.APPROVED)
        self.assertEqual(approved.reviewed_by_id, self.leader.pk)
        self.assertEqual(approved.reviewed_at, ctx.now)
        self.assertEqual(approved.review_reason, "")
        self.assertEqual(member.user_id, self.applicant.pk)
        self.assertEqual(member.lab_id, self.lab.pk)
        self.assertEqual(member.role, LabMembership.Role.MEMBER)
        self.assertEqual(member.status, LabMembership.Status.ACTIVE)
        self.assertEqual(member.active_marker, 1)
        self.assertEqual(member.joined_at, ctx.now)
        self.assertNotEqual(member.pk, ended.pk)
        self.assertEqual(LabMembership.objects.values().get(pk=ended.pk), ended_values)
        self.assertEqual(LabJoinRequest.objects.values().get(pk=old_request.pk), old_values)
        self.assertEqual(require_lab_member(self.applicant.pk, self.lab.pk).pk, member.pk)

    def test_rejection_records_reason_at_limit_without_changing_memberships(self):
        request = self.submit()
        memberships = list(LabMembership.objects.order_by("pk").values())
        with self.locked(self.leader, join_id=request.pk) as (ctx, receipt):
            with self.assertRaises(InvalidInput):
                reject_lab_join_request(ctx=ctx, request_id=request.pk, review_reason=" \t")
            self.assert_pending(request)
            reject_lab_join_request(ctx=ctx, request_id=request.pk, review_reason="原" * 500)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        request.refresh_from_db()
        self.assertEqual(request.status, LabJoinRequest.Status.REJECTED)
        self.assertEqual(request.reviewed_by_id, self.leader.pk)
        self.assertEqual(request.reviewed_at, ctx.now)
        self.assertEqual(request.review_reason, "原" * 500)
        self.assertIsNone(request.created_membership_id)
        self.assertEqual(list(LabMembership.objects.order_by("pk").values()), memberships)

    def test_terminal_and_anomalous_pending_requests_are_preserved(self):
        cases = (
            {"status": LabJoinRequest.Status.APPROVED},
            {"status": LabJoinRequest.Status.REJECTED},
            {"status": LabJoinRequest.Status.INVALIDATED},
            {"created_membership": self.leader_membership},
            {"reviewed_by": self.leader},
            {"reviewed_at": timezone.now()},
            {"review_reason": "Existing private reason"},
        )
        for fields in cases:
            request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab, **fields)
            before = LabJoinRequest.objects.values().get(pk=request.pk)
            with self.subTest(fields=fields), self.locked(self.leader, join_id=request.pk) as (ctx, _):
                self.assert_review_denied(ctx, request.pk, StateConflict)
            self.assertEqual(LabJoinRequest.objects.values().get(pk=request.pk), before)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())

    def test_all_writes_require_public_transaction(self):
        submit = partial(
            submit_lab_join_request, ctx=self.context(self.applicant, ActorRole.BUSINESS_USER, self.lab.pk),
            lab_id=self.lab.pk,
        )
        review_ctx = self.context(self.leader, ActorRole.LEADER, self.lab.pk)
        approve = partial(approve_lab_join_request, ctx=review_ctx, request_id=1)
        reject = partial(reject_lab_join_request, ctx=review_ctx, request_id=1, review_reason="Reason")
        for service in (submit, approve, reject):
            with self.subTest(service=service.func.__name__):
                with self.assertRaises(TransactionManagementError):
                    service()
                with transaction.atomic(), self.assertRaises(TransactionManagementError):
                    service()
        self.assertFalse(LabJoinRequest.objects.exists())

    def test_membership_constraint_failure_preserves_pending_request(self):
        request = self.submit()
        create = LabMembership.objects.create

        def invalid_membership(**fields):
            return create(**(fields | {"active_marker": None}))

        with self.locked(self.leader, join_id=request.pk) as (ctx, receipt):
            with (
                patch.object(LabMembership.objects, "create", side_effect=invalid_membership),
                self.assertRaises(IntegrityError),
            ):
                approve_lab_join_request(ctx=ctx, request_id=request.pk)
            self.assert_pending(request)
            self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_request_update_failure_rolls_back_new_membership_at_service_savepoint(self):
        request = self.submit()
        save = LabJoinRequest.save

        def invalid_reviewer(row, **kwargs):
            self.assertTrue(LabMembership.objects.filter(pk=row.created_membership_id).exists())
            row.reviewed_by_id = 2**63 - 1
            return save(row, **kwargs)

        with self.locked(self.leader, join_id=request.pk) as (ctx, receipt):
            with patch.object(LabJoinRequest, "save", invalid_reviewer), self.assertRaises(IntegrityError):
                approve_lab_join_request(ctx=ctx, request_id=request.pk)
            self.assert_pending(request)
            self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def assert_competing_write_conflicts(self, *, operation, actor, competitor, **lock_options):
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
                with connection.execute_wrapper(observe_global_lock), self.locked(
                    competitor, **lock_options
                ) as (ctx, _):
                    operation(ctx=ctx)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.locked(actor, **lock_options) as (ctx, receipt):
                future = executor.submit(compete)
                if not lock_attempted.wait(timeout=4):
                    if future.done():
                        future.result()
                    self.fail("Competing connection did not attempt the public write lock.")
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.2)
                winner = operation(ctx=ctx)
            self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
            with self.assertRaises(StateConflict):
                future.result(timeout=10)
        return winner

    def test_two_connections_can_only_submit_once(self):
        winner = self.assert_competing_write_conflicts(
            operation=partial(submit_lab_join_request, lab_id=self.lab.pk),
            actor=self.applicant, competitor=self.applicant, role=ActorRole.BUSINESS_USER,
        )
        self.assertEqual(list(LabJoinRequest.objects.values_list("pk", flat=True)), [winner.pk])
        self.assert_pending(winner)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())

    def test_two_connections_can_only_approve_once(self):
        request = self.submit()
        LabMembership.objects.create(user=self.other_leader, lab=self.lab, role=LabMembership.Role.LEADER)
        winner = self.assert_competing_write_conflicts(
            operation=partial(approve_lab_join_request, request_id=request.pk),
            actor=self.leader, competitor=self.other_leader, join_id=request.pk,
        )
        request.refresh_from_db()
        self.assertEqual(request.status, LabJoinRequest.Status.APPROVED)
        self.assertEqual(request.reviewed_by_id, self.leader.pk)
        self.assertEqual(request.created_membership_id, winner.created_membership_id)
        self.assertEqual(
            list(LabMembership.objects.filter(user=self.applicant, lab=self.lab).values_list("pk", flat=True)),
            [request.created_membership_id],
        )

    def test_real_notices_use_actual_recipients_target_scope_and_stable_keys(self):
        LabMembership.objects.create(user=self.other_leader, lab=self.lab, role=LabMembership.Role.LEADER)
        recipients = [self.leader.pk, self.other_leader.pk]
        with self.locked(self.applicant, role=ActorRole.BUSINESS_USER, recipient_ids=recipients) as (ctx, _):
            with business_savepoint():
                pending = submit_lab_join_request(ctx=ctx, lab_id=self.lab.pk)
                fields = self.notice_fields(pending, ctx, event_type="LAB_JOIN_SUBMITTED", occurrence=1, purpose="submitted")
                notices = create_notifications(recipient_ids=recipients, **fields)
                repeated = create_notifications(recipient_ids=recipients, **fields)
                self.assertEqual([notice.pk for notice in repeated], [notice.pk for notice in notices])
        rejected = self.submit(lab=self.other_lab)
        with self.locked(self.leader, join_id=pending.pk) as (ctx, _), business_savepoint():
            approved = approve_lab_join_request(ctx=ctx, request_id=pending.pk)
            create_notification(
                recipient_id=approved.applicant_id,
                **self.notice_fields(approved, ctx, event_type="LAB_JOIN_APPROVED", occurrence=2, purpose="approved"),
            )
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        private_reason = "Private review details"
        with self.locked(
            self.other_leader, lab_id=self.other_lab.pk, join_id=rejected.pk
        ) as (ctx, _), business_savepoint():
            rejected = reject_lab_join_request(ctx=ctx, request_id=rejected.pk, review_reason=private_reason)
            create_notification(
                recipient_id=rejected.applicant_id,
                **self.notice_fields(rejected, ctx, event_type="LAB_JOIN_REJECTED", occurrence=2, purpose="rejected"),
            )
        rows = Notification.objects.order_by("pk")
        submitted_key = f"lab_join_request:{approved.pk}:1:submitted"
        approved_key = f"lab_join_request:{approved.pk}:2:approved"
        rejected_key = f"lab_join_request:{rejected.pk}:2:rejected"
        self.assertEqual(
            list(rows.values_list("event_type", "recipient_id", "lab_id", "target_type", "target_id", "event_key")),
            [
                ("LAB_JOIN_SUBMITTED", self.leader.pk, self.lab.pk, "LAB_JOIN_REQUEST", approved.pk, submitted_key),
                ("LAB_JOIN_SUBMITTED", self.other_leader.pk, self.lab.pk, "LAB_JOIN_REQUEST", approved.pk, submitted_key),
                ("LAB_JOIN_APPROVED", self.applicant.pk, self.lab.pk, "LAB_JOIN_REQUEST", approved.pk, approved_key),
                ("LAB_JOIN_REJECTED", self.applicant.pk, self.other_lab.pk, "LAB_JOIN_REQUEST", rejected.pk, rejected_key),
            ],
        )
        self.assertFalse(rows.filter(content__contains=private_reason).exists())
        self.assertFalse(rows.filter(title__contains=private_reason).exists())

    def test_aborted_bundle_rolls_back_submission_and_written_notice(self):
        with (
            self.assertRaisesMessage(RuntimeError, "caller abort"),
            self.locked(
                self.applicant, role=ActorRole.BUSINESS_USER, recipient_ids=(self.leader.pk,)
            ) as (ctx, receipt),
            business_savepoint(),
        ):
            pending = submit_lab_join_request(ctx=ctx, lab_id=self.lab.pk)
            create_notification(
                recipient_id=self.leader.pk,
                **self.notice_fields(pending, ctx, event_type="LAB_JOIN_SUBMITTED", occurrence=1, purpose="submitted"),
            )
            self.assertTrue(Notification.objects.exists())
            raise RuntimeError("caller abort")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertFalse(LabJoinRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_required_notice_failure_rolls_back_approval(self):
        request = self.submit()
        with (
            self.assertRaises(NotificationContractError),
            self.locked(self.leader, join_id=request.pk) as (ctx, receipt),
            business_savepoint(),
        ):
            approved = approve_lab_join_request(ctx=ctx, request_id=request.pk)
            create_notification(
                recipient_id=self.leader.pk,
                **self.notice_fields(approved, ctx, event_type="LAB_JOIN_APPROVED", occurrence=2, purpose="approved"),
            )
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assert_pending(request)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        self.assertFalse(Notification.objects.exists())
