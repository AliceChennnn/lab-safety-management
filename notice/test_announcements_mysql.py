from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, connection, connections, transaction
from django.db.transaction import TransactionManagementError
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultBookingRecovery, FaultReport
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from workflows import announcements as workflow

from . import announcement_queries as queries
from . import announcements as service
from .announcement_actions import apply_manual_form
from .announcement_events import AnnouncementEventConflict
from .models import Announcement, AnnouncementRevision, Notification
from .selectors import get_unread_count


class AnnouncementMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Announcement, AnnouncementRevision)
        self.leader = User.objects.create_user(username="leader")
        self.second = User.objects.create_user(username="second")
        self.member = User.objects.create_user(username="member")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        self.other = Lab.objects.create(name="Other", created_by=self.second)
        for user in (self.leader, self.second):
            LabMembership.objects.create(user=user, lab=self.lab, role="LEADER")
        LabMembership.objects.create(user=self.second, lab=self.other, role="LEADER")
        self.membership = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.local = dict(ctx=self.session(self.leader), lab_id=self.lab.pk)
        self.peer = dict(ctx=self.session(self.second), lab_id=self.lab.pk)
        self.platform = dict(ctx=self.session(self.admin), lab_id=None)
        self.reader = dict(ctx=self.session(self.member), lab_id=self.lab.pk)

    def session(self, user):
        session = SessionStore()
        session.update(dict(user_id=user.pk, session_version=user.session_version,
                            last_activity_at=timezone.now().isoformat()))
        session.create()
        return RequestContext(user.pk, session.session_key, "announcement", None)

    def publish(self, scope):
        return service.publish_manual_announcement(**scope, title=" original ", content="body")

    def fault(self):
        now = timezone.now()
        category = EquipmentCategory.objects.create(lab=self.lab, name="category")
        self.device = Equipment.objects.create(
            lab=self.lab, category=category, name="Device", asset_code="D1",
            status="FAULTED", booking_open=False,
        )
        self.report = FaultReport.objects.create(
            reporter=self.membership, equipment=self.device, description="private", occurrence_stage="OTHER",
            status="CONFIRMED", confirmed_by=self.leader, confirmed_at=now, confirmation_note="sensitive",
        )
        ActiveFault.objects.create(fault=self.report, equipment=self.device)
        self.event = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, now, "fault",
            f"fault:{self.report.pk}:1:fault_confirmed", None,
        )

    def announce(self, event="FAULT_CONFIRMED", **overrides):
        key = f"fault:{self.report.pk}:1:{event.lower()}"
        ctx = replace(self.event, event_key=key)
        args = dict(ctx=ctx, event_key=key, lab_id=self.lab.pk, event_type=event,
                    data={"fault_id": self.report.pk})
        return service.publish_system_announcement(**(args | overrides))

    def test_workflow_rechecks_session_and_current_role(self):
        args = dict(request_ctx=self.local["ctx"], lab_id=self.lab.pk, title="title", content="content")
        LabMembership.objects.filter(user=self.leader, lab=self.lab).update(role="MEMBER")
        with self.assertRaises(AccessDenied):
            workflow.publish_manual_announcement(**args)
        User.objects.filter(pk=self.leader.pk).update(session_version=self.leader.session_version + 1)
        with self.assertRaises(AuthRequired):
            workflow.publish_manual_announcement(**args)
        self.assertFalse(Announcement.objects.exists())

    def test_manual_workflow_requires_real_audit_and_persisted_versions(self):
        for scope in (self.local, self.platform):
            params = dict(request_ctx=scope["ctx"], lab_id=scope["lab_id"], files={})
            data = dict(title="secret title", content="private body")
            row = apply_manual_form(**params, operation="publish", data=data)
            params["announcement_id"] = row.pk
            if scope is self.local:
                params["request_ctx"] = self.peer["ctx"]
            edited = dict(title="updated", content="updated body", expected_revision_no="1")
            apply_manual_form(**params, operation="edit", data=edited)
            with self.assertRaises(StateConflict):
                apply_manual_form(**params, operation="edit", data=edited)
            apply_manual_form(**params, operation="withdraw", data={"confirm": "on"})
            self.assertEqual(row.revisions.count(), 2)
            original = dict(source="MANUAL", status="PUBLISHED", revision_no=1)
            revised = {**original, "revision_no": 2}
            logs = AuditLog.objects.filter(target_type="ANNOUNCEMENT", target_id=row.pk).order_by("pk")
            self.assertEqual(list(logs.values_list("action", "before_data", "after_data")), [
                ("ANNOUNCEMENT_PUBLISHED", None, original),
                ("ANNOUNCEMENT_EDITED", original, revised),
                ("ANNOUNCEMENT_WITHDRAWN", revised, {**revised, "status": "WITHDRAWN"}),
            ])
            for log in logs:
                self.assertEqual((log.result, log.reason_code, log.lab_id), ("SUCCESS", "", scope["lab_id"]))
                self.assertEqual(log.actor_role, "LEADER" if scope is self.local else "PLATFORM_ADMIN")

    def test_session_refresh_failure_rolls_back_publication_revision_and_real_audit(self):
        def refuse_after_audit(request, *, now):
            row = Announcement.objects.get()
            self.assertEqual(row.revisions.get().revision_no, 1)
            log = AuditLog.objects.get()
            self.assertEqual((log.action, log.target_id, log.occurred_at),
                             ("ANNOUNCEMENT_PUBLISHED", row.pk, now))
            raise AuthRequired()

        with patch.object(workflow, "refresh_locked_session", side_effect=refuse_after_audit):
            with self.assertRaises(AuthRequired):
                workflow.publish_manual_announcement(request_ctx=self.local["ctx"], lab_id=self.lab.pk,
                                                     title="title", content="content")
        self.assertFalse(Announcement.objects.exists())
        self.assertFalse(AnnouncementRevision.objects.exists())
        self.assertFalse(AuditLog.objects.exists())

    def test_failed_edit_and_withdraw_audit_never_change_existing_announcement(self):
        with business_transaction():
            row = self.publish(self.local)
        params = dict(request_ctx=self.peer["ctx"], lab_id=self.lab.pk, announcement_id=row.pk, files={})
        with self.assertRaises(StateConflict):
            apply_manual_form(**params, operation="edit", data=dict(title="s", content="s", expected_revision_no="2"))
        for operation, fields in (
            ("edit", dict(title="new", content="new", expected_revision_no="1")),
            ("withdraw", dict(confirm="on")),
        ):
            with patch.object(workflow.audit, "record_event", side_effect=ServiceUnavailable()):
                with self.assertRaises(ServiceUnavailable):
                    apply_manual_form(**params, operation=operation, data=fields)
        self.assertFalse(AuditLog.objects.exists())
        row.refresh_from_db()
        self.assertEqual((row.status, row.title, row.revisions.count()), ("PUBLISHED", "original", 1))

    def test_system_workflow_atomic_audit_or_rollback_and_idempotency(self):
        self.fault()
        args = dict(lab_id=self.lab.pk, event_type="FAULT_CONFIRMED", event_key=self.event.event_key,
                    data={"fault_id": self.report.pk}, ctx=self.event)
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            with patch.object(workflow.audit, "record_event", side_effect=ServiceUnavailable()):
                with self.assertRaises(ServiceUnavailable):
                    workflow.publish_system_announcement(**args)
            self.assertFalse(Announcement.objects.exists())
            self.assertFalse(AnnouncementRevision.objects.exists())
            self.assertFalse(AuditLog.objects.exists())
            first = workflow.publish_system_announcement(**args)
            replay = workflow.publish_system_announcement(**args)
            self.assertEqual(first.pk, replay.pk)
            self.assertEqual(first.revisions.count(), 1)
            log = AuditLog.objects.get(target_type="ANNOUNCEMENT", target_id=first.pk)
            self.assertEqual((log.action, log.actor_role, log.actor_id, log.lab_id),
                             ("SYSTEM_ANNOUNCEMENT_CREATED", "SYSTEM", None, self.lab.pk))
            self.assertIsNone(log.before_data)
            self.assertEqual(log.after_data, {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1})

    def test_system_replay_rejects_missing_or_inconsistent_original_audit(self):
        self.fault()
        args = dict(lab_id=self.lab.pk, event_type="FAULT_CONFIRMED", event_key=self.event.event_key,
                    data={"fault_id": self.report.pk}, ctx=self.event)
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            row = self.announce()
            with self.assertRaises(AnnouncementEventConflict):
                workflow.publish_system_announcement(**args)
            self.assertFalse(AuditLog.objects.exists())
            AuditLog.objects.create(
                lab=self.other, actor_role="SYSTEM", scope="LAB", request_id="different",
                action="SYSTEM_ANNOUNCEMENT_CREATED", target_type="ANNOUNCEMENT", target_id=row.pk,
                result="SUCCESS", after_data={"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1},
            )
            with self.assertRaises(AnnouncementEventConflict):
                workflow.publish_system_announcement(**args)
            self.assertEqual(AuditLog.objects.count(), 1)

    def test_database_constraints(self):
        fields = dict(title="title", content="body", lab=self.lab, source="SYSTEM", event_key="event")
        for bad in (
            dict(lab=None), dict(event_key=""), dict(event_key=None),
            dict(source="MANUAL", published_by=self.leader), dict(source="other"),
            dict(status="WITHDRAWN", withdrawn_by=self.leader, withdrawn_at=timezone.now()),
        ):
            with self.subTest(bad=bad), self.assertRaises(IntegrityError), transaction.atomic():
                Announcement.objects.create(**(fields | bad))
        row = Announcement.objects.create(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Announcement.objects.create(**fields)
        row.revisions.create(revision_no=1, title="title", content="body")
        for number in (0, 1):
            with self.assertRaises(IntegrityError), transaction.atomic():
                row.revisions.create(revision_no=number, title="title", content="body")

    def test_scope_session_and_management(self):
        for scope, error in (
            (self.reader, AccessDenied), (self.platform | dict(lab_id=self.lab.pk), ResourceNotFound),
            (self.local | dict(lab_id=None), AccessDenied),
            (self.local | dict(lab_id=self.other.pk), ResourceNotFound),
        ):
            with self.assertRaises(error), business_transaction():
                self.publish(scope)
        with business_transaction():
            row = self.publish(self.platform)
        self.assertEqual(row.published_by_id, self.admin.pk)
        self.assertIsNone(row.lab_id)
        self.assertEqual(queries.get_announcement(
            **(self.reader | dict(lab_id=None)), announcement_id=row.pk,
        )["content"], "body")
        with self.assertRaises(ResourceNotFound), business_transaction():
            service.withdraw_manual_announcement(**self.local, announcement_id=row.pk)
        with self.assertRaises(AccessDenied):
            queries.list_manageable_announcements(**self.reader)
        with business_transaction():
            service.edit_manual_announcement(expected_revision_no=1, **self.platform, announcement_id=row.pk, title="t", content="c")
        with business_transaction():
            service.withdraw_manual_announcement(**self.platform, announcement_id=row.pk)
        User.objects.filter(pk=self.leader.pk).update(session_version=self.leader.session_version + 1)
        with self.assertRaises(AuthRequired), business_transaction():
            self.publish(self.local)
        User.objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(AuthRequired):
            queries.list_announcements(**self.platform)

    def test_peer_history_withdrawal_and_notification_isolation(self):
        Notification.objects.create(recipient=self.member, event_type="test", event_key="one",
                                    title="private", content="text")
        with business_transaction():
            row = self.publish(self.local)
        self.assertIsNone(row.event_key)
        self.assertEqual(row.revisions.get().created_at, row.published_at)
        target = self.peer | dict(announcement_id=row.pk)
        with business_transaction():
            edited = service.edit_manual_announcement(expected_revision_no=1, **target, title="changed", content="new")
        self.assertEqual(queries.get_manageable_announcement(**target)["revision_no"], 2)
        with self.assertRaises(StateConflict), business_transaction():
            service.edit_manual_announcement(**target, expected_revision_no=1, title="stale", content="stale")
        self.assertEqual(edited.updated_by_id, self.second.pk)
        self.assertEqual(queries.get_manageable_announcement(**target)["content"], "new")
        self.assertEqual(list(row.revisions.order_by("revision_no").values_list(
            "revision_no", "title", "created_by_id",
        )), [(1, "original", self.leader.pk), (2, "changed", self.second.pk)])
        version = row.revisions.get(revision_no=1)
        with self.assertRaises(TypeError):
            version.delete()
        with self.assertRaises(TypeError):
            version.save()
        with business_transaction():
            withdrawn = service.withdraw_manual_announcement(**target)
        self.assertEqual(withdrawn.withdrawn_by_id, self.second.pk)
        self.assertIsNotNone(withdrawn.withdrawn_at)
        with self.assertRaises(StateConflict), business_transaction():
            service.edit_manual_announcement(expected_revision_no=2, **target, title="again", content="again")
        self.assertEqual(row.revisions.count(), 2)
        self.assertEqual(queries.list_announcements(**self.reader), [])
        with self.assertRaises(ResourceNotFound):
            queries.get_announcement(**self.reader, announcement_id=row.pk)
        self.assertEqual(queries.get_manageable_announcement(**target)["status"], "WITHDRAWN")
        self.assertEqual(queries.list_manageable_announcements(**self.peer)[0]["revision_no"], 2)
        with self.assertRaises(AccessDenied):
            queries.get_manageable_announcement(**self.reader, announcement_id=row.pk)
        LabMembership.objects.filter(user=self.second, lab=self.lab).update(role="MEMBER")
        with self.assertRaises(AccessDenied):
            queries.get_manageable_announcement(**target)
        with business_transaction():
            replacement = self.publish(self.local)
        self.assertNotEqual(replacement.pk, row.pk)
        self.assertEqual(get_unread_count(self.member.pk), 1)

    def test_read_scope_loss_and_no_writes(self):
        with business_transaction():
            row = self.publish(self.local)
        with CaptureQueriesContext(connection) as captured:
            summary = queries.list_announcements(**self.reader)
            detail = queries.get_announcement(**self.reader, announcement_id=row.pk)
        self.assertFalse(any(q["sql"].split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}
                             for q in captured))
        self.assertNotIn("content", summary[0])
        self.assertNotIn("event_key", detail)
        self.assertEqual(detail["content"], "body")
        with self.assertRaises(ResourceNotFound):
            queries.get_announcement(**(self.peer | dict(lab_id=self.other.pk)), announcement_id=row.pk)
        LabMembership.objects.filter(pk=self.membership.pk).update(status="ENDED", active_marker=None)
        with self.assertRaises(ResourceNotFound):
            queries.get_announcement(**self.reader, announcement_id=row.pk)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED")
        with self.assertRaises(ResourceNotFound):
            queries.list_announcements(**self.peer)

    def test_lock_and_atomic_initial_revision(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.publish(self.local)
        with business_transaction(), patch.object(AnnouncementRevision.objects, "create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.publish(self.local)
            self.assertFalse(Announcement.objects.exists())
        with self.assertRaises(RuntimeError), business_transaction():
            self.publish(self.local)
            raise RuntimeError("downstream")
        self.assertFalse(AnnouncementRevision.objects.exists())
        self.assertFalse(Announcement.objects.exists())

    def test_system_scope_and_first_version_failure(self):
        self.fault()
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.announce()
        with business_transaction():
            lock_users(user_ids=[self.leader.pk, self.second.pk])
            # A legitimate leader and context for the wrong lab cannot bind this fault.
            wrong = replace(self.event, actor_id=self.second.pk, lab_id=self.other.pk)
            with self.assertRaises(AnnouncementEventConflict):
                self.announce(ctx=wrong, lab_id=self.other.pk)
            with self.assertRaises(AnnouncementEventConflict):
                self.announce(ctx=replace(self.event, actor_id=self.second.pk))
            with patch.object(AnnouncementRevision.objects, "create", side_effect=RuntimeError("revision")):
                with self.assertRaisesRegex(RuntimeError, "revision"):
                    self.announce()
            self.assertFalse(Announcement.objects.exists())

    def test_system_history_and_event_conflicts(self):
        self.fault()
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            row = self.announce()
            self.assertEqual(self.announce().pk, row.pk)
            for args in (dict(data={"fault_id": self.report.pk + 1}), dict(lab_id=self.other.pk),
                         dict(event_key="other"), dict(data={"fault_id": self.report.pk, "body": "text"})):
                with self.assertRaises(AnnouncementEventConflict):
                    self.announce(**args)
        self.assertEqual(row.revisions.get().content, row.content)
        self.assertIsNone(row.published_by_id)
        self.assertIn(self.device.name, row.content)
        Equipment.objects.filter(pk=self.device.pk).update(name="renamed")
        with business_transaction():
            lock_users(user_ids=[self.leader.pk, self.second.pk])
            self.assertEqual(self.announce().content, row.content)
            with self.assertRaises(AnnouncementEventConflict):
                self.announce(ctx=replace(self.event, actor_id=self.second.pk))
        self.assertNotIn("private", row.content)
        self.assertNotIn("sensitive", row.content)
        self.assertEqual(queries.list_manageable_announcements(**self.local), [])
        self.assertEqual(queries.get_announcement(**self.reader, announcement_id=row.pk)["source"], "SYSTEM")
        target = self.local | dict(announcement_id=row.pk)
        with self.assertRaises(ResourceNotFound), business_transaction():
            service.withdraw_manual_announcement(**target)
        with self.assertRaises(ResourceNotFound), business_transaction():
            service.edit_manual_announcement(expected_revision_no=1, **target, title="bad", content="bad")
        Announcement.objects.filter(pk=row.pk).update(content="inconsistent")
        with self.assertRaises(AnnouncementEventConflict), business_transaction():
            self.announce()

    def test_real_fault_binding_and_resolution(self):
        self.fault()
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            self.report.status = "REPORTED"
            self.report.save()
            with self.assertRaises(AnnouncementEventConflict):
                self.announce()
            self.report.status = "CONFIRMED"
            self.report.save()
            self.announce()
            ActiveFault.objects.filter(fault=self.report).delete()
            self.event = replace(self.event, now=timezone.now())
            self.report.status = "RESOLVED"
            self.report.closed_at = self.event.now
            self.report.closed_by = self.leader
            self.report.save()
            self.device.status = "AVAILABLE"
            self.device.save()
            with self.assertRaises(AnnouncementEventConflict):
                self.announce("BOOKING_REOPENED")
            row = self.announce("REPAIR_COMPLETED")
            self.assertIn("暂未开放预约", row.content)
            self.assertNotEqual(row.pk, self.announce().pk)
            self.device.booking_open = True
            self.device.save()
            self.event = replace(self.event, now=self.event.now + timedelta(minutes=1))
            self.assertEqual(self.announce("REPAIR_COMPLETED").pk, row.pk)
            with self.assertRaises(AnnouncementEventConflict):
                self.announce("BOOKING_REOPENED")
        self.assertEqual(AnnouncementRevision.objects.count(), 2)

    def resolve(self, combined):
        ActiveFault.objects.filter(fault=self.report).delete()
        FaultReport.objects.filter(pk=self.report.pk).update(
            status="RESOLVED", closed_at=self.event.now, closed_by=self.leader,
        )
        Equipment.objects.filter(pk=self.device.pk).update(status="AVAILABLE", booking_open=combined)

    def publish_event(self, name, when, actor, recovery=None):
        key = f"fault:{self.report.pk}:1:{name.lower()}"
        ctx = replace(self.event, now=when, actor_id=actor.pk, event_key=key, request_id=self.event.request_id + "-" + name.lower())
        data = {"fault_id": self.report.pk}
        if recovery is not None:
            data["recovery_id"] = recovery
        return workflow.publish_system_announcement(
            lab_id=self.lab.pk, event_type=name, event_key=key, data=data, ctx=ctx,
        )

    def test_dismissed_reopening_reuses_original_revision_and_audit(self):
        self.fault()
        closed = timezone.now()
        now = closed + timedelta(minutes=5)
        with business_transaction():
            lock_users(user_ids=[self.leader.pk, self.second.pk])
            ActiveFault.objects.filter(fault=self.report).delete()
            FaultReport.objects.filter(pk=self.report.pk).update(
                status="DISMISSED", confirmed_by=None, confirmed_at=None, confirmation_note="",
                closed_by=self.leader, closed_at=closed, closure_note="private",
            )
            Equipment.objects.filter(pk=self.device.pk).update(status="AVAILABLE", booking_open=True)
            recovery = FaultBookingRecovery.objects.create(
                fault=self.report, reopened_by=self.second, reopened_at=now, with_repair=False,
            )
            for event, pk in (("FAULT_CONFIRMED", None), ("REPAIR_COMPLETED", None),
                              ("REPAIR_AND_REOPEN", recovery.pk)):
                with self.assertRaises(AnnouncementEventConflict):
                    self.publish_event(event, now, self.second, pk)
            row = self.publish_event("BOOKING_REOPENED", now, self.second, recovery.pk)
            self.assertNotIn("维修", row.title + row.content)
            self.assertNotIn("private", row.content)
            original = row.revisions.get()
            log = AuditLog.objects.get()
        Equipment.objects.filter(pk=self.device.pk).update(name="renamed", booking_open=False)
        self.event = replace(self.event, request_id="replay")
        with business_transaction():
            lock_users(user_ids=[self.second.pk])
            replay = self.publish_event("BOOKING_REOPENED", now + timedelta(days=1), self.second, recovery.pk)
            self.assertEqual((replay.pk, replay.content), (row.pk, row.content))
        self.assertEqual(AnnouncementRevision.objects.get().pk, original.pk)
        self.assertEqual(AuditLog.objects.get().pk, log.pk)

    def test_split_repair_and_actual_reopening_replay_after_equipment_changes(self):
        self.fault()
        closed = self.event.now
        reopened = closed + timedelta(minutes=10)
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            self.resolve(False)
            repair = self.publish_event("REPAIR_COMPLETED", closed, self.leader)
            self.assertIn("暂未开放预约", repair.content)
        with business_transaction():
            lock_users(user_ids=[self.second.pk, self.leader.pk])
            Equipment.objects.filter(pk=self.device.pk).update(booking_open=True)
            recovery = FaultBookingRecovery.objects.create(
                fault=self.report, reopened_by=self.second, reopened_at=reopened, with_repair=False,
            )
            for event, actor, time, pk in (
                ("BOOKING_REOPENED", self.leader, reopened, recovery.pk),
                ("BOOKING_REOPENED", self.second, closed, recovery.pk),
                ("BOOKING_REOPENED", self.second, reopened, recovery.pk + 1),
                ("REPAIR_AND_REOPEN", self.second, reopened, recovery.pk),
            ):
                with self.assertRaises(AnnouncementEventConflict):
                    self.publish_event(event, time, actor, pk)
            separate = self.publish_event("BOOKING_REOPENED", reopened, self.second, recovery.pk)
            self.assertNotIn("已完成维修", separate.content)
            self.assertIn("已恢复开放预约", separate.content)
        Equipment.objects.filter(pk=self.device.pk).update(name="renamed", status="ARCHIVED", booking_open=False)
        later = reopened + timedelta(days=1)
        self.event = replace(self.event, request_id="replay")
        with business_transaction():
            lock_users(user_ids=[self.leader.pk, self.second.pk])
            a = self.publish_event("REPAIR_COMPLETED", later, self.leader)
            b = self.publish_event("BOOKING_REOPENED", later, self.second, recovery.pk)
            self.assertEqual((a.pk, b.pk, a.content, b.content),
                             (repair.pk, separate.pk, repair.content, separate.content))
            with self.assertRaises(AnnouncementEventConflict):
                self.publish_event("BOOKING_REOPENED", later, self.second, recovery.pk + 1)
        self.assertEqual(AnnouncementRevision.objects.count(), 2)
        self.assertCountEqual(AuditLog.objects.values_list("target_id", flat=True), [a.pk, b.pk])

    def test_combined_requires_same_actor_and_time_and_excludes_both_separate_events(self):
        self.fault()
        now = self.event.now
        with business_transaction():
            lock_users(user_ids=[self.leader.pk, self.second.pk])
            self.resolve(True)
            recovery = FaultBookingRecovery.objects.create(
                fault=self.report, reopened_by=self.second, reopened_at=now, with_repair=True,
            )
            with self.assertRaises(AnnouncementEventConflict):
                self.publish_event("REPAIR_AND_REOPEN", now, self.second, recovery.pk)
            later = now + timedelta(minutes=1)
            FaultBookingRecovery.objects.filter(pk=recovery.pk).update(reopened_by=self.leader, reopened_at=later)
            with self.assertRaises(AnnouncementEventConflict):
                self.publish_event("REPAIR_AND_REOPEN", later, self.leader, recovery.pk)
            FaultBookingRecovery.objects.filter(pk=recovery.pk).update(reopened_at=now)
            row = self.publish_event("REPAIR_AND_REOPEN", now, self.leader, recovery.pk)
            self.assertIn("已完成维修", row.content)
            self.assertIn("已恢复开放预约", row.content)
            Equipment.objects.filter(pk=self.device.pk).update(booking_open=False)
            with self.assertRaises(AnnouncementEventConflict):
                self.publish_event("REPAIR_COMPLETED", now, self.leader)
            with self.assertRaises(AnnouncementEventConflict):
                self.publish_event("BOOKING_REOPENED", now, self.leader, recovery.pk)
            replay = self.publish_event("REPAIR_AND_REOPEN", later, self.leader, recovery.pk)
            self.assertEqual(replay.pk, row.pk)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(AnnouncementRevision.objects.count(), 1)
        self.assertEqual(AuditLog.objects.count(), 1)

    def test_reopened_and_outer_rollback(self):
        self.fault()
        with self.assertRaisesRegex(RuntimeError, "downstream"), business_transaction():
            lock_users(user_ids=[self.leader.pk])
            ActiveFault.objects.filter(fault=self.report).delete()
            FaultReport.objects.filter(pk=self.report.pk).update(
                status="RESOLVED", closed_at=self.event.now, closed_by=self.leader,
            )
            Equipment.objects.filter(pk=self.device.pk).update(status="AVAILABLE", booking_open=True)
            for event in ("BOOKING_REOPENED", "REPAIR_AND_REOPEN"):
                with self.assertRaises(AnnouncementEventConflict):
                    self.announce(event, data={"fault_id": self.report.pk, "recovery_id": 1})
            with self.assertRaises(AnnouncementEventConflict):
                self.announce("REPAIR_COMPLETED")
            self.assertFalse(Announcement.objects.exists())
            Equipment.objects.filter(pk=self.device.pk).update(booking_open=False)
            self.announce("REPAIR_COMPLETED")
            self.assertEqual(Announcement.objects.count(), 1)
            raise RuntimeError("downstream")
        self.assertTrue(ActiveFault.objects.filter(fault=self.report).exists())
        self.assertFalse(Announcement.objects.exists())
        self.assertFalse(AnnouncementRevision.objects.exists())

    def race(self, operation):
        ready = Barrier(2, timeout=10)

        def worker(index):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    identity = cursor.fetchone()[0]
                ready.wait()
                with business_transaction():
                    return identity, operation(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(worker, n) for n in (0, 1)]
            first, second = [job.result(timeout=30) for job in jobs]
        self.assertNotEqual(first[0], second[0])
        return first[1], second[1]

    def test_concurrent_revisions(self):
        with business_transaction():
            row = self.publish(self.local)

        def edit(index):
            try:
                service.edit_manual_announcement(
                    **(self.local, self.peer)[index], announcement_id=row.pk, expected_revision_no=1,
                    title=str(index), content="new",
                )
            except StateConflict:
                return None
            return str(index)

        results = self.race(edit)
        self.assertEqual(results.count(None), 1)
        versions = list(row.revisions.order_by("revision_no"))
        self.assertEqual([r.revision_no for r in versions], [1, 2])
        self.assertIn(versions[-1].title, results)
        row.refresh_from_db()
        self.assertEqual(versions[-1].title, row.title)

    def test_concurrent_event(self):
        self.fault()

        def publish(index):
            lock_users(user_ids=[self.leader.pk])
            return workflow.publish_system_announcement(
                lab_id=self.lab.pk, event_type="FAULT_CONFIRMED", event_key=self.event.event_key,
                ctx=replace(self.event, request_id=f"concurrent-{index}"), data={"fault_id": self.report.pk},
            ).pk

        first, second = self.race(publish)
        self.assertEqual(AuditLog.objects.get().target_id, first)
        self.assertEqual(first, second)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(AnnouncementRevision.objects.count(), 1)

    def visit(self, scope, suffix="", *, lab=None):
        self.client.cookies[settings.SESSION_COOKIE_NAME] = scope["ctx"].session_key
        prefix = f"/labs/{lab.pk}" if lab else ""
        return self.client.get(f"{prefix}/announcements/{suffix}")

    def test_six_manual_post_routes_csrf_peer_edit_and_withdraw(self):
        for scope, prefix in ((self.platform, ""), (self.local, f"/labs/{self.lab.pk}")):
            client = Client(enforce_csrf_checks=True)
            client.cookies[settings.SESSION_COOKIE_NAME] = scope["ctx"].session_key
            base = prefix + "/announcements/manage/"
            self.assertEqual(client.get(base).status_code, 200)
            fields = dict(title="headline", content="plain")
            self.assertEqual(client.post(base + "publish/", fields).status_code, 403)
            fields["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
            response = client.post(base + "publish/", fields)
            self.assertEqual(response.status_code, 302)
            row = Announcement.objects.get(lab_id=scope["lab_id"])
            path = f"{base}{row.pk}/"
            self.assertEqual(response.url, path)
            if prefix:
                client.cookies[settings.SESSION_COOKIE_NAME] = self.peer["ctx"].session_key
            update = fields | dict(title="updated", expected_revision_no="1")
            self.assertEqual(client.post(path + "edit/", update).status_code, 302)
            self.assertEqual(client.post(path + "edit/", update).status_code, 409)
            confirmation = dict(confirm="on", csrfmiddlewaretoken=fields["csrfmiddlewaretoken"])
            self.assertEqual(client.post(path + "withdraw/", confirmation).status_code, 302)
            self.assertEqual(client.post(path + "withdraw/", confirmation).status_code, 409)
            row.refresh_from_db()
            author = self.second if prefix else self.admin
            self.assertEqual((row.status, row.updated_by_id, row.withdrawn_by_id, row.revisions.count()),
                             ("WITHDRAWN", author.pk, author.pk, 2))
            self.assertEqual(AuditLog.objects.filter(target_id=row.pk, target_type="ANNOUNCEMENT").count(), 3)

    def test_post_rejects_wrong_scope_target_overposting_and_lost_permission(self):
        with business_transaction():
            row = self.publish(self.local)
        path = f"/labs/{self.lab.pk}/announcements/manage/"
        for actor, url, status in (
            (self.reader, path, 403), (self.platform, path, 403), (self.local, "/announcements/manage/", 403),
        ):
            self.client.cookies[settings.SESSION_COOKIE_NAME] = actor["ctx"].session_key
            self.assertEqual(self.client.post(url + "publish/", {"title": "x", "content": "y"}).status_code, status)
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.peer["ctx"].session_key
        other = f"/labs/{self.other.pk}/announcements/manage/{row.pk}/withdraw/"
        self.assertEqual(self.client.post(other, {"confirm": "on"}).status_code, 404)
        self.assertEqual(self.client.post(path + "publish/", dict(title="x", content="y", source="SYSTEM")).status_code, 400)
        LabMembership.objects.filter(lab=self.lab, user=self.second).update(role="MEMBER")
        self.assertEqual(self.client.post(path + f"{row.pk}/withdraw/", {"confirm": "on"}).status_code, 403)
        row.refresh_from_db()
        self.assertEqual(row.status, "PUBLISHED")
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS").exists())

    def test_platform_and_local_pages_reauthorize(self):
        with business_transaction():
            global_row = self.publish(self.platform)
        with business_transaction():
            local = self.publish(self.local)
        self.assertContains(self.visit(self.reader), f"/announcements/{global_row.pk}/")
        self.assertContains(self.visit(self.platform, "manage/"), "发布公告")
        self.assertEqual(self.visit(self.local, "manage/").status_code, 403)
        self.assertEqual(self.visit(self.platform, lab=self.lab).status_code, 404)
        self.assertEqual(self.visit(self.reader, "manage/", lab=self.lab).status_code, 403)
        self.assertEqual(self.visit(self.peer, f"{local.pk}/", lab=self.other).status_code, 404)
        self.assertEqual(self.visit(self.reader, f"{local.pk}/").status_code, 404)
        self.assertContains(self.visit(self.reader, f"{local.pk}/", lab=self.lab), "original")
        LabMembership.objects.filter(pk=self.membership.pk).update(status="ENDED", active_marker=None)
        self.assertNotContains(self.visit(self.reader, f"{local.pk}/", lab=self.lab), "original", status_code=404)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED")
        self.assertEqual(self.visit(self.peer, "manage/", lab=self.lab).status_code, 404)

    def test_fault_announcement_list_uses_publication_time_device_name(self):
        self.fault()
        with business_transaction():
            announcement = self.announce()
        self.device.name = "Replacement name"
        self.device.save(update_fields=["name"])
        with business_transaction():
            manual = self.publish(self.local)
        page = self.visit(self.reader, lab=self.lab)
        self.assertContains(page, announcement.content)
        self.assertNotContains(page, self.device.name)
        self.assertNotContains(page, self.report.description)
        self.assertNotContains(page, f">{manual.content}<")
        recent = {row["id"]: row["system_summary"] for row in queries.recent_announcements(**self.reader)}
        self.assertEqual(recent, {announcement.pk: announcement.content, manual.pk: None})
        LabMembership.objects.filter(pk=self.membership.pk).update(status="ENDED", active_marker=None)
        self.assertNotContains(self.visit(self.reader, lab=self.lab), announcement.content, status_code=404)

    def test_peer_management_and_withdrawn_page(self):
        with business_transaction():
            row = self.publish(self.local)
        path = f"manage/{row.pk}/"
        self.assertContains(self.visit(self.peer, path, lab=self.lab), "expected_revision_no")
        with business_transaction():
            service.withdraw_manual_announcement(**self.peer, announcement_id=row.pk)
        self.assertNotContains(self.visit(self.reader, lab=self.lab), "original")
        self.assertEqual(self.visit(self.local, f"{row.pk}/", lab=self.lab).status_code, 404)
        detail = self.visit(self.local, path, lab=self.lab)
        self.assertContains(detail, "已撤回")
        self.assertNotContains(detail, "expected_revision_no")
        self.assertEqual(row.revisions.count(), 1)
        self.assertFalse(Notification.objects.exists())

    def test_system_detail_is_never_manageable(self):
        self.fault()
        with business_transaction():
            lock_users(user_ids=[self.leader.pk])
            row = self.announce()
        self.assertContains(self.visit(self.reader, f"{row.pk}/", lab=self.lab), "系统公告")
        self.assertNotContains(self.visit(self.peer, "manage/", lab=self.lab), row.title)
        self.assertEqual(self.visit(self.peer, f"manage/{row.pk}/", lab=self.lab).status_code, 404)
