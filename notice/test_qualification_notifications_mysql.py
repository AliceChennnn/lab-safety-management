from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import system_context
from common.enums import ActorRole, Scope
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from tests.mysql import BusinessMySQLTestCase

from .events import EVENTS
from .models import Notification
from .targets import resolve_notification_target
from .services import NotificationContractError, NotificationEventConflict, create_notifications


class _QualificationNoticeCase(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(QualificationRequest, Qualification, Notification, AuditLog)
        self.users = [User.objects.create_user(username=name)
                      for name in ("applicant", "reviewer", "member", "outside")]
        self.applicant, self.reviewer, self.member, self.outside = self.users
        self.lab = Lab.objects.create(name="Materials", created_by=self.reviewer)
        self.foreign = Lab.objects.create(name="Optics", created_by=self.outside)
        self.owner = LabMembership.objects.create(user=self.applicant, lab=self.lab, role="LEADER")
        LabMembership.objects.create(user=self.reviewer, lab=self.lab, role="LEADER")
        self.local = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.remote = LabMembership.objects.create(user=self.outside, lab=self.foreign, role="LEADER")
        category = EquipmentCategory.objects.create(lab=self.lab, name="Category")
        self.other_category = EquipmentCategory.objects.create(lab=self.foreign, name="Other")
        self.ctx = system_context(now=timezone.now(), scope=Scope.LAB, lab_id=self.lab.pk,
                                  event_key="maintenance")
        training = dict(category=category, trainer="Trainer", training_date=timezone.localdate(),
                        training_evidence="Evidence")
        self.request = QualificationRequest.objects.create(
            requested_by=self.applicant, beneficiary_membership=self.owner,
            expected_training_version=1, **training,
        )
        self.grant = Qualification.objects.create(
            membership=self.local, granted_by=self.reviewer, training_version=1,
            category_name_snapshot=category.name, lab_name_snapshot=self.lab.name, **training,
        )

    @contextmanager
    def locked(self):
        with business_transaction():
            lock_users(user_ids=[user.pk for user in self.users])
            yield

    def send(self, action, *users, **changes):
        grant = action in ("granted", "expired", "invalidated", "revoked")
        target = "qualification" if grant else "qualification_request"
        pk = changes.get("target_id", self.grant.pk if grant else self.request.pk)
        version = 1 if action in ("submitted", "granted") else 2
        purpose = action.removeprefix("request_")
        params = dict(event_type=f"QUALIFICATION_{action.upper()}", target_type=target.upper(),
                      target_id=pk, event_key=f"{target}:{pk}:{version}:{purpose}", ctx=self.ctx, data={})
        return create_notifications(recipient_ids=[u.pk for u in users], **(params | changes))

    def leader_event(self, key):
        self.ctx = replace(self.ctx, actor_role=ActorRole.LEADER, actor_id=self.reviewer.pk, event_key=key)

    def assert_bound(self, action):
        for users in ((), (self.outside,), (self.member, self.reviewer)):
            with self.assertRaises(NotificationContractError):
                self.send(action, *users)
        for changes in ({"target_id": 2**62}, {"ctx": replace(self.ctx, lab_id=self.foreign.pk)},
                        {"event_key": "qualification:1:1:granted"}, {"data": {"reason": "private"}}):
            with self.assertRaises(NotificationContractError):
                self.send(action, self.member, **changes)
        row, = self.send(action, self.member)
        self.assertIsNone(resolve_notification_target(account=self.member, notification_id=row.pk))
        Notification.objects.filter(pk=row.pk).update(read_at=self.ctx.now)
        original = Notification.objects.values().get(pk=row.pk)
        later = replace(self.ctx, now=self.ctx.now + timedelta(days=1))
        replay, = self.send(action, self.member, ctx=later)
        self.assertEqual(Notification.objects.values().get(pk=replay.pk), original)


class QualificationNoticeTests(_QualificationNoticeCase):
    def test_submission_includes_applicant_but_requires_effective_leaders(self):
        with self.locked():
            for user in (self.member, self.outside):
                with self.assertRaises(NotificationContractError):
                    self.send("submitted", self.applicant, user)
            self.assertFalse(Notification.objects.exists())
            rows = self.send("submitted", self.applicant, self.reviewer, self.applicant)
            self.assertEqual([r.recipient_id for r in rows], [self.applicant.pk, self.reviewer.pk])

    def test_review_results_only_go_to_actual_applicant(self):
        with self.locked():
            for action in ("approved", "rejected"):
                with self.subTest(action=action):
                    QualificationRequest.objects.filter(pk=self.request.pk).update(status=action.upper())
                    with self.assertRaises(NotificationContractError):
                        self.send(action, self.reviewer)
                    row, = self.send(action, self.applicant)
                    self.assertEqual((row.target_id, row.recipient_id), (self.request.pk, self.applicant.pk))

    def test_request_must_belong_to_applicants_own_local_membership(self):
        with self.locked():
            requests = QualificationRequest.objects.filter(pk=self.request.pk)
            requests.update(beneficiary_membership=self.local)
            with self.assertRaises(NotificationContractError):
                self.send("submitted", self.reviewer)
            requests.update(beneficiary_membership=self.remote, requested_by=self.outside)
            with self.assertRaises(NotificationContractError):
                self.send("submitted", self.reviewer)
            requests.update(beneficiary_membership=self.owner, requested_by=self.applicant,
                            category=self.other_category)
            with self.assertRaises(NotificationContractError):
                self.send("submitted", self.reviewer)

    def test_grant_requires_actual_active_beneficiary_and_local_category(self):
        with self.locked():
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.reviewer)
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member, self.reviewer)
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member)
            User.objects.filter(pk=self.member.pk).update(is_active=True)
            Qualification.objects.filter(pk=self.grant.pk).update(category=self.other_category)
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member)
            self.assertFalse(Notification.objects.exists())

    def test_rejoin_does_not_reactivate_grant_membership(self):
        with self.locked():
            LabMembership.objects.filter(pk=self.local.pk).update(
                status="ENDED", active_marker=None, ended_at=self.ctx.now,
            )
            LabMembership.objects.create(user=self.member, lab=self.lab)
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member)

    def test_wrong_target_scope_and_state(self):
        with self.locked():
            for action, recipient in (("submitted", self.reviewer), ("granted", self.member)):
                for changes in ({"target_id": 2**62}, {"target_type": "EQUIPMENT_POLICY_REQUEST"},
                                {"ctx": replace(self.ctx, lab_id=self.foreign.pk)}):
                    with self.subTest(action=action, changes=changes), self.assertRaises(NotificationContractError):
                        self.send(action, recipient, **changes)
            for action in ("approved", "rejected"):
                with self.assertRaises(NotificationContractError):
                    self.send(action, self.applicant)
            Qualification.objects.filter(pk=self.grant.pk).update(status="EXPIRED", active_marker=None)
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member)
            self.assertFalse(Notification.objects.exists())

    def test_key_binding_even_for_empty_batches(self):
        with self.locked():
            for action, target, version in (
                ("submitted", self.request, 1), ("approved", self.request, 2),
                ("rejected", self.request, 2), ("granted", self.grant, 1),
            ):
                name = "qualification" if target == self.grant else "qualification_request"
                for key in (f"other:{target.pk}:{version}:{action}",
                            f"{name}:{target.pk + 1}:{version}:{action}",
                            f"{name}:{target.pk}:3:{action}", f"{name}:{target.pk}:{version}:other"):
                    with self.subTest(key=key), self.assertRaises(NotificationContractError):
                        self.send(action, event_key=key)

    def test_replay_preserves_read_history_and_rechecks_new_recipients(self):
        with self.locked():
            row, = self.send("submitted", self.applicant)
            Notification.objects.filter(pk=row.pk).update(read_at=self.ctx.now)
            before = Notification.objects.values().get(pk=row.pk)
            LabMembership.objects.filter(pk=self.owner.pk).update(role="MEMBER")
            self.ctx = replace(self.ctx, now=self.ctx.now + timedelta(minutes=1))
            rows = self.send("submitted", self.applicant, self.reviewer)
            self.assertEqual([r.recipient_id for r in rows], [self.applicant.pk, self.reviewer.pk])
            QualificationRequest.objects.filter(pk=self.request.pk).update(status="REJECTED")
            LabMembership.objects.filter(pk=self.local.pk).update(role="LEADER")
            with self.assertRaises(NotificationContractError):
                self.send("submitted", self.applicant, self.member)
            with self.assertRaises(NotificationEventConflict):
                self.send("submitted", self.applicant, ctx=replace(self.ctx, lab_id=self.foreign.pk))
            replay, = self.send("submitted", self.applicant)
            self.assertEqual(Notification.objects.values().get(pk=replay.pk), before)
            self.assertEqual(Notification.objects.count(), 2)

    def success_audit(self, action, reason=None):
        request = action == "request_invalidated"
        after = {"status": "EXPIRED" if action == "expired" else "INVALIDATED"}
        if reason:
            after["invalidated_reason"] = reason
        return AuditLog.objects.create(
            action=f"QUALIFICATION_{action.upper()}", result=Result.SUCCESS,
            actor_id=self.ctx.actor_id, actor_role=self.ctx.actor_role, scope=Scope.LAB, lab=self.lab,
            occurred_at=self.ctx.now, request_id=self.ctx.request_id,
            target_type="QUALIFICATION_REQUEST" if request else "QUALIFICATION",
            target_id=self.request.pk if request else self.grant.pk,
            before_data={"status": "PENDING" if request else "ACTIVE"}, after_data=after,
        )

    def end_membership(self, removed):
        self.ctx = replace(self.ctx, actor_role=ActorRole.LEADER if removed else ActorRole.MEMBER,
                           actor_id=self.reviewer.pk if removed else self.member.pk)
        LabMembership.objects.filter(pk=self.local.pk).update(
            status="ENDED", active_marker=None, ended_at=self.ctx.now,
            end_reason="REMOVED" if removed else "LEFT",
        )
        reason = "MEMBER_REMOVED" if removed else "MEMBER_EXIT"
        Qualification.objects.filter(pk=self.grant.pk).update(
            status="INVALIDATED", active_marker=None, invalidated_at=self.ctx.now, invalidated_reason=reason,
        )
        QualificationRequest.objects.filter(pk=self.request.pk).update(
            requested_by=self.member, beneficiary_membership=self.local, status="INVALIDATED",
        )
        return reason

    def test_removal_allows_disabled_original_subject(self):
        with self.locked():
            reason = self.end_membership(removed=True)
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            for action in ("invalidated", "request_invalidated"):
                self.success_audit(action, reason)
                self.assert_bound(action)

    def test_self_exit_requires_matching_actor_request_and_audit(self):
        with self.locked():
            reason = self.end_membership(removed=False)
            for action in ("invalidated", "request_invalidated"):
                with self.assertRaises(NotificationContractError):
                    self.send(action, self.member)
                audit = self.success_audit(action, reason)
                for changes in ({"actor_id": self.reviewer.pk}, {"reason_code": reason},
                                {"request_id": "other"}, {"before_data": {}}, {"after_data": {}}):
                    AuditLog.objects.filter(pk=audit.pk).update(**changes)
                    with self.assertRaises(NotificationContractError):
                        self.send(action, self.member)
                    audit.save()
                self.assert_bound(action)

    def test_invalidation_rejects_wrong_applicant_due_grant_and_foreign_leader(self):
        with self.locked():
            reason = self.end_membership(removed=True)
            self.ctx = replace(self.ctx, actor_id=self.outside.pk)
            self.success_audit("invalidated", reason)
            with self.assertRaises(NotificationContractError):
                self.send("invalidated", self.member)
            self.ctx = replace(self.ctx, actor_id=self.reviewer.pk)
            self.success_audit("invalidated", reason)
            self.success_audit("request_invalidated", reason)
            QualificationRequest.objects.filter(pk=self.request.pk).update(requested_by=self.applicant)
            Qualification.objects.filter(pk=self.grant.pk).update(
                valid_from=self.ctx.now - timedelta(days=1), expires_at=self.ctx.now,
            )
            with self.assertRaises(NotificationContractError):
                self.send("invalidated", self.member)
            for user in (self.member, self.applicant):
                with self.assertRaises(NotificationContractError):
                    self.send("request_invalidated", user)
            self.assertFalse(Notification.objects.exists())

    @contextmanager
    def dissolved_lab(self, role):
        admin = User.objects.create(username="archive-admin", account_type=User.AccountType.ADMIN)
        self.users.append(admin)
        self.ctx = replace(self.ctx, actor_role=ActorRole.PLATFORM_ADMIN, actor_id=admin.pk)
        with self.locked():
            Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=self.ctx.now)
            LabMembership.objects.filter(pk=self.local.pk).update(
                role=role, status="ENDED", active_marker=None, ended_at=self.ctx.now,
                end_reason="LAB_DISSOLVED",
            )
            Qualification.objects.filter(pk=self.grant.pk).update(
                status="INVALIDATED", active_marker=None, invalidated_at=self.ctx.now,
                invalidated_reason="LAB_DISSOLVED",
            )
            QualificationRequest.objects.filter(pk=self.request.pk).update(
                requested_by=self.member, beneficiary_membership=self.local, status="INVALIDATED",
            )
            yield admin

    def test_dissolution_notifies_disabled_former_leader(self):
        with self.dissolved_lab("LEADER"):
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            for action in ("invalidated", "request_invalidated"):
                self.success_audit(action, "LAB_DISSOLVED")
                self.assert_bound(action)

    def test_dissolution_requires_actual_admin_archive_membership_and_audit(self):
        with self.dissolved_lab("MEMBER") as admin:
            earlier = self.ctx.now - timedelta(seconds=1)
            for action in ("invalidated", "request_invalidated"):
                audit = self.success_audit(action, "LAB_DISSOLVED")
                for obj, changes in (
                    (admin, {"is_active": False}),
                    (admin, {"account_type": User.AccountType.BUSINESS}),
                    (self.lab, {"status": "ACTIVE"}),
                    (self.lab, {"archived_at": earlier}),
                    (self.local, {"end_reason": "REMOVED"}),
                    (self.local, {"ended_at": earlier}),
                    (audit, {"after_data": {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}}),
                ):
                    with self.subTest(action=action, changes=changes):
                        row = type(obj).objects.filter(pk=obj.pk)
                        original = row.values(*changes).get()
                        row.update(**changes)
                        with self.assertRaises(NotificationContractError):
                            self.send(action, self.member)
                        row.update(**original)
                self.assert_bound(action)

    def test_due_requires_system_and_original_expiry_time(self):
        with self.locked():
            due = self.ctx.now - timedelta(minutes=1)
            grant = Qualification.objects.filter(pk=self.grant.pk)
            grant.update(status="EXPIRED", active_marker=None, expires_at=due,
                         valid_from=due - timedelta(days=1), invalidated_reason="EXPIRED",
                         invalidated_at=self.ctx.now)
            self.success_audit("expired")
            with self.assertRaises(NotificationContractError):
                self.send("expired", self.member)
            grant.update(invalidated_at=due)
            with self.assertRaises(NotificationContractError):
                self.send("expired", self.member, ctx=replace(self.ctx, actor_role=ActorRole.LEADER,
                                                              actor_id=self.reviewer.pk))
            self.assert_bound("expired")

    def test_direct_revocation_requires_current_facts_and_exact_audit(self):
        with self.locked():
            self.leader_event(f"qualification:{self.grant.pk}:2:revoked")
            grants = Qualification.objects.filter(pk=self.grant.pk)
            grants.update(status="REVOKED", active_marker=None, invalidated_reason="REVOKED",
                          valid_from=self.ctx.now - timedelta(days=1), invalidated_at=self.ctx.now)
            with self.assertRaises(NotificationContractError):
                self.send("revoked", self.member)
            log = self.success_audit("revoked", "REVOKED")
            with self.assertRaises(NotificationContractError):
                self.send("revoked", self.member)
            log.after_data = {"status": "REVOKED", "invalidated_reason": "REVOKED"}
            log.save()
            grants.update(invalidated_reason="EXPIRED")
            with self.assertRaises(NotificationContractError):
                self.send("revoked", self.member)
            grants.update(invalidated_reason="REVOKED")
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            self.assert_bound("revoked")

    def test_new_grant_key_and_success_belong_to_new_row(self):
        with self.locked():
            old = self.grant.pk
            Qualification.objects.filter(pk=old).update(
                status="SUPERSEDED", active_marker=None, invalidated_reason="SUPERSEDED",
                invalidated_at=self.ctx.now,
            )
            self.grant.pk = None
            self.grant.granted_at = self.grant.valid_from = self.ctx.now
            self.grant.save(force_insert=True)
            self.leader_event(f"qualification:{self.grant.pk}:1:granted")
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member)
            AuditLog.objects.create(
                actor=self.reviewer, actor_role=ActorRole.LEADER, scope=Scope.LAB, lab=self.lab,
                occurred_at=self.ctx.now, request_id=self.ctx.request_id, action="QUALIFICATION_GRANTED",
                target_type="QUALIFICATION", target_id=self.grant.pk, result=Result.SUCCESS,
                after_data={"status": "ACTIVE"},
            )
            with self.assertRaises(NotificationContractError):
                self.send("granted", self.member, target_id=old)
            row, = self.send("granted", self.member)
            self.assertEqual(row.target_id, self.grant.pk)
            self.assertEqual(Notification.objects.count(), 1)

    def test_revocation_replays_only_matching_history(self):
        with self.locked():
            event = EVENTS["QUALIFICATION_REVOKED"]
            row = Notification.objects.create(
                recipient=self.member, lab=self.lab, event_type="QUALIFICATION_REVOKED",
                event_key=f"qualification:{self.grant.pk}:2:revoked",
                target_type="QUALIFICATION", target_id=self.grant.pk,
                title=event.title, content=event.content, created_at=self.ctx.now, read_at=self.ctx.now,
            )
            original = Notification.objects.values().get(pk=row.pk)
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            later = replace(self.ctx, now=self.ctx.now + timedelta(days=1))
            replay, = self.send("revoked", self.member, ctx=later)
            self.assertEqual(replay.pk, row.pk)
            with self.assertRaises(NotificationEventConflict):
                self.send("revoked", self.member, ctx=replace(later, lab_id=self.foreign.pk))
            with self.assertRaises(NotificationContractError):
                self.send("revoked", self.reviewer)
            self.assertEqual(list(Notification.objects.values()), [original])

    def test_self_exit_requires_enabled_business_actor(self):
        with self.locked():
            reason = self.end_membership(removed=False)
            for action in ("invalidated", "request_invalidated"):
                self.success_audit(action, reason)
            for enabled, account_type in ((False, User.AccountType.BUSINESS), (True, User.AccountType.ADMIN)):
                User.objects.filter(pk=self.member.pk).update(is_active=enabled, account_type=account_type)
                for action in ("invalidated", "request_invalidated"):
                    with self.subTest(action=action, enabled=enabled), self.assertRaises(NotificationContractError):
                        self.send(action, self.member)
            self.assertFalse(Notification.objects.exists())

    def test_self_exit_notifications_and_audits_roll_back_with_workflow(self):
        with self.assertRaisesRegex(RuntimeError, "abort workflow"), self.locked():
            reason = self.end_membership(removed=False)
            for action in ("invalidated", "request_invalidated"):
                self.success_audit(action, reason)
                self.send(action, self.member)
            self.assertEqual(Notification.objects.count(), 2)
            raise RuntimeError("abort workflow")
        self.grant.refresh_from_db()
        self.request.refresh_from_db()
        self.assertEqual((self.grant.status, self.request.status), ("ACTIVE", "PENDING"))
        self.assertFalse(AuditLog.objects.filter(request_id=self.ctx.request_id).exists())
        self.assertFalse(Notification.objects.exists())


