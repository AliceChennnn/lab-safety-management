from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import IntegrityError, connection, connections, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import system_context
from audit.models import AuditLog, Result
from common.enums import ActorRole, Scope
from common.exceptions import ExpectedBusinessError
from common.transactions import TransactionOutcome, business_savepoint, business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase, MySQLTransactionTestCase

from .models import Notification
from .selectors import get_unread_count
from .services import (
    NotificationContractError,
    NotificationEventConflict,
    create_notification,
    create_notifications,
)


class NotificationMySQLConstraintsTests(MySQLTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.recipient = User.objects.create_user(username="recipient")
        self.fields = {
            "recipient_id": self.recipient.pk,
            "event_type": "RESERVATION_EXPIRED",
            "event_key": "reservation:1:1:expired",
            "title": "测试标题",
            "content": "测试正文",
        }

    def test_notification_table_uses_innodb(self):
        self.assert_innodb_tables(Notification)

    def test_target_pairing_is_enforced_by_mysql_including_null_and_zero(self):
        Notification.objects.create(**self.fields)
        for target_type, target_id in (("", 1), ("RESERVATION", None), ("RESERVATION", 0)):
            with self.subTest(target_type=target_type, target_id=target_id):
                fields = self.fields | {"event_key": "reservation:2:1:expired"}
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Notification.objects.create(
                        **fields, target_type=target_type, target_id=target_id
                    )
        self.assertEqual(Notification.objects.count(), 1)

    def test_unique_constraint_rejects_concurrent_insert_on_second_connection(self):
        ready = Barrier(2, timeout=10)

        def insert():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                ready.wait()
                try:
                    with transaction.atomic():
                        Notification.objects.create(**self.fields)
                except IntegrityError as error:
                    return connection_id, error.args[0]
                return connection_id, None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(insert) for _ in range(2)]
            first, second = [future.result(timeout=20) for future in futures]
        self.assertNotEqual(first[0], second[0])
        self.assertCountEqual((first[1], second[1]), (None, 1062))
        self.assertEqual(Notification.objects.count(), 1)


class NotificationWriteCase(BusinessMySQLTestCase):
    """Test NOTICE infrastructure with ORG data, before workflow integration."""

    def setUp(self):
        super().setUp()
        self.leader = User.objects.create_user(username="leader")
        self.member = User.objects.create_user(username="member")
        self.outsider = User.objects.create_user(username="outside-leader")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Materials", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Optics", created_by=self.outsider)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER)
        self.membership = LabMembership.objects.create(user=self.member, lab=self.lab)
        LabMembership.objects.create(
            user=self.outsider, lab=self.other_lab, role=LabMembership.Role.LEADER
        )
        self.ctx = system_context(
            now=timezone.now(), scope=Scope.LAB, lab_id=self.lab.pk, event_key="maintenance"
        )
        self.platform_ctx = system_context(
            now=self.ctx.now, scope=Scope.PLATFORM, event_key="platform"
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Tools")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="E1", name="Scope",
        )
        self.params = {
            "data": {}, "ctx": self.ctx, **self.expired_params(),
        }

    def reservation(self, status, **changes):
        defaults = dict(
            membership=self.membership, equipment=self.equipment, status=status,
            approval_method=Reservation.ApprovalMethod.MANUAL,
            start_at=self.ctx.now - timedelta(hours=1), end_at=self.ctx.now,
            effective_end_at=self.ctx.now, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )
        return Reservation.objects.create(**(defaults | changes))

    def expired_params(self):
        row = self.reservation(Reservation.Status.EXPIRED)
        return {
            "event_type": "RESERVATION_EXPIRED", "event_key": f"reservation:{row.pk}:1:expired",
            "target_type": "RESERVATION", "target_id": row.pk,
        }

    def fault_params(self, **changes):
        defaults = dict(
            equipment=self.equipment, reporter=self.membership, description="Test report",
            occurrence_stage=FaultReport.OccurrenceStage.OTHER,
        )
        report = FaultReport.objects.create(**(defaults | changes))
        return {
            "event_type": "FAULT_SUSPECTED", "event_key": f"fault_report:{report.pk}:1:reported",
            "target_type": "FAULT_REPORT", "target_id": report.pk,
        }

    def prepare_leader_batch(self):
        LabMembership.objects.filter(pk=self.membership.pk).update(role=LabMembership.Role.LEADER)
        self.params.update(self.fault_params())

    @contextmanager
    def locked(self):
        with business_transaction() as receipt:
            lock_users(user_ids=(self.leader.pk, self.member.pk, self.outsider.pk, self.admin.pk))
            yield receipt

    def notify(self, user, **overrides):
        return create_notification(recipient_id=user.pk, **(self.params | overrides))

    def batch(self, ids, **overrides):
        return create_notifications(recipient_ids=ids, **(self.params | overrides))


