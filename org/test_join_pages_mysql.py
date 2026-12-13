from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import ServiceUnavailable
from notice.models import Notification
from org.models import Lab, LabJoinRequest, LabMembership
from org.page_test_helpers import assert_database_order
from tests.mysql import BusinessMySQLTestCase


MINE = "/me/lab-join-requests/"


class JoinPageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Lab, LabMembership, LabJoinRequest, AuditLog, Notification)
        self.user, self.reader = self.login("reader")
        self.owner, self.leader = self.login("owner")
        self.lab = Lab.objects.create(name="<Local>", created_by=self.owner)
        self.role = LabMembership.objects.create(user=self.owner, lab=self.lab, role="LEADER")
        self.home = f"/labs/{self.lab.pk}/"
        self.overview = self.home + "overview/"
        self.join = self.home + "join/"
        self.queue = self.home + "join-requests/"

    def login(self, name, admin=False):
        secret = uuid4().hex
        user = User.objects.create_user(username=name, password=secret,
                                        account_type="ADMIN" if admin else "BUSINESS")
        client = Client(enforce_csrf_checks=True)
        url = "/platform/login/" if admin else "/login/"
        client.get(url)
        response = self.post(client, url, username=name, password=secret)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        return user, client

    def post(self, client, url, **fields):
        fields["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, fields)

    def activity(self, client):
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        return Session.objects.get(pk=key).expire_date

    def submit(self):
        response = self.post(self.reader, self.join, applicant_id=self.owner.pk, role="LEADER")
        self.assertEqual(response.status_code, 302)
        item = LabJoinRequest.objects.get(applicant=self.user, lab=self.lab, status="PENDING")
        self.assertEqual(response.url, f"{MINE}{item.pk}/")
        return item, f"{self.queue}{item.pk}/"

    def test_my_join_pages_order_equal_timestamps_by_descending_pk(self):
        now = timezone.now()
        ids = []
        for i in range(21):
            lab = Lab.objects.create(name=f"Lab {i}", created_by=self.owner)
            ids.append(LabJoinRequest.objects.create(applicant=self.user, lab=lab, created_at=now).pk)
        other = User.objects.create_user(username="other")
        LabJoinRequest.objects.create(applicant=other, lab=self.lab)
        assert_database_order(self, self.reader, MINE, LabJoinRequest, ids)

    def test_local_pages_order_equal_timestamps_by_descending_pk(self):
        now = timezone.now()
        ids = []
        for i in range(21):
            applicant = User.objects.create_user(username=f"applicant{i}")
            ids.append(LabJoinRequest.objects.create(applicant=applicant, lab=self.lab, created_at=now).pk)
        other = Lab.objects.create(name="Outside", created_by=self.owner)
        LabJoinRequest.objects.create(applicant=self.user, lab=other)
        assert_database_order(self, self.leader, self.queue, LabJoinRequest, ids)

    def assert_stale_rejection(self, detail):
        before = self.activity(self.leader)
        response = self.post(self.leader, detail + "reject/", review_reason=" ")
        self.assertContains(response, "本次驳回操作未执行", status_code=409)
        self.assertContains(response, f'href="{self.queue}"', status_code=409)
        self.assertEqual(self.activity(self.leader), before)

    def test_join_badge_is_local_and_only_visible_to_current_leader(self):
        _, detail = self.submit()
        other = Lab.objects.create(name="Other", created_by=self.owner)
        LabMembership.objects.create(user=self.owner, lab=other, role="LEADER")
        LabJoinRequest.objects.create(lab=other, applicant=self.user)
        second = User.objects.create_user(username="second")
        pending = LabJoinRequest.objects.create(lab=self.lab, applicant=second)
        self.assertContains(self.leader.get(self.home), 'title="待审批">2</span>', count=2)
        self.assertContains(self.leader.get(f"/labs/{other.pk}/"), 'title="待审批">1</span>', count=2)
        self.assertEqual(self.post(self.leader, detail + "approve/").status_code, 302)
        self.assertContains(self.leader.get(self.queue), 'title="待审批">1</span>', count=1)
        self.assertNotContains(self.reader.get(self.home), "pending-badge")
        self.assertEqual(self.post(self.leader, f"{self.queue}{pending.pk}/reject/",
                                   review_reason="why").status_code, 302)
        self.assertNotContains(self.leader.get(self.home), "pending-badge")
        self.assertContains(self.leader.get(f"/labs/{other.pk}/"), 'title="待审批">1</span>', count=2)

    def test_join_approve_enter_and_notify(self):
        self.assertContains(self.reader.get(self.overview), self.join)
        before = self.activity(self.reader)
        item, detail = self.submit()
        self.assertGreater(self.activity(self.reader), before)
        self.assertContains(self.reader.get(self.overview), f"{MINE}{item.pk}/")
        self.assertContains(self.reader.get(MINE), "&lt;Local&gt;")
        self.assertContains(self.leader.get(self.home), self.queue)
        self.assertContains(self.leader.get(self.queue), detail)
        self.assertContains(self.leader.get(detail), "批准加入")
        self.assertFalse(LabMembership.objects.filter(user=self.user).exists())
        response = self.post(self.leader, detail + "approve/", role="LEADER", reviewed_by=self.user.pk)
        self.assertRedirects(response, detail, fetch_redirect_response=False)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        item.refresh_from_db()
        self.assertEqual((item.status, item.reviewed_by_id), ("APPROVED", self.owner.pk))
        member = LabMembership.objects.get(user=self.user, lab=self.lab)
        self.assertEqual((member.pk, member.status, member.role), (item.created_membership_id, "ACTIVE", "MEMBER"))
        self.assertNotContains(self.leader.get(detail), "批准加入")
        self.assert_stale_rejection(detail)
        self.assertContains(self.reader.get(f"{MINE}{item.pk}/"), "已批准")
        self.assertContains(self.reader.get(self.home), "普通成员")
        self.assertNotContains(self.reader.get(self.home), self.queue)
        self.assertNotContains(self.reader.get(self.overview), self.join)
        for action, recipient in ((Action.LAB_JOIN_SUBMITTED, self.owner), (Action.LAB_JOIN_APPROVED, self.user)):
            self.assertEqual(AuditLog.objects.get(action=action).result, Result.SUCCESS)
            self.assertEqual(Notification.objects.get(event_type=action.value).recipient_id, recipient.pk)

    def test_reject_and_reapply(self):
        item, detail = self.submit()
        response = self.post(self.leader, detail + "reject/", review_reason=" <why> ")
        self.assertRedirects(response, detail, fetch_redirect_response=False)
        self.assertContains(self.reader.get(f"{MINE}{item.pk}/"), "&lt;why&gt;")
        self.assertNotContains(self.leader.get(detail), detail + "reject/")
        self.assert_stale_rejection(detail)
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_JOIN_REJECTED).result, Result.SUCCESS)
        self.assertFalse(LabMembership.objects.filter(user=self.user).exists())
        self.assertContains(self.reader.get(self.overview), self.join)
        again, _ = self.submit()
        self.assertNotEqual(item.pk, again.pk)

    def test_duplicates_are_single_workflow_denials(self):
        _, detail = self.submit()
        before = self.activity(self.reader)
        self.assertEqual(self.post(self.reader, self.join).status_code, 409)
        self.assertEqual(self.activity(self.reader), before)
        self.assertEqual(self.post(self.leader, detail + "approve/").status_code, 302)
        before = self.activity(self.leader)
        self.assertEqual(self.post(self.leader, detail + "approve/").status_code, 409)
        self.assertEqual(self.activity(self.leader), before)
        self.assertEqual(self.post(self.reader, self.join).status_code, 409)
        self.assertEqual(LabJoinRequest.objects.count(), 1)
        self.assertEqual(LabMembership.objects.filter(user=self.user).count(), 1)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(result=Result.DENIED, reason_code="STATE_CONFLICT").count(), 3)
        self.assertFalse(AuditLog.objects.filter(action=Action.PROTECTED_ACCESS).exists())

    def test_same_leader_cannot_mix_lab_and_request(self):
        item, _ = self.submit()
        other = Lab.objects.create(name="Other", created_by=self.owner)
        LabMembership.objects.create(lab=other, user=self.owner, role="LEADER")
        queue = f"/labs/{other.pk}/join-requests/"
        wrong = f"{queue}{item.pk}/"
        self.assertNotContains(self.leader.get(queue), wrong)
        before = self.activity(self.leader)
        self.assertEqual(self.leader.get(wrong).status_code, 404)
        self.assertEqual(self.post(self.leader, wrong + "approve/").status_code, 404)
        self.assertEqual(self.post(self.leader, wrong + "reject/", review_reason="why").status_code, 404)
        self.assertEqual(self.leader.get(f"{MINE}{item.pk}/").status_code, 404)
        self.assertEqual(self.activity(self.leader), before)
        item.refresh_from_db()
        self.assertEqual(item.status, "PENDING")
        self.assertFalse(AuditLog.objects.filter(result=Result.DENIED).exists())

    def test_nonmember_member_admin_and_revoked_leader(self):
        _, detail = self.submit()
        actor, client = self.login("remote")
        other = Lab.objects.create(name="Other", created_by=actor)
        LabMembership.objects.create(lab=other, user=actor, role="LEADER")
        self.assertEqual(client.get(detail).status_code, 404)
        LabMembership.objects.create(lab=self.lab, user=actor)
        self.assertEqual(self.post(client, detail + "approve/").status_code, 403)
        _, admin = self.login("admin", admin=True)
        self.assertEqual(admin.get(self.queue).status_code, 403)
        self.role.role = "MEMBER"
        self.role.save(update_fields=["role"])
        self.assertEqual(self.post(self.leader, detail + "reject/", review_reason="why").status_code, 403)
        logs = AuditLog.objects.filter(action=Action.PROTECTED_ACCESS)
        self.assertEqual(logs.count(), 4)
        self.assertFalse(logs.exclude(scope="PLATFORM", lab_id=None, target_id=None).exists())
        self.assertFalse(LabMembership.objects.filter(user=self.user).exists())

    def test_rejoin_creates_new_membership(self):
        old = LabMembership.objects.create(lab=self.lab, user=self.user, role="LEADER",
                                           status="ENDED", active_marker=None, ended_at=timezone.now())
        self.assertEqual(self.reader.get(self.home).status_code, 404)
        item, detail = self.submit()
        self.assertEqual(self.post(self.leader, detail + "approve/").status_code, 302)
        item.refresh_from_db()
        self.assertNotEqual(item.created_membership_id, old.pk)
        self.assertEqual(item.created_membership.role, "MEMBER")
        old.refresh_from_db()
        self.assertEqual(old.status, "ENDED")

    def test_csrf_and_invalid_reason(self):
        self.assertEqual(self.reader.post(self.join).status_code, 403)
        item, detail = self.submit()
        before = self.activity(self.leader)
        self.assertEqual(self.leader.post(detail + "approve/").status_code, 403)
        self.assertEqual(self.post(self.leader, detail + "reject/", review_reason=" ").status_code, 400)
        self.assertEqual(self.activity(self.leader), before)
        item.refresh_from_db()
        self.assertEqual(item.status, "PENDING")

    def test_no_effective_leader_blocks_submission(self):
        other = Lab.objects.create(name="No leader", created_by=self.owner)
        self.assertEqual(self.post(self.reader, f"/labs/{other.pk}/join/").status_code, 409)
        self.assertFalse(LabJoinRequest.objects.exists())

    def test_notification_failure_rolls_back_approval(self):
        item, detail = self.submit()
        before = self.activity(self.leader)
        with patch("workflows.org.notice.create_notifications", side_effect=ServiceUnavailable):
            response = self.post(self.leader, detail + "approve/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.activity(self.leader), before)
        item.refresh_from_db()
        self.assertEqual(item.status, "PENDING")
        self.assertFalse(LabMembership.objects.filter(user=self.user).exists())
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_JOIN_APPROVED).result, Result.FAILED)
        self.assertEqual(Notification.objects.count(), 1)
