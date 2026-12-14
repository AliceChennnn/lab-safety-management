from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import system_context
from common.enums import Scope
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory, EquipmentPolicyRequest
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Notification
from .services import (
    NotificationContractError,
    NotificationEventConflict,
    create_notification,
    create_notifications,
)


class EquipmentNoticeTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(EquipmentPolicyRequest, Notification)
        self.applicant, self.reviewer, self.other, self.member, self.outside = [
            User.objects.create_user(username=name)
            for name in ("applicant", "reviewer", "other", "member", "outside")
        ]
        self.lab = Lab.objects.create(name="Materials", created_by=self.applicant)
        self.foreign = Lab.objects.create(name="Optics", created_by=self.outside)
        for user in (self.applicant, self.reviewer, self.other, self.outside):
            LabMembership.objects.create(
                user=user, lab=self.foreign if user == self.outside else self.lab,
                role=LabMembership.Role.LEADER,
            )
        LabMembership.objects.create(user=self.member, lab=self.lab)
        self.ctx = system_context(
            now=timezone.now(), scope=Scope.LAB, lab_id=self.lab.pk, event_key="maintenance",
        )
        self.request = EquipmentPolicyRequest.objects.create(
            lab=self.lab, requested_by=self.applicant,
            request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY,
            proposed_changes={"name": "private-name"}, reason="private-reason",
        )

    @contextmanager
    def locked(self):
        with business_transaction():
            lock_users(user_ids=[self.applicant.pk, self.reviewer.pk, self.other.pk,
                                 self.member.pk, self.outside.pk])
            yield

    def params(self, action="submitted", pk=None):
        pk = self.request.pk if pk is None else pk
        version = 1 if action == "submitted" else 2
        return dict(
            event_type=f"EQUIPMENT_POLICY_{action.upper()}",
            event_key=f"equipment_policy_request:{pk}:{version}:{action}",
            target_type="EQUIPMENT_POLICY_REQUEST", target_id=pk, ctx=self.ctx, data={},
        )

    def send(self, user, action="submitted", **changes):
        return create_notification(recipient_id=user.pk, **(self.params(action) | changes))

    def test_results_bind_applicant_even_after_loss_of_access(self):
        category = EquipmentCategory.objects.create(
            lab=self.lab, name="private-name", requires_qualification=False,
        )
        reviewed = dict(reviewed_by=self.reviewer, reviewed_at=self.ctx.now)
        with self.locked():
            for action, fields in (
                ("approved", reviewed | {"target_id": category.pk}),
                ("rejected", reviewed | {"review_reason": "private-review"}),
                ("invalidated", {}),
            ):
                with self.subTest(action=action):
                    request = EquipmentPolicyRequest.objects.create(
                        lab=self.lab, requested_by=self.applicant,
                        request_type=self.request.request_type, target_type=self.request.target_type,
                        proposed_changes=self.request.proposed_changes, reason=self.request.reason,
                        status=action.upper(), **fields,
                    )
                    membership = LabMembership.objects.filter(user=self.applicant)
                    if action == "approved":
                        membership.update(role=LabMembership.Role.MEMBER)
                    elif action == "rejected":
                        membership.update(status=LabMembership.Status.ENDED, active_marker=None,
                                          ended_at=self.ctx.now)
                    else:
                        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
                    params = self.params(action, request.pk)
                    with self.assertRaises(NotificationContractError):
                        create_notification(recipient_id=self.reviewer.pk, **params)
                    row = create_notification(recipient_id=self.applicant.pk, **params)
                    self.assertEqual((row.target_type, row.target_id, row.lab_id, row.recipient_id),
                                     ("EQUIPMENT_POLICY_REQUEST", request.pk, self.lab.pk, self.applicant.pk))
                    self.assertNotIn("private", row.title + row.content)

    def test_invalid_batch_is_atomic(self):
        User.objects.filter(pk=self.other.pk).update(is_active=False)
        with self.locked():
            for invalid in (self.applicant, self.member, self.outside, self.other):
                with self.subTest(user=invalid.pk), self.assertRaises(NotificationContractError):
                    create_notifications(recipient_ids=[self.reviewer.pk, invalid.pk], **self.params())
            self.assertFalse(Notification.objects.exists())

    def test_wrong_binding_state_and_payload(self):
        with self.locked():
            for changes in (
                self.params(pk=self.request.pk + 1),
                {"ctx": replace(self.ctx, lab_id=self.foreign.pk)},
                {"target_type": "EQUIPMENT"},
                {"data": {"reason": "private"}},
            ):
                with self.subTest(changes=changes), self.assertRaises(NotificationContractError):
                    self.send(self.reviewer, **changes)
            for action in ("approved", "rejected", "invalidated"):
                with self.subTest(action=action), self.assertRaises(NotificationContractError):
                    self.send(self.applicant, action)
            self.assertFalse(Notification.objects.exists())

    def test_key_must_match_id_version_and_action_for_all_events(self):
        with self.locked():
            for action in ("submitted", "approved", "rejected", "invalidated"):
                params = self.params(action)
                key = params["event_key"]
                for wrong in (key.replace("request:", "request:9"), key.replace(f":{action}", ":other"),
                              f"equipment_policy_request:{self.request.pk}:3:{action}"):
                    with self.subTest(key=wrong), self.assertRaises(NotificationContractError):
                        create_notifications(recipient_ids=[], **(params | {"event_key": wrong}))

    def test_replay_preserves_read_row_and_checks_only_new_recipients(self):
        with self.locked():
            row = self.send(self.reviewer)
            self.assertEqual(row.target_id, self.request.pk)
            self.assertNotIn("private", row.title + row.content)
            Notification.objects.filter(pk=row.pk).update(read_at=self.ctx.now)
            LabMembership.objects.filter(user=self.reviewer).update(role=LabMembership.Role.MEMBER)
            self.ctx = replace(self.ctx, now=self.ctx.now + timedelta(minutes=1))
            rows = create_notifications(recipient_ids=[self.reviewer.pk, self.other.pk], **self.params())
            self.assertEqual([r.recipient_id for r in rows], [self.reviewer.pk, self.other.pk])
            EquipmentPolicyRequest.objects.filter(pk=self.request.pk).update(status="INVALIDATED")
            LabMembership.objects.filter(user=self.member).update(role=LabMembership.Role.LEADER)
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=[self.reviewer.pk, self.member.pk], **self.params())
            with self.assertRaises(NotificationEventConflict):
                self.send(self.reviewer, ctx=replace(self.ctx, lab_id=self.foreign.pk))
            replay = self.send(self.reviewer)
            self.assertEqual((replay.pk, replay.title, replay.content, replay.created_at, replay.read_at),
                             (row.pk, row.title, row.content, row.created_at, row.created_at))
            self.assertEqual(Notification.objects.count(), 2)

    def test_outer_rollback_removes_batch(self):
        with self.assertRaisesRegex(RuntimeError, "outer rollback"), self.locked():
            rows = create_notifications(recipient_ids=[self.reviewer.pk, self.other.pk], **self.params())
            self.assertEqual(len(rows), 2)
            raise RuntimeError("outer rollback")
        self.assertFalse(Notification.objects.exists())