class NotificationMySQLTests(NotificationWriteCase):
    def creation_params(self, request, event_type, *, ctx):
        return {
            "event_type": event_type,
            "event_key": f"lab_creation_request:{request.pk}:1:{event_type.lower()}",
            "ctx": ctx,
            "target_type": "LAB_CREATION_REQUEST",
            "target_id": request.pk,
        }

    def test_single_write_uses_context_time_and_fixed_content(self):
        with self.locked() as receipt:
            notice = self.notify(self.member)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        notice.refresh_from_db()
        self.assertEqual(notice.recipient_id, self.member.pk)
        self.assertEqual(notice.lab_id, self.lab.pk)
        self.assertEqual(notice.created_at, self.ctx.now)
        self.assertEqual(notice.title, "预约已过期")
        self.assertEqual(notice.content, "你的一项预约已过期。")
        self.assertIsNone(notice.read_at)

    def test_batch_deduplicates_preserves_first_occurrence_order_and_shares_key(self):
        self.prepare_leader_batch()
        values = [self.member.pk, self.leader.pk, self.member.pk]
        with self.locked():
            rows = self.batch(iter(values))
            self.assertEqual([row.recipient_id for row in rows], values[:2])
            self.assertEqual(Notification.objects.filter(event_key=self.params["event_key"]).count(), 2)
        with self.locked():
            replay = self.batch([self.leader.pk, self.member.pk])
        self.assertEqual([row.recipient_id for row in replay], [self.leader.pk, self.member.pk])
        self.assertEqual([row.pk for row in replay], [rows[1].pk, rows[0].pk])
        self.assertEqual(Notification.objects.filter(event_key=self.params["event_key"]).count(), 2)

    def test_duplicate_does_not_change_time_content_or_read_status(self):
        with self.locked():
            row = self.notify(self.member)
        later = self.ctx.now + timedelta(minutes=1)
        Notification.objects.filter(pk=row.pk).update(read_at=later)
        with self.locked():
            replay = self.notify(self.member, ctx=replace(self.ctx, now=later))
        self.assertEqual(replay.pk, row.pk)
        row.refresh_from_db()
        self.assertEqual((row.created_at, row.read_at), (self.ctx.now, later))
        self.assertEqual((replay.title, replay.content), (row.title, row.content))
        self.assertEqual(Notification.objects.count(), 1)

    def test_conflicting_type_scope_target_and_content_abort_business_transaction(self):
        # Use a generic key so all conflicting inputs reach the stored-row comparison.
        request = LabJoinRequest.objects.create(applicant=self.member, lab=self.lab, status="APPROVED")
        self.params.update(event_type="LAB_JOIN_APPROVED", target_type="LAB_JOIN_REQUEST",
                           target_id=request.pk, event_key=f"lab_join_request:{request.pk}:1:result")
        with self.locked():
            row = self.notify(self.member)
        for changes in (
            {"event_type": "LAB_JOIN_REJECTED"},
            {"ctx": replace(self.ctx, lab_id=self.other_lab.pk)},
            {"target_id": request.pk + 1},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(NotificationEventConflict), self.locked():
                    Lab.objects.filter(pk=self.lab.pk).update(name="Uncommitted")
                    self.notify(self.member, **changes)
        Notification.objects.filter(pk=row.pk).update(content="旧模板正文")
        with self.assertRaises(NotificationEventConflict), self.locked():
            self.notify(self.member)
        self.lab.refresh_from_db()
        row.refresh_from_db()
        self.assertEqual(self.lab.name, "Materials")
        self.assertEqual(row.content, "旧模板正文")
        self.assertEqual(Notification.objects.count(), 1)

    def test_pending_platform_creation_only_notifies_active_admins(self):
        request = LabCreationRequest.objects.create(applicant=self.member, proposed_name="New lab")
        params = self.creation_params(request, "LAB_CREATION_SUBMITTED", ctx=self.platform_ctx)
        with self.locked():
            row = self.notify(self.admin, **params)
        self.assertIsNone(row.lab_id)
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.member, **params)
        User.objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.admin, **(params | {"event_key": f"lab_creation_request:{request.pk}:2:submit"}))
        self.assertEqual(Notification.objects.count(), 1)

    def test_creation_approval_binds_created_lab_and_applicant(self):
        request = LabCreationRequest.objects.create(
            applicant=self.leader, proposed_name=self.lab.name,
            status=LabCreationRequest.Status.APPROVED, created_lab=self.lab,
        )
        params = self.creation_params(request, "LAB_CREATION_APPROVED", ctx=self.ctx)
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).lab_id, self.lab.pk)
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.member, **params)
        for ctx in (self.platform_ctx, replace(self.ctx, lab_id=self.other_lab.pk)):
            with self.subTest(scope=ctx.scope, lab=ctx.lab_id):
                with self.assertRaises(NotificationContractError), self.locked():
                    self.notify(self.leader, **(params | {
                        "ctx": ctx, "event_key": f"lab_creation_request:{request.pk}:2:approve",
                    }))
        self.assertEqual(Notification.objects.count(), 1)

    def test_join_result_binds_lab_state_and_actual_applicant_without_membership(self):
        request = LabJoinRequest.objects.create(
            applicant=self.outsider, lab=self.lab, status=LabJoinRequest.Status.REJECTED
        )
        params = {
            "event_type": "LAB_JOIN_REJECTED",
            "event_key": f"lab_join_request:{request.pk}:1:result",
            "target_type": "LAB_JOIN_REQUEST",
            "target_id": request.pk,
        }
        for bad in (
            {"ctx": replace(self.ctx, lab_id=self.other_lab.pk)},
            {"event_type": "LAB_JOIN_APPROVED"},
            {"target_id": request.pk + 1},
        ):
            with self.subTest(overrides=bad):
                with self.assertRaises(NotificationContractError), self.locked():
                    self.notify(self.outsider, **(params | bad))
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.member, **params)
        with self.locked():
            self.assertEqual(self.notify(self.outsider, **params).recipient_id, self.outsider.pk)

    def test_local_leader_notice_rejects_cross_lab_member_admin_and_disabled_leader(self):
        params = self.fault_params()
        with self.locked():
            self.notify(self.leader, **params)
        for user in (self.member, self.outsider, self.admin):
            with self.subTest(user=user.pk):
                with self.assertRaises(NotificationContractError), self.locked():
                    self.notify(user, **params)
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).recipient_id, self.leader.pk)
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.leader, **self.fault_params())

    def assert_leader_notice_replays_after_membership_change(self, **membership_changes):
        params = self.fault_params()
        with self.locked():
            original = self.notify(self.leader, **params)
        with self.locked():
            LabMembership.objects.filter(user=self.member, lab=self.lab).update(
                role=LabMembership.Role.LEADER
            )
            self.assertEqual(LabMembership.objects.filter(
                user=self.leader, lab=self.lab
            ).update(**membership_changes), 1)
        with self.locked():
            replay = self.notify(self.leader, **params)
        self.assertEqual(replay.pk, original.pk)
        with self.assertRaisesRegex(
            NotificationContractError, "Recipient lacks the required local role"
        ), self.locked():
            self.notify(self.leader, **self.fault_params())
        self.assertEqual(Notification.objects.count(), 1)

    def test_removed_leader_role_allows_replay_but_rejects_new_notification(self):
        self.assert_leader_notice_replays_after_membership_change(role=LabMembership.Role.MEMBER)

    def test_ended_membership_allows_replay_but_rejects_new_leader_notification(self):
        self.assert_leader_notice_replays_after_membership_change(
            status=LabMembership.Status.ENDED, active_marker=None, ended_at=self.ctx.now
        )

    def test_join_request_status_change_allows_replay_but_rejects_new_pending_notification(self):
        request = LabJoinRequest.objects.create(applicant=self.outsider, lab=self.lab)
        params = {
            "event_type": "LAB_JOIN_SUBMITTED",
            "event_key": f"lab_join_request:{request.pk}:1:submit",
            "target_type": "LAB_JOIN_REQUEST",
            "target_id": request.pk,
        }
        with self.locked():
            original = self.notify(self.leader, **params)
            LabJoinRequest.objects.filter(pk=request.pk).update(
                status=LabJoinRequest.Status.REJECTED, reviewed_by=self.leader, reviewed_at=self.ctx.now
            )
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).pk, original.pk)
        with self.assertRaisesRegex(
            NotificationContractError, "ORG request state does not match notification event"
        ), self.locked():
            self.notify(self.leader, **(params | {
                "event_key": f"lab_join_request:{request.pk}:2:submit",
            }))
        self.assertEqual(Notification.objects.count(), 1)

    def test_mixed_replay_batch_rejects_ineligible_new_recipient_without_changes(self):
        params = self.fault_params()
        with self.locked():
            original = self.notify(self.leader, **params)
            LabMembership.objects.filter(user=self.member, lab=self.lab).update(
                role=LabMembership.Role.LEADER
            )
            Notification.objects.filter(pk=original.pk).update(read_at=self.ctx.now)
        before = Notification.objects.values().get(pk=original.pk)
        later_ctx = replace(self.ctx, now=self.ctx.now + timedelta(minutes=1))
        with self.assertRaisesRegex(
            NotificationContractError, "Recipient lacks the required local role"
        ), self.locked() as receipt:
            self.batch([self.member.pk, self.leader.pk, self.outsider.pk], ctx=later_ctx, **params)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertEqual(list(Notification.objects.values()), [before])
        with self.locked():
            self.assertEqual(self.notify(self.member, **params).recipient_id, self.member.pk)

    def test_direct_grant_requires_current_local_membership(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="Category")
        grant = Qualification.objects.create(
            membership=LabMembership.objects.get(user=self.member, lab=self.lab), category=category,
            granted_by=self.leader, trainer="Trainer", training_date=timezone.localdate(),
            training_evidence="Evidence", training_version=1,
            category_name_snapshot=category.name, lab_name_snapshot=self.lab.name,
        )
        params = {
            "event_type": "QUALIFICATION_GRANTED",
            "target_id": grant.pk,
            "event_key": f"qualification:{grant.pk}:1:granted",
            "target_type": "QUALIFICATION",
        }
        ctx = replace(self.ctx, actor_role=ActorRole.LEADER, actor_id=self.leader.pk, event_key=params["event_key"])
        params["ctx"] = ctx
        with self.locked():
            Qualification.objects.filter(pk=grant.pk).update(granted_at=ctx.now, valid_from=ctx.now)
            AuditLog.objects.create(
                actor_id=ctx.actor_id, actor_role=ctx.actor_role, scope=ctx.scope, lab_id=ctx.lab_id,
                request_id=ctx.request_id, occurred_at=ctx.now, action="QUALIFICATION_GRANTED",
                target_type="QUALIFICATION", target_id=grant.pk, result=Result.SUCCESS, after_data={"status": "ACTIVE"},
            )
            self.notify(self.member, **params)
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.outsider, **params)

    def test_invalid_recipients_are_rejected_before_any_batch_insertion(self):
        for invalid in (True, self.admin.pk, self.admin.pk + 100):
            with self.subTest(invalid=invalid):
                with self.assertRaises(NotificationContractError), self.locked():
                    self.batch([self.member.pk, invalid])
                self.assertFalse(Notification.objects.exists())

    def test_plain_atomic_does_not_satisfy_the_public_lock_guard(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.notify(self.member)
        self.assertFalse(Notification.objects.exists())

    def test_callers_business_rollback_also_removes_notifications(self):
        with self.assertRaisesRegex(RuntimeError, "test rollback"), self.locked() as receipt:
            Lab.objects.filter(pk=self.lab.pk).update(name="Uncommitted")
            self.notify(self.member)
            raise RuntimeError("test rollback")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.name, "Materials")
        self.assertFalse(Notification.objects.exists())

    def test_second_insert_database_error_rolls_back_partial_batch_and_existing_business_write(self):
        self.prepare_leader_batch()
        manager = Notification.objects
        real_write = manager.get_or_create

        def fail_second(**kwargs):
            if kwargs["recipient_id"] == self.leader.pk:
                # Force a real CHECK violation on the second insert.
                kwargs["defaults"]["target_id"] = 0
            return real_write(**kwargs)

        with patch.object(manager, "get_or_create", side_effect=fail_second) as insert:
            with self.assertRaises(IntegrityError), self.locked() as receipt:
                Lab.objects.filter(pk=self.lab.pk).update(name="Uncommitted")
                self.batch([self.member.pk, self.leader.pk])
        self.assertEqual(insert.call_count, 2)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.name, "Materials")
        self.assertFalse(Notification.objects.exists())

    def test_internal_error_escapes_expected_business_error_handler(self):
        with self.assertRaises(NotificationContractError), self.locked() as receipt:
            Lab.objects.filter(pk=self.lab.pk).update(name="Uncommitted")
            try:
                with business_savepoint():
                    self.notify(self.member, data={"body": "synthetic"})
            except ExpectedBusinessError:
                self.fail("A required-notification failure was misclassified.")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.name, "Materials")

    def test_unread_count_is_isolated_and_disabled_messages_can_be_saved(self):
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        with self.locked():
            unread = self.notify(self.member)
            read = self.notify(self.member, **self.expired_params())
            self.notify(self.leader, **self.fault_params())
        Notification.objects.filter(pk=read.pk).update(read_at=self.ctx.now)
        self.assertEqual(get_unread_count(self.member.pk), 0)
        self.assertEqual(get_unread_count(self.leader.pk), 1)
        User.objects.filter(pk=self.member.pk).update(is_active=True)
        self.assertEqual(get_unread_count(self.member.pk), 1)
        self.assertTrue(Notification.objects.filter(pk=unread.pk, read_at__isnull=True).exists())
        self.assertEqual(get_unread_count(self.outsider.pk), 0)
