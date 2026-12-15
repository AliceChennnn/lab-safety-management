from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import system_context
from common.enums import Scope
from common.transactions import business_transaction, lock_users
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from tests.mysql import BusinessMySQLTestCase

from .models import Notification
from .services import NotificationContractError, NotificationEventConflict, create_notifications


class QualificationNoticeTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(QualificationRequest, Qualification, Notification)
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
        target = "qualification" if action == "granted" else "qualification_request"
        pk = self.grant.pk if action == "granted" else self.request.pk
        pk = changes.get("target_id", pk)
        version = 2 if action in ("approved", "rejected") else 1
        params = dict(event_type=f"QUALIFICATION_{action.upper()}", target_type=target.upper(),
                      target_id=pk, event_key=f"{target}:{pk}:{version}:{action}", ctx=self.ctx, data={})
        return create_notifications(recipient_ids=[u.pk for u in users], **(params | changes))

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