class PolicyInvalidationNoticeTests(_QualificationNoticeCase):
    def test_policy_grant_requires_real_policy_and_audit(self):
        with self.locked():
            self.leader_event(f"qualification:{self.grant.pk}:2:invalidated")
            Qualification.objects.filter(pk=self.grant.pk).update(
                status="INVALIDATED", active_marker=None, invalidated_reason="POLICY_CHANGED",
                invalidated_at=self.ctx.now,
            )
            record_event(
                ctx=self.ctx, action=Action.QUALIFICATION_INVALIDATED, target_type="QUALIFICATION",
                target_id=self.grant.pk, result=Result.SUCCESS, before_data={"status": "ACTIVE"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
            )
            with self.assertRaises(NotificationContractError):
                self.send("invalidated", self.member)
            EquipmentCategory.objects.filter(pk=self.grant.category_id).update(training_version=2)
            self.assert_bound("invalidated")

    def test_policy_application_notifies_actual_applicant(self):
        with self.locked():
            self.leader_event(f"qualification_request:{self.request.pk}:2:invalidated")
            EquipmentCategory.objects.filter(pk=self.request.category_id).update(requires_qualification=False)
            QualificationRequest.objects.filter(pk=self.request.pk).update(
                status="INVALIDATED", invalidated_reason="POLICY_CHANGED",
            )
            with self.assertRaises(NotificationContractError):
                self.send("request_invalidated", self.applicant)
            record_event(
                ctx=self.ctx, action=Action.QUALIFICATION_REQUEST_INVALIDATED, target_type="QUALIFICATION_REQUEST",
                target_id=self.request.pk, result=Result.SUCCESS, before_data={"status": "PENDING"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "POLICY_CHANGED"},
            )
            with self.assertRaises(NotificationContractError):
                self.send("request_invalidated", self.member)
            row, = self.send("request_invalidated", self.applicant)
            self.assertEqual(row.target_id, self.request.pk)
