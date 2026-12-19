from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection, connections, transaction
from django.db.transaction import TransactionManagementError
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from common.context import RequestContext
from common.exceptions import AccessDenied, AuthRequired, ResourceNotFound, ServiceUnavailable, StateConflict
from common.models import SystemWriteLock
from common.transactions import business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from fault.models import ActiveFault, FaultReport
from leave.models import LeaveRequest
from notice.models import Notification
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord
from workflows import governance as workflow
from workflows import governance_events
from workflows import org as join_workflow

from . import governance as service
from . import governance_queries as queries
from .models import Lab, LabJoinRequest, LabMembership
from .permissions import require_lab_leader, require_lab_member
from .selectors import get_effective_leader_count, get_formal_leader_count


class GovernanceMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Lab, LabMembership, ActiveUsage)
        self.member = User.objects.create_user(username="member")
        self.leader = User.objects.create_user(username="leader")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        self.other = Lab.objects.create(name="Other", created_by=self.leader)
        self.target = LabMembership.objects.create(lab=self.lab, user=self.member)
        self.origin = LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        self.away = LabMembership.objects.create(lab=self.other, user=self.member)
        self.admin_ctx = self.session(self.admin)
        self.owner_ctx = self.session(self.member)
        self.leader_ctx = self.session(self.leader)

    def session(self, user):
        session = SessionStore()
        session.update(dict(user_id=user.pk, session_version=user.session_version,
                            last_activity_at=timezone.now().isoformat()))
        session.create()
        return RequestContext(user.pk, session.session_key, uuid4().hex, "127.0.0.1")

    def args(self, ctx, target=None):
        return dict(ctx=ctx, lab_id=self.lab.pk, membership_id=(target or self.target).pk)

    def apply(self, operation, ctx, target=None):
        with business_transaction():
            return operation(**self.args(ctx, target))

    def counts(self):
        return get_formal_leader_count(self.lab.pk), get_effective_leader_count(self.lab.pk)

    def occupy(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="Equipment")
        device = Equipment.objects.create(lab=self.lab, category=category, name="Scope", asset_code="E1")
        start = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
        end = start + timedelta(hours=1)
        booking = Reservation.objects.create(
            membership=self.target, equipment=device, start_at=start, end_at=end, effective_end_at=end,
            status=Reservation.Status.IN_USE, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=device.name,
        )
        usage = UsageRecord.objects.create(reservation=booking, started_at=start, start_condition="NORMAL")
        return ActiveUsage.objects.create(equipment=device, usage=usage)

    def governance_args(self, ctx):
        return dict(request_ctx=ctx, lab_id=self.lab.pk, membership_id=self.target.pk)

    def grant(self, category, *, expires_at=None):
        return Qualification.objects.create(
            membership=self.target, category=category, granted_by=self.leader, trainer="t",
            valid_from=timezone.now() - timedelta(days=2), expires_at=expires_at,
            training_date=timezone.now().date(), training_evidence="private", training_version=1,
            category_name_snapshot=category.name, lab_name_snapshot=self.lab.name,
        )

    def pending_leave(self, start):
        end = start + timedelta(hours=1)
        return LeaveRequest.objects.create(
            membership=self.target, start_at=start, end_at=end, effective_end_at=end,
            approval_method="MANUAL", reason="private", lab_name_snapshot=self.lab.name,
        )

    def policy(self):
        return EquipmentPolicyRequest.objects.create(
            lab=self.lab, requested_by=self.member, request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type="CATEGORY", proposed_changes={}, reason="private",
        )

    def booking(self, device, start):
        end = start + timedelta(minutes=30)
        row = Reservation.objects.create(
            membership=self.target, equipment=device, start_at=start, end_at=end, effective_end_at=end,
            status="APPROVED", approval_method="AUTO", lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=device.name,
        )
        ReservationSlot.objects.create(reservation=row, equipment=device, slot_start=start)
        return row

    def test_pages_use_session_and_recheck_access_after_removal(self):
        lab = self.lab.pk
        target = self.target.pk
        members = reverse("org:members", args=[lab])
        leaders = reverse("org:leaders", args=[lab])
        remove = reverse("org:remove_member", args=[lab, target])
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.admin_ctx.session_key
        self.assertContains(self.client.get(leaders), reverse("org:appoint_leader", args=[lab, target]))
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.owner_ctx.session_key
        self.assertEqual(self.client.get(leaders).status_code, 403)
        self.assertNotContains(self.client.get(members), remove)
        self.assertEqual(self.client.post(remove, {"confirm": "on"}).status_code, 403)
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.leader_ctx.session_key
        self.assertContains(self.client.get(members), remove)
        self.assertRedirects(self.client.post(remove, {"confirm": "on"}), members, fetch_redirect_response=False)
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.owner_ctx.session_key
        self.assertEqual(self.client.get(members).status_code, 404)
        self.assertContains(self.client.get(reverse("org:membership_history")), "被移除")
        self.assertTrue(Notification.objects.filter(event_type="MEMBER_REMOVED", recipient=self.member).exists())

    def test_workflow_user_locks_once_in_order_before_session_and_lab(self):
        observed = []

        def observe(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper():
                for model in (SystemWriteLock, User, Session, Lab, LabMembership):
                    if f"FROM {connection.ops.quote_name(model._meta.db_table)} " in sql:
                        observed.append((model, params[0] if model is User else None))
                        break
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            workflow.remove_lab_member(**self.governance_args(self.leader_ctx))
        self.assertEqual(observed[:6], [
            (SystemWriteLock, None), (User, self.member.pk), (User, self.leader.pk),
            (Session, None), (Lab, None), (LabMembership, None),
        ])
        self.assertEqual([uid for model, uid in observed if model is User], [self.member.pk, self.leader.pk])

    def test_workflow_exit_invalidates_only_this_membership_and_uses_one_time(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="local")
        grant = self.grant(category)
        application = QualificationRequest.objects.create(
            requested_by=self.member, beneficiary_membership=self.target, category=category,
            trainer="t", training_date=timezone.now().date(), training_evidence="private",
            expected_training_version=1,
        )
        policy = self.policy()
        leave = self.pending_leave(timezone.now() + timedelta(days=1))
        ended = workflow.exit_lab(**self.governance_args(self.owner_ctx))
        self.assertEqual((ended.end_reason, ended.active_marker), ("LEFT", None))
        for row in (grant, application, policy, leave, self.away):
            row.refresh_from_db()
        self.assertEqual((grant.status, application.status, policy.status), ("INVALIDATED",) * 3)
        self.assertEqual((grant.invalidated_at, leave.terminated_at), (ended.ended_at,) * 2)
        self.assertEqual((grant.invalidated_reason, leave.termination_reason), ("MEMBER_EXIT",) * 2)
        self.assertEqual((leave.status, self.away.status), ("TERMINATED", "ACTIVE"))
        expected = {"QUALIFICATION_INVALIDATED", "QUALIFICATION_REQUEST_INVALIDATED",
                    "EQUIPMENT_POLICY_INVALIDATED", "LEAVE_TERMINATED"}
        self.assertCountEqual(Notification.objects.filter(recipient=self.member).values_list(
            "event_type", flat=True), expected)
        logs = AuditLog.objects.filter(result="SUCCESS", occurred_at=ended.ended_at, actor=self.member)
        self.assertCountEqual(logs.values_list("action", flat=True), expected | {"LAB_MEMBER_LEFT"})
        self.assertNotIn("private", str(list(logs.values("before_data", "after_data"))))
        with self.assertRaises(ResourceNotFound):
            workflow.exit_lab(**self.governance_args(self.owner_ctx))
        self.assertEqual(Notification.objects.count(), 4)

    def test_workflow_disabled_target_removal_and_wrong_actor(self):
        with self.assertRaises(AccessDenied):
            workflow.remove_lab_member(**self.governance_args(self.owner_ctx))
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        row = workflow.remove_lab_member(**self.governance_args(self.leader_ctx))
        self.assertEqual(row.end_reason, "REMOVED")
        self.assertEqual(Notification.objects.get(recipient=self.member).event_type, "MEMBER_REMOVED")
        self.assertTrue(AuditLog.objects.filter(action="LAB_MEMBER_REMOVED", result="SUCCESS",
                                                actor=self.leader, target_id=row.pk).exists())

    def test_workflow_occupation_refusal_keeps_three_due_events_only_once(self):
        usage = self.occupy()
        past = timezone.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=5)
        grant = self.grant(usage.equipment.category, expires_at=past)
        leave = self.pending_leave(past)
        booking = self.booking(usage.equipment, past)
        for _ in range(2):
            with self.assertRaises(StateConflict):
                workflow.exit_lab(**self.governance_args(self.owner_ctx))
        for row in (grant, leave, booking, self.target):
            row.refresh_from_db()
        self.assertEqual((grant.status, leave.status, booking.status), ("EXPIRED",) * 3)
        self.assertEqual(self.target.status, "ACTIVE")
        self.assertTrue(ActiveUsage.objects.filter(pk=usage.pk).exists())
        self.assertFalse(booking.slots.exists())
        expected = {"LEAVE_EXPIRED", "QUALIFICATION_EXPIRED", "RESERVATION_EXPIRED"}
        self.assertCountEqual(AuditLog.objects.filter(result="SUCCESS", actor_role="SYSTEM")
                              .values_list("action", flat=True), expected)
        self.assertCountEqual(Notification.objects.values_list("event_type", flat=True), expected)
        self.assertEqual(AuditLog.objects.filter(result="DENIED", action="LAB_MEMBER_LEFT").count(), 2)

    def test_workflow_rechecks_idle_session_after_new_due_fact(self):
        deadline = timezone.now() + timedelta(minutes=31)
        leave = self.pending_leave(deadline)
        original = Session.objects.get(pk=self.owner_ctx.session_key).session_data
        # Advance just the coordinator's post-pass clock. All writes use MySQL.
        with patch("workflows.governance_lifecycle.timezone") as clock:
            clock.now.return_value = deadline
            with self.assertRaises(AuthRequired):
                workflow.exit_lab(**self.governance_args(self.owner_ctx))
        self.assertEqual(clock.now.call_count, 2)
        self.target.refresh_from_db()
        leave.refresh_from_db()
        self.assertEqual((self.target.status, leave.status), ("ACTIVE", "EXPIRED"))
        self.assertEqual(Session.objects.get(pk=self.owner_ctx.session_key).session_data, original)
        self.assertEqual(AuditLog.objects.get(result="SUCCESS").action, "LEAVE_EXPIRED")
        self.assertEqual(Notification.objects.get().event_type, "LEAVE_EXPIRED")

    def test_workflow_exit_reservation_audit_rollback_and_success(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="category")
        grant = self.grant(category)
        device = Equipment.objects.create(category=category, name="device", lab=self.lab, asset_code="TOOL")
        start = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        booking = self.booking(device, start)
        success = governance_events.success
        reached_audit = []

        def refuse_cancellation(ctx, action, *args, **kwargs):
            if action == governance_events.Action.RESERVATION_CANCELLED:
                self.assertFalse(booking.slots.exists())
                reached_audit.append(booking.pk)
                raise ServiceUnavailable()
            return success(ctx, action, *args, **kwargs)

        with (patch.object(governance_events, "success", side_effect=refuse_cancellation),
              self.assertRaises(ServiceUnavailable)):
            workflow.exit_lab(**self.governance_args(self.owner_ctx))
        self.assertEqual(reached_audit, [booking.pk])
        for row in (self.target, booking, grant):
            row.refresh_from_db()
        self.assertEqual((self.target.status, booking.status, grant.status), ("ACTIVE", "APPROVED", "ACTIVE"))
        self.assertEqual(booking.slots.count(), 1)
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS").exists())
        self.assertFalse(Notification.objects.exists())

        workflow.exit_lab(**self.governance_args(self.owner_ctx))
        booking.refresh_from_db()
        grant.refresh_from_db()
        self.assertEqual((booking.status, booking.slots.count(), grant.status), ("CANCELLED", 0, "INVALIDATED"))
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_CANCELLED", result="SUCCESS",
                                                reason_code="MEMBER_EXIT", target_id=booking.pk).exists())

    def test_five_policy_kinds_follow_demotion_reappointment_and_dissolution(self):
        from workflows.equipment_policy import submit_policy_change

        args = self.governance_args(self.admin_ctx)
        workflow.appoint_lab_leader(**args)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Local")
        other = EquipmentCategory.objects.create(lab=self.lab, name="Other")
        device = Equipment.objects.create(lab=self.lab, category=category, name="Meter", asset_code="G1")
        changes = (
            ("CHANGE_CATEGORY_APPROVAL_MODE", category.pk, "MANUAL"),
            ("CHANGE_CATEGORY_QUALIFICATION", category.pk, False),
            ("CHANGE_CATEGORY_TRAINING", category.pk, "New training"),
            ("CHANGE_EQUIPMENT_CATEGORY", device.pk, other.pk),
            ("CHANGE_EQUIPMENT_MODEL", device.pk, "M2"),
        )

        def submit(ctx):
            return {submit_policy_change(request_ctx=ctx, lab_id=self.lab.pk, kind=kind,
                                         target_id=target, value=value, reason="governance").request.pk
                    for kind, target, value in changes}

        def check(ids, owner):
            self.assertEqual(EquipmentPolicyRequest.objects.filter(pk__in=ids, status="INVALIDATED").count(), 5)
            event = "EQUIPMENT_POLICY_INVALIDATED"
            logs = AuditLog.objects.filter(action=event, result="SUCCESS", actor=self.admin, lab=self.lab,
                                           target_id__in=ids, target_type="EQUIPMENT_POLICY_REQUEST",
                                           before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"})
            notices = Notification.objects.filter(event_type=event, lab=self.lab, target_id__in=ids)
            self.assertCountEqual(logs.values_list("target_id", flat=True), ids)
            self.assertCountEqual(notices.values_list("target_id", "recipient_id"), [(pk, owner.pk) for pk in ids])

        mine = submit(self.owner_ctx)
        theirs = submit(self.leader_ctx)
        workflow.dismiss_lab_leader(**args)
        check(mine, self.member)
        self.assertEqual(EquipmentPolicyRequest.objects.filter(pk__in=theirs, status="PENDING").count(), 5)
        workflow.appoint_lab_leader(**args)
        check(mine, self.member)
        workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        check(mine, self.member)
        check(theirs, self.leader)

    def test_workflow_governance_notice_rollback_and_success(self):
        args = self.governance_args(self.admin_ctx)
        delivery = "workflows.governance_events.notice.create_notifications"
        with patch(delivery, side_effect=ServiceUnavailable()), self.assertRaises(ServiceUnavailable):
            workflow.appoint_lab_leader(**args)
        self.target.refresh_from_db()
        self.assertEqual(self.target.role, "MEMBER")
        workflow.appoint_lab_leader(**args)
        policy = self.policy()
        with patch(delivery, side_effect=ServiceUnavailable()), self.assertRaises(ServiceUnavailable):
            workflow.dismiss_lab_leader(**args)
        self.target.refresh_from_db()
        policy.refresh_from_db()
        self.assertEqual((self.target.role, policy.status), ("LEADER", "PENDING"))
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS", action="LAB_LEADER_REMOVED").exists())
        self.assertEqual(Notification.objects.count(), 1)
        workflow.dismiss_lab_leader(**args)
        policy.refresh_from_db()
        self.target.refresh_from_db()
        self.assertEqual((self.target.role, policy.status), ("MEMBER", "INVALIDATED"))
        for kind in ("LAB_LEADER_APPOINTED", "LAB_LEADER_REMOVED"):
            self.assertEqual(Notification.objects.filter(event_type=kind, recipient=self.member).count(), 1)

    def test_archive_scope_time_occupation_and_no_partial_dissolution(self):
        args = dict(ctx=self.admin_ctx, lab_id=self.lab.pk)
        with self.assertRaises(AccessDenied), business_transaction():
            service.archive_lab_memberships(**(args | {"ctx": self.leader_ctx}))
        with self.assertRaisesRegex(RuntimeError, "outer rollback"), business_transaction():
            lab, members = service.archive_lab_memberships(**args)
            self.assertEqual(lab.status, "ARCHIVED")
            self.assertEqual({m.pk for m in members}, {self.target.pk, self.origin.pk})
            for m in members:
                self.assertEqual((m.status, m.active_marker, m.end_reason, m.ended_at),
                                 ("ENDED", None, "LAB_DISSOLVED", lab.archived_at))
            self.assertEqual(require_lab_member(self.member.pk, self.other.pk).pk, self.away.pk)
            raise RuntimeError("outer rollback")
        self.occupy()
        with self.assertRaises(StateConflict):
            workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.status, "ACTIVE")

    def test_workflow_dissolution_notification_failure_rolls_back_revocations(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="local")
        grant = self.grant(category)
        policy = self.policy()
        leave = self.pending_leave(timezone.now() + timedelta(days=1))
        applicant = User.objects.create_user(username="joining")
        join = LabJoinRequest.objects.create(applicant=applicant, lab=self.lab)
        device = Equipment.objects.create(lab=self.lab, category=category, asset_code="A", name="A",
                                          booking_open=True)
        reports = []
        for status, equipment_status in (("REPORTED", "SUSPECTED_FAULT"), ("CONFIRMED", "FAULTED")):
            faulty = Equipment.objects.create(lab=self.lab, category=category, asset_code=status, name=status,
                                              booking_open=False, status=equipment_status)
            report = FaultReport.objects.create(equipment=faulty, reporter=self.target, status=status,
                                                description="private", occurrence_stage="OTHER")
            ActiveFault.objects.create(equipment=faulty, fault=report)
            reports.append((report, status))
        with (patch("workflows.governance_events.notice.notify_lab_dissolved", side_effect=ServiceUnavailable()),
              self.assertRaises(ServiceUnavailable)):
            workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        for row in (grant, self.target, self.lab, join, policy, leave):
            row.refresh_from_db()
        self.assertEqual((grant.status, self.target.status, self.lab.status), ("ACTIVE",) * 3)
        self.assertEqual((join.status, policy.status, leave.status), ("PENDING",) * 3)
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS").exists())

        for report, status in reports:
            report.refresh_from_db()
            self.assertEqual(report.status, status)
            self.assertTrue(ActiveFault.objects.filter(fault=report).exists())
        device.refresh_from_db()
        self.assertTrue(device.booking_open)
        workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        for row in (join, self.lab, device, self.away):
            row.refresh_from_db()
        self.assertEqual((join.status, self.lab.status, self.away.status), ("INVALIDATED", "ARCHIVED", "ACTIVE"))
        self.assertFalse(device.booking_open)
        logs = AuditLog.objects.filter(action="FAULT_CLOSED", result="SUCCESS")
        self.assertEqual(logs.count(), 2)
        for report, status in reports:
            report.refresh_from_db()
            self.assertEqual((report.status, report.closed_by_id, report.closed_at),
                             ("LAB_CLOSED", self.admin.pk, self.lab.archived_at))
            self.assertFalse(ActiveFault.objects.filter(fault=report).exists())
            log = logs.get(target_id=report.pk, target_type="FAULT_REPORT", lab_id=self.lab.pk)
            self.assertEqual((log.reason_code, log.before_data, log.after_data),
                             ("LAB_DISSOLVED", {"status": status}, {"status": "LAB_CLOSED"}))
        self.assertEqual(Notification.objects.get(event_type="LAB_JOIN_INVALIDATED").recipient_id, applicant.pk)
        self.assertEqual(set(Notification.objects.filter(event_type="LAB_DISSOLVED")
                             .values_list("recipient_id", flat=True)), {self.member.pk, self.leader.pk})

    def test_dissolve_page_fault_audit_failure_restores_booking_and_retry_is_explicit(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="Local devices")
        device = Equipment.objects.create(lab=self.lab, category=category, asset_code="D1", name="D1",
                                          status="SUSPECTED_FAULT", booking_open=False)
        report = FaultReport.objects.create(equipment=device, reporter=self.target, description="private",
                                            occurrence_stage="BEFORE")
        ActiveFault.objects.create(equipment=device, fault=report)
        start = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        booking = self.booking(device, start)
        self.client.cookies[settings.SESSION_COOKIE_NAME] = self.admin_ctx.session_key
        url = reverse("org:dissolve_lab", args=[self.lab.pk])
        with patch("fault.services.record_event", return_value=None) as write:
            self.assertEqual(self.client.post(url, {"confirm": "on"}).status_code, 503)
        write.assert_called_once()
        for row in (report, booking, self.lab, self.target):
            row.refresh_from_db()
        self.assertEqual((report.status, booking.status, self.lab.status, self.target.status),
                         ("REPORTED", "APPROVED", "ACTIVE", "ACTIVE"))
        self.assertTrue(ActiveFault.objects.filter(fault=report).exists())
        self.assertEqual(booking.slots.count(), 1)
        self.assertFalse(AuditLog.objects.filter(result="SUCCESS").exists())
        self.assertFalse(Notification.objects.exists())

        self.assertRedirects(self.client.post(url, {"confirm": "on"}), reverse("org:governance_labs"),
                             fetch_redirect_response=False)
        booking.refresh_from_db()
        self.assertEqual((booking.status, booking.cancel_reason, booking.slots.count()),
                         ("CANCELLED", "LAB_DISSOLVED", 0))
        self.assertEqual(self.client.post(url, {"confirm": "on"}).status_code, 404)
        self.assertEqual(AuditLog.objects.filter(action="FAULT_CLOSED", result="SUCCESS").count(), 1)
        self.assertEqual(Notification.objects.filter(event_type="RESERVATION_CANCELLED",
                                                      recipient=self.member).count(), 1)

    def test_open_fault_without_marker_blocks_dissolution(self):
        category = EquipmentCategory.objects.create(lab=self.lab, name="local")
        device = Equipment.objects.create(lab=self.lab, category=category, asset_code="A", name="A")
        report = FaultReport.objects.create(equipment=device, reporter=self.target, description="test",
                                            occurrence_stage="OTHER")
        with self.assertRaises(ServiceUnavailable):
            workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        # A stale marker must block even when the report is already closed.
        FaultReport.objects.filter(pk=report.pk).update(status="DISMISSED", closed_at=timezone.now())
        ActiveFault.objects.create(equipment=device, fault=report)
        with self.assertRaises(ServiceUnavailable):
            workflow.dissolve_lab(request_ctx=self.admin_ctx, lab_id=self.lab.pk, confirmed=True)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.status, "ACTIVE")
        self.assertFalse(Notification.objects.exists())

    def test_handover_uses_existing_memberships_and_locked_login_is_effective(self):
        User.objects.filter(pk=self.member.pk).update(locked_until=timezone.now() + timedelta(minutes=10))
        promoted = self.apply(service.appoint_lab_leader, self.admin_ctx)
        self.assertEqual((promoted.pk, promoted.role), (self.target.pk, "LEADER"))
        self.assertEqual(self.counts(), (2, 2))
        with self.assertRaises(StateConflict):
            self.apply(service.appoint_lab_leader, self.admin_ctx)
        dismissed = self.apply(service.dismiss_lab_leader, self.admin_ctx, self.origin)
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual((dismissed.pk, dismissed.role, dismissed.status, dismissed.active_marker),
                         (self.origin.pk, "MEMBER", "ACTIVE", 1))
        self.assertEqual(dismissed.joined_at, self.origin.joined_at)
        self.assertIsNone(dismissed.ended_at)
        with self.assertRaises(AccessDenied):
            require_lab_leader(self.leader.pk, self.lab.pk)
        self.assertEqual(require_lab_leader(self.member.pk, self.lab.pk).pk, self.target.pk)
        self.assertEqual(LabMembership.objects.count(), 3)
        with self.assertRaises(StateConflict):
            self.apply(service.dismiss_lab_leader, self.admin_ctx, self.origin)

    def test_single_effective_leader_refusal_rolls_back_savepoint(self):
        for disabled_peer in (False, True):
            if disabled_peer:
                LabMembership.objects.filter(pk=self.target.pk).update(role="LEADER")
                User.objects.filter(pk=self.member.pk).update(is_active=False)
            with business_transaction():
                with self.assertRaises(StateConflict):
                    service.dismiss_lab_leader(**self.args(self.admin_ctx, self.origin))
                self.assertEqual(self.counts(), (2 if disabled_peer else 1, 1))
            self.origin.refresh_from_db()
            self.assertEqual(self.origin.role, "LEADER")
        targets = queries.list_leader_targets(ctx=self.admin_ctx, lab_id=self.lab.pk)
        self.assertEqual([row["id"] for row in targets], [self.target.pk])
        self.apply(service.dismiss_lab_leader, self.admin_ctx)
        self.assertEqual(self.counts(), (1, 1))
        with self.assertRaises(StateConflict):
            self.apply(service.dismiss_lab_leader, self.admin_ctx)
        User.objects.filter(pk=self.member.pk).update(is_active=True)
        with self.assertRaises(AccessDenied):
            require_lab_leader(self.member.pk, self.lab.pk)

    def test_disabled_only_leader_stays_formal_until_replacement(self):
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        with self.assertRaises(StateConflict):
            self.apply(service.dismiss_lab_leader, self.admin_ctx, self.origin)
        self.assertEqual(self.counts(), (1, 0))
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        self.apply(service.dismiss_lab_leader, self.admin_ctx, self.origin)
        self.assertEqual(self.counts(), (1, 1))

    def test_recover_after_emergency_disable_without_external_join(self):
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        self.assertEqual(self.counts(), (1, 0))
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        self.assertEqual(self.counts(), (2, 1))
        self.assertEqual(LabMembership.objects.filter(lab=self.lab).count(), 2)
        with self.assertRaises(StateConflict):
            self.apply(service.dismiss_lab_leader, self.admin_ctx)

    def test_wrong_actor_scope_disabled_and_invalid_admin_membership(self):
        for actor in (self.leader_ctx, self.owner_ctx):
            with self.assertRaises(AccessDenied):
                self.apply(service.appoint_lab_leader, actor)
            with self.assertRaises(AccessDenied):
                self.apply(service.dismiss_lab_leader, actor, self.origin)
        with self.assertRaises(ResourceNotFound):
            self.apply(service.appoint_lab_leader, self.admin_ctx, self.away)
        invalid = LabMembership.objects.create(user=self.admin, lab=self.lab)
        with self.assertRaises(ResourceNotFound):
            self.apply(service.appoint_lab_leader, self.admin_ctx, invalid)
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        with self.assertRaises(ResourceNotFound):
            self.apply(service.appoint_lab_leader, self.admin_ctx)
        with self.assertRaises(AuthRequired):
            self.apply(service.exit_lab, self.owner_ctx)
        roster = queries.list_current_members(ctx=self.leader_ctx, lab_id=self.lab.pk)
        self.assertIn(self.target.pk, {row["id"] for row in roster})
        self.assertNotIn(invalid.pk, {row["id"] for row in roster})
        with self.assertRaises(ResourceNotFound):
            self.apply(service.remove_lab_member, self.leader_ctx, invalid)
        self.apply(service.remove_lab_member, self.leader_ctx)
        User.objects.filter(pk=self.member.pk).update(is_active=True, session_version=10)
        with self.assertRaises(ResourceNotFound):
            require_lab_member(self.member.pk, self.lab.pk)
        with self.assertRaises(AuthRequired):
            queries.list_my_membership_history(ctx=self.owner_ctx)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", name="Retained")
        self.member.refresh_from_db()  # QuerySet.update left the fixture with the old session version.
        history = queries.list_my_membership_history(ctx=self.session(self.member))
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]["lab__name"], history[0]["end_reason"]), ("Retained", "REMOVED"))
        User.objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(AuthRequired):
            self.apply(service.dismiss_lab_leader, self.admin_ctx, self.origin)

    def test_dismissal_preserves_usage_qualification_booking_and_leave(self):
        marker = self.occupy()
        now = timezone.now()
        category = marker.equipment.category
        qualification = Qualification.objects.create(
            membership=self.target, category=category, granted_by=self.leader, trainer="trainer",
            training_date=now.date(), training_evidence="test", training_version=1,
            category_name_snapshot=category.name, lab_name_snapshot=self.lab.name,
        )
        end = now + timedelta(days=2)
        leave = LeaveRequest.objects.create(
            membership=self.target, start_at=now + timedelta(days=1), end_at=end, effective_end_at=end,
            status="APPROVED", approval_method="MANUAL", reason="test", lab_name_snapshot=self.lab.name,
        )
        records = [marker, marker.usage, marker.usage.reservation, qualification, leave]
        before = [type(obj).objects.values().get(pk=obj.pk) for obj in records]
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        self.apply(service.dismiss_lab_leader, self.admin_ctx)
        self.assertEqual(before, [type(obj).objects.values().get(pk=obj.pk) for obj in records])
        self.assertEqual(require_lab_member(self.member.pk, self.lab.pk).pk, self.target.pk)

    def test_actual_occupation_blocks_both_end_paths_only_locally(self):
        marker = self.occupy()
        with self.assertRaises(StateConflict):
            self.apply(service.exit_lab, self.owner_ctx)
        with self.assertRaises(StateConflict):
            self.apply(service.remove_lab_member, self.leader_ctx)
        with business_transaction():
            service.exit_lab(ctx=self.owner_ctx, lab_id=self.other.pk, membership_id=self.away.pk)
        self.assertEqual(require_lab_member(self.member.pk, self.lab.pk).pk, self.target.pk)
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        with self.assertRaises(StateConflict):
            self.apply(service.remove_lab_member, self.leader_ctx)
        self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
        self.target.refresh_from_db()
        self.assertEqual(self.target.status, "ACTIVE")

    def test_exit_rejoin_and_history_isolation(self):
        before = timezone.now()
        ended = self.apply(service.exit_lab, self.owner_ctx)
        self.assertEqual((ended.status, ended.active_marker, ended.joined_at, ended.end_reason),
                         ("ENDED", None, self.target.joined_at, "LEFT"))
        self.assertLessEqual(before, ended.ended_at)
        self.assertLessEqual(ended.ended_at, timezone.now())
        with self.assertRaises(ResourceNotFound):
            queries.get_my_current_membership(ctx=self.owner_ctx, lab_id=self.lab.pk)
        self.assertEqual(queries.list_my_membership_history(ctx=self.owner_ctx), [
            dict(id=ended.pk, lab_id=self.lab.pk, lab__name=self.lab.name, joined_at=ended.joined_at,
                 ended_at=ended.ended_at, end_reason="LEFT"),
        ])
        self.assertEqual(queries.list_my_membership_history(ctx=self.leader_ctx), [])
        self.assertEqual(require_lab_member(self.member.pk, self.other.pk).pk, self.away.pk)
        request = join_workflow.submit_lab_join_request(request_ctx=self.owner_ctx, lab_id=self.lab.pk)
        approved = join_workflow.approve_lab_join_request(
            request_ctx=self.leader_ctx, lab_id=self.lab.pk, request_id=request.pk,
        )
        fresh = queries.get_my_current_membership(ctx=self.owner_ctx, lab_id=self.lab.pk)
        self.assertEqual(fresh["id"], approved.created_membership_id)
        self.assertNotEqual(fresh["id"], ended.pk)
        self.assertEqual(fresh["role"], "MEMBER")
        for operation, ctx in ((service.exit_lab, self.owner_ctx), (service.remove_lab_member, self.leader_ctx),
                               (service.appoint_lab_leader, self.admin_ctx)):
            with self.assertRaises(ResourceNotFound):
                self.apply(operation, ctx, ended)
        self.assertEqual(require_lab_member(self.member.pk, self.lab.pk).pk, fresh["id"])

    def test_removal_and_leadership_boundaries(self):
        with self.assertRaises(ResourceNotFound):
            self.apply(service.exit_lab, self.leader_ctx)
        with self.assertRaises(AccessDenied):
            self.apply(service.remove_lab_member, self.owner_ctx)
        with self.assertRaises(AccessDenied):
            self.apply(service.remove_lab_member, self.admin_ctx)
        with self.assertRaises(ResourceNotFound):
            self.apply(service.remove_lab_member, self.leader_ctx, self.away)
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        with self.assertRaises(StateConflict):
            self.apply(service.exit_lab, self.owner_ctx)
        with self.assertRaises(StateConflict):
            self.apply(service.remove_lab_member, self.leader_ctx)
        self.apply(service.dismiss_lab_leader, self.admin_ctx)
        ended = self.apply(service.remove_lab_member, self.leader_ctx)
        self.assertEqual((ended.status, ended.end_reason, ended.active_marker), ("ENDED", "REMOVED", None))
        self.assertEqual(require_lab_member(self.member.pk, self.other.pk).pk, self.away.pk)
        with self.assertRaises(ResourceNotFound):
            require_lab_member(self.member.pk, self.lab.pk)

    def test_read_permissions_projections_and_archive(self):
        with CaptureQueriesContext(connection) as sql:
            candidates = queries.list_leader_targets(ctx=self.admin_ctx, lab_id=self.lab.pk)
            roster = queries.list_current_members(ctx=self.leader_ctx, lab_id=self.lab.pk)
        self.assertFalse(any(q["sql"].split()[0].upper() in {"INSERT", "UPDATE", "DELETE"} for q in sql))
        self.assertEqual(candidates, [dict(id=self.target.pk, user__username="member", role="MEMBER")])
        self.assertEqual({row["id"] for row in roster}, {self.origin.pk, self.target.pk})
        with self.assertRaises(AccessDenied):
            queries.list_leader_targets(ctx=self.leader_ctx, lab_id=self.lab.pk)
        for ctx in (self.owner_ctx, self.admin_ctx):
            with self.assertRaises(AccessDenied):
                queries.list_current_members(ctx=ctx, lab_id=self.lab.pk)
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        self.assertEqual(len(queries.list_leader_targets(ctx=self.admin_ctx, lab_id=self.lab.pk)), 2)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED")
        with self.assertRaises(ResourceNotFound):
            queries.list_current_members(ctx=self.leader_ctx, lab_id=self.lab.pk)
        with self.assertRaises(ResourceNotFound):
            queries.list_leader_targets(ctx=self.admin_ctx, lab_id=self.lab.pk)
        with self.assertRaises(ResourceNotFound):
            self.apply(service.dismiss_lab_leader, self.admin_ctx)

    def test_transaction_guard_session_revocation_and_outer_rollback(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            service.exit_lab(**self.args(self.owner_ctx))
        with self.assertRaisesRegex(RuntimeError, "downstream"), business_transaction():
            service.remove_lab_member(**self.args(self.leader_ctx))
            raise RuntimeError("downstream")
        self.assertEqual(require_lab_member(self.member.pk, self.lab.pk).pk, self.target.pk)
        with self.assertRaisesRegex(RuntimeError, "downstream"), business_transaction():
            service.appoint_lab_leader(**self.args(self.admin_ctx))
            raise RuntimeError("downstream")
        self.assertEqual(self.counts(), (1, 1))
        User.objects.filter(pk=self.admin.pk).update(session_version=self.admin.session_version + 1)
        with self.assertRaises(AuthRequired):
            self.apply(service.appoint_lab_leader, self.admin_ctx)

    def test_concurrent_dismissals_cannot_remove_both_leaders(self):
        self.apply(service.appoint_lab_leader, self.admin_ctx)
        barrier = Barrier(2, timeout=10)

        def dismiss(target):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    identity = cursor.fetchone()[0]
                barrier.wait()
                try:
                    self.apply(service.dismiss_lab_leader, self.admin_ctx, target)
                except StateConflict:
                    return identity, "refused"
                return identity, "changed"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(dismiss, row) for row in (self.origin, self.target)]
            first, second = [job.result(timeout=30) for job in jobs]
        self.assertNotEqual(first[0], second[0])
        self.assertCountEqual((first[1], second[1]), ["changed", "refused"])
        self.assertEqual(self.counts(), (1, 1))

    def test_waiting_removal_rechecks_actor_role_and_account(self):
        def waiting_removal():
            def signal(execute, sql, params, many, context):
                if SystemWriteLock._meta.db_table in sql and "FOR UPDATE" in sql.upper():
                    waiting.set()
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(signal):
                    self.apply(service.remove_lab_member, self.leader_ctx)
            finally:
                connections.close_all()

        self.apply(service.appoint_lab_leader, self.admin_ctx)
        # A separate ordinary target lets us revoke the acting leader while the request waits.
        alternate = User.objects.create_user(username="alternate")
        self.target = LabMembership.objects.create(lab=self.lab, user=alternate)
        with ThreadPoolExecutor(max_workers=1) as pool:
            for error in (AccessDenied, AuthRequired):
                waiting = Event()
                with business_transaction():
                    if error is AccessDenied:
                        service.dismiss_lab_leader(**self.args(self.admin_ctx, self.origin))
                    else:
                        lock_users(user_ids=[self.leader.pk])
                        User.objects.filter(pk=self.leader.pk).update(is_active=False)
                    job = pool.submit(waiting_removal)
                    self.assertTrue(waiting.wait(10))
                with self.assertRaises(error):
                    job.result(timeout=20)
        self.target.refresh_from_db()
        self.assertEqual(self.target.status, "ACTIVE")
