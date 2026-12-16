from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DEFAULT_DB_ALIAS, OperationalError, connection, connections, transaction
from django.db.transaction import TransactionManagementError
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import DeniedAuditContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import CommitOutcomeUnknown, PostCommitError, ResourceConflict, StateConflict
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from workflows import reservation as workflow


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CIndependentAuditTests(BusinessMySQLTestCase):
    """Check the C caller's contract while B's independent RES audit provider is pending."""

    def setUp(self):
        super().setUp()
        self.owner, self.owner_ctx = self.login("c-audit-owner")
        self.leader, self.leader_ctx = self.login("c-audit-leader")
        self.lab = Lab.objects.create(name="C audit", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        category = EquipmentCategory.objects.create(lab=self.lab, name="C audit", requires_qualification=False)
        self.equipment = Equipment.objects.create(lab=self.lab, category=category, name="Kit", asset_code="C-AUDIT")
        self.start_at = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)

    def login(self, username):
        password = uuid4().hex
        user = User.objects.create_user(username=username, password=password)
        login = authenticate_login(
            username=username, password=password, expected_type=User.AccountType.BUSINESS,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return user, RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def submit(self):
        return workflow.submit_reservation(
            request_ctx=self.owner_ctx, lab_id=self.lab.pk, equipment_id=self.equipment.pk,
            start_at=self.start_at, end_at=self.start_at + timedelta(hours=1),
        )

    def assert_unscoped(self, kwargs, *, request_ctx, action, result, reason, target=None):
        expected = {"ctx", "action", "result", "reason_code"}
        if target is not None:
            expected.update({"target_type", "target_id"})
            self.assertEqual((kwargs["target_type"], kwargs["target_id"]), target)
        self.assertEqual(set(kwargs), expected)
        self.assertEqual((kwargs["action"], kwargs["result"], kwargs["reason_code"]), (action, result, reason))
        ctx = kwargs["ctx"]
        self.assertIsInstance(ctx, DeniedAuditContext)
        self.assertEqual((ctx.actor_id, ctx.actor_role), (request_ctx.actor_id, ActorRole.BUSINESS_USER))
        self.assertEqual((ctx.scope, ctx.lab_id, ctx.request_id), (Scope.PLATFORM, None, request_ctx.request_id))

    def test_rejected_approval_reports_denial_after_committed_system_expiry(self):
        past = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        reservation = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=past, end_at=past + timedelta(hours=1),
            effective_end_at=past + timedelta(hours=1), status=Reservation.Status.PENDING,
            approval_method=Reservation.ApprovalMethod.MANUAL, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )

        def observe(**kwargs):
            self.assertFalse(connection.in_atomic_block)
            reservation.refresh_from_db()
            self.assertEqual(reservation.status, Reservation.Status.EXPIRED)
            self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=reservation.pk).exists())
            self.assertTrue(Notification.objects.filter(
                event_type="RESERVATION_EXPIRED", target_id=reservation.pk,
            ).exists())

        with patch("workflows.c_context.record_denial", side_effect=observe) as outcome:
            with self.assertRaises(StateConflict):
                workflow.approve_reservation(
                    request_ctx=self.leader_ctx, lab_id=self.lab.pk, reservation_id=reservation.pk,
                )
        outcome.assert_called_once()
        self.assert_unscoped(
            outcome.call_args.kwargs, request_ctx=self.leader_ctx,
            action=Action.RESERVATION_APPROVED, result=Result.DENIED, reason="STATE_CONFLICT",
            target=("RESERVATION", reservation.pk),
        )

    def test_audit_write_failure_reports_failure_only_after_outer_rollback(self):
        failure = OperationalError("injected required audit write failure")

        def observe_failed(**kwargs):
            self.assertFalse(connection.in_atomic_block)
            self.assertFalse(Reservation.objects.filter(equipment=self.equipment).exists())
            self.assertFalse(ReservationSlot.objects.filter(equipment=self.equipment).exists())
            self.assertFalse(AuditLog.objects.filter(action="RESERVATION_SUBMITTED").exists())

        with (
            patch("workflows.reservation.audit.record_event", side_effect=failure),
            patch("workflows.c_context.record_denial", side_effect=observe_failed) as outcome,
            self.assertRaises(OperationalError) as raised,
        ):
            self.submit()
        self.assertIs(raised.exception, failure)
        outcome.assert_called_once()
        self.assert_unscoped(
            outcome.call_args.kwargs, request_ctx=self.owner_ctx,
            action=Action.RESERVATION_SUBMITTED, result=Result.FAILED, reason="SERVICE_UNAVAILABLE",
        )

    def test_independent_audit_failure_preserves_the_original_business_refusal(self):
        self.submit()
        with (
            patch("workflows.c_context.record_denial", side_effect=ValueError("unregistered action")) as outcome,
            self.assertLogs("workflows.c_context", "WARNING"),
            self.assertRaises(ResourceConflict),
        ):
            self.submit()
        self.assertEqual(Reservation.objects.filter(equipment=self.equipment).count(), 1)
        outcome.assert_called_once()
        self.assert_unscoped(
            outcome.call_args.kwargs, request_ctx=self.owner_ctx,
            action=Action.RESERVATION_SUBMITTED, result=Result.DENIED, reason="RESERVATION_CONFLICT",
        )

    def test_unknown_commit_keeps_the_real_success_audit_without_replay_or_failed_audit(self):
        db = connections[DEFAULT_DB_ALIAS]
        commit = db.commit

        def lose_receipt():
            commit()
            raise OperationalError("injected commit acknowledgement loss")

        with (
            patch.object(db, "commit", side_effect=lose_receipt) as commits,
            patch("workflows.c_context.record_denial") as outcome,
            self.assertLogs("common.transactions", "ERROR"),
            self.assertRaises(CommitOutcomeUnknown),
        ):
            self.submit()
        commits.assert_called_once()
        outcome.assert_not_called()
        booking = Reservation.objects.get(equipment=self.equipment)
        self.assertEqual(booking.slots.count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="RESERVATION_SUBMITTED", target_id=booking.pk).count(), 1)

    def test_post_commit_exception_is_not_a_failed_business_operation(self):
        real_submit = workflow.services.submit_reservation

        def fail_after_commit():
            raise RuntimeError("injected callback failure")

        def register_callback(**kwargs):
            result = real_submit(**kwargs)
            transaction.on_commit(fail_after_commit)
            return result

        with (
            patch("workflows.reservation.services.submit_reservation", side_effect=register_callback) as write,
            patch("workflows.c_context.record_denial") as outcome,
            self.assertRaises(PostCommitError),
        ):
            self.submit()
        write.assert_called_once()
        outcome.assert_not_called()
        booking = Reservation.objects.get(equipment=self.equipment)
        self.assertEqual(AuditLog.objects.filter(action="RESERVATION_SUBMITTED", target_id=booking.pk).count(), 1)

    def test_nested_no_receipt_and_unclassified_exception_emit_no_outcome(self):
        with patch("workflows.c_context.record_denial") as outcome:
            with transaction.atomic(), self.assertRaises(TransactionManagementError):
                self.submit()
            with (
                patch("workflows.reservation.services.submit_reservation", side_effect=ValueError("program error")),
                self.assertRaises(ValueError),
            ):
                self.submit()
        outcome.assert_not_called()
        self.assertFalse(Reservation.objects.exists())
