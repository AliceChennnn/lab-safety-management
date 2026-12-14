from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections
from django.test import Client
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import CommitOutcomeUnknown, ServiceUnavailable
from notice.models import Notification
from org.models import Lab, LabCreationRequest, LabMembership
from org.page_test_helpers import assert_database_order
from tests.mysql import BusinessMySQLTestCase


MINE = "/me/lab-creation-requests/"
NEW = MINE + "new/"
REVIEWS = "/platform/lab-creation-requests/"


class CreationPageMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Lab, LabMembership, LabCreationRequest, AuditLog, Notification)
        self.applicant, self.reader = self.login("applicant")
        self.reviewer, self.platform = self.login("reviewer", admin=True)

    def login(self, name, admin=False):
        secret = uuid4().hex
        account = User.objects.create_user(username=name, password=secret,
                                           account_type="ADMIN" if admin else "BUSINESS")
        client = Client(enforce_csrf_checks=True)
        url = "/platform/login/" if admin else "/login/"
        client.get(url)
        self.post(client, url, username=name, password=secret, expected="/")
        return account, client

    def post(self, client, url, *, expected=None, **fields):
        fields["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(url, fields)
        if expected:
            self.assertRedirects(response, expected, fetch_redirect_response=False)
        return response

    def session(self, client):
        key = client.cookies[settings.SESSION_COOKIE_NAME].value
        return Session.objects.values("session_data", "expire_date").get(pk=key)

    def submit(self):
        response = self.post(self.reader, NEW, proposed_name=" <Local> ", proposed_description=" X ",
                             applicant_id=self.reviewer.pk, status="APPROVED")
        self.assertEqual(response.status_code, 302)
        item = LabCreationRequest.objects.get()
        self.assertEqual(response.url, f"{MINE}{item.pk}/")
        self.assertEqual((item.applicant_id, item.status), (self.applicant.pk, "PENDING"))
        self.assertEqual((item.proposed_name, item.proposed_description), ("<Local>", " X "))
        return item, f"{REVIEWS}{item.pk}/"

    def creation_ids(self):
        now = timezone.now()
        return [
            LabCreationRequest.objects.create(
                applicant=self.applicant, proposed_name=f"Lab {i}", created_at=now,
            ).pk for i in range(21)
        ]

    def test_my_creation_pages_order_equal_timestamps_by_descending_pk(self):
        ids = self.creation_ids()
        other = User.objects.create_user(username="other")
        LabCreationRequest.objects.create(applicant=other, proposed_name="Outside")
        assert_database_order(self, self.reader, MINE, LabCreationRequest, ids)

    def test_platform_pages_order_equal_timestamps_by_descending_pk(self):
        ids = self.creation_ids()
        assert_database_order(self, self.platform, REVIEWS, LabCreationRequest, ids)

    def assert_stale_rejection(self, detail):
        before = self.session(self.platform)
        response = self.post(self.platform, detail + "reject/", review_reason=" ")
        self.assertContains(response, "本次驳回操作未执行", status_code=409)
        self.assertContains(response, f'href="{REVIEWS}"', status_code=409)
        self.assertEqual(self.session(self.platform), before)

    def test_platform_badge_tracks_only_pending_creations(self):
        _, detail = self.submit()
        second = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="Second")
        self.assertNotContains(self.reader.get("/"), "pending-badge")
        self.assertContains(self.platform.get("/"), 'title="待审批">2</span>', count=2)
        self.post(self.platform, detail + "approve/", expected=detail)
        self.assertContains(self.platform.get(REVIEWS), 'title="待审批">1</span>', count=1)
        second_detail = f"{REVIEWS}{second.pk}/"
        self.post(self.platform, second_detail + "reject/", review_reason="why", expected=second_detail)
        self.assertNotContains(self.platform.get("/"), "pending-badge")

    def test_create_approve_and_enter_lab(self):
        item, detail = self.submit()
        self.assertContains(self.reader.get(MINE), "&lt;Local&gt;")
        self.assertContains(self.platform.get(REVIEWS), detail)
        response = self.platform.get(detail)
        self.assertContains(response, detail + "approve/")
        self.assertNotContains(response, self.applicant.password)
        self.assertFalse(Lab.objects.exists())
        before = self.session(self.platform)
        response = self.post(self.platform, detail + "approve/", expected=detail, reviewed_by=self.applicant.pk)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertGreater(self.session(self.platform)["expire_date"], before["expire_date"])
        item.refresh_from_db()
        self.assertEqual((item.status, item.reviewed_by_id), ("APPROVED", self.reviewer.pk))
        leader = LabMembership.objects.get(lab=item.created_lab)
        self.assertEqual((leader.user_id, leader.role, leader.status), (self.applicant.pk, "LEADER", "ACTIVE"))
        self.assertNotContains(self.platform.get(detail), detail + "approve/")
        self.assert_stale_rejection(detail)
        self.assertContains(self.reader.get(f"{MINE}{item.pk}/"), "已批准")
        home = f"/labs/{item.created_lab_id}/"
        self.assertContains(self.reader.get("/me/labs/"), home)
        self.assertContains(self.reader.get(home), "负责人")
        self.assertContains(self.reader.get(home + "overview/"), "&lt;Local&gt;")
        for action, recipient in ((Action.LAB_CREATION_SUBMITTED, self.reviewer),
                                  (Action.LAB_CREATION_APPROVED, self.applicant)):
            self.assertEqual(AuditLog.objects.get(action=action).result, Result.SUCCESS)
            self.assertEqual(Notification.objects.get(event_type=action.value).recipient_id, recipient.pk)

    def test_rejection_is_terminal_and_escaped(self):
        item, detail = self.submit()
        self.post(self.platform, detail + "reject/", review_reason=" <reason> ", expected=detail)
        self.assert_stale_rejection(detail)
        item.refresh_from_db()
        self.assertEqual((item.status, item.review_reason), ("REJECTED", "<reason>"))
        self.assertNotContains(self.platform.get(detail), detail + "reject/")
        self.assertContains(self.reader.get(f"{MINE}{item.pk}/"), "&lt;reason&gt;")
        self.assertFalse(Lab.objects.exists())
        self.assertFalse(LabMembership.objects.exists())
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_CREATION_REJECTED).result, Result.SUCCESS)
        self.assertEqual(Notification.objects.get(event_type=Action.LAB_CREATION_REJECTED.value).recipient_id,
                         self.applicant.pk)

    def test_duplicate_approval_denied_once_without_refresh(self):
        item, detail = self.submit()
        self.post(self.platform, detail + "approve/", expected=detail)
        before = self.session(self.platform)
        self.assertEqual(self.post(self.platform, detail + "approve/").status_code, 409)
        self.assertEqual(self.session(self.platform), before)
        self.assertEqual(Lab.objects.count(), 1)
        self.assertEqual(LabMembership.objects.count(), 1)
        log = AuditLog.objects.get(result=Result.DENIED)
        self.assertEqual((log.action, log.target_id, log.reason_code),
                         (Action.LAB_CREATION_APPROVED, item.pk, "STATE_CONFLICT"))
        self.assertEqual(Notification.objects.count(), 2)

    def test_scoped_missing_and_wrong_account(self):
        item, detail = self.submit()
        _, other = self.login("other")
        self.assertNotContains(other.get(MINE), "&lt;Local&gt;")
        self.assertEqual(other.get(f"{MINE}{item.pk}/").status_code, 404)
        self.assertEqual(self.platform.get(REVIEWS + "0/").status_code, 404)
        self.assertEqual(self.post(self.reader, detail + "approve/").status_code, 403)
        self.assertEqual(self.platform.get(NEW).status_code, 403)
        self.assertEqual(AuditLog.objects.filter(action=Action.PROTECTED_ACCESS).count(), 2)
        self.assertFalse(Lab.objects.exists())

    def test_invalid_forms_and_csrf_leave_session_unchanged(self):
        before = self.session(self.reader)
        self.assertEqual(self.reader.post(NEW, {"proposed_name": "Lab"}).status_code, 403)
        self.assertEqual(self.post(self.reader, NEW, proposed_name="x" * 100 + " ").status_code, 400)
        self.assertEqual(self.session(self.reader), before)
        self.assertFalse(LabCreationRequest.objects.exists())
        item, detail = self.submit()
        before = self.session(self.platform)
        self.assertEqual(self.platform.post(detail + "approve/").status_code, 403)
        self.assertEqual(self.post(self.platform, detail + "reject/", review_reason=" ").status_code, 400)
        self.assertEqual(self.session(self.platform), before)
        item.refresh_from_db()
        self.assertEqual(item.status, "PENDING")

    def test_notice_failure_rolls_back_approval_and_activity(self):
        item, detail = self.submit()
        before = self.session(self.platform)
        with patch("workflows.org.notice.create_notifications", side_effect=ServiceUnavailable):
            response = self.post(self.platform, detail + "approve/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.session(self.platform), before)
        item.refresh_from_db()
        self.assertEqual(item.status, "PENDING")
        self.assertFalse(Lab.objects.exists())
        self.assertFalse(LabMembership.objects.exists())
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_CREATION_APPROVED).result, Result.FAILED)

    def test_success_audit_failure_rolls_back_submission_and_refresh(self):
        before = self.session(self.reader)
        with patch("workflows.org.audit.record_event", side_effect=ServiceUnavailable()) as audit:
            response = self.post(self.reader, NEW, proposed_name="Private submission")
        audit.assert_called_once()
        self.assertNotContains(response, "Private submission", status_code=503)
        self.assertEqual(self.session(self.reader), before)
        self.assertFalse(LabCreationRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_CREATION_SUBMITTED).result, Result.FAILED)

    def test_lost_commit_acknowledgement_offers_safe_lookup(self):
        db = connections[DEFAULT_DB_ALIAS]
        commit = db.commit

        def lose_ack():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with (
            patch.object(db, "commit", side_effect=lose_ack) as commits,
            self.assertLogs("common.transactions", "ERROR") as logs,
        ):
            response = self.post(self.reader, NEW, proposed_name="Private submission")
        commits.assert_called_once()
        self.assertContains(response, CommitOutcomeUnknown().safe_message, status_code=503)
        self.assertContains(response, f'href="{MINE}"', status_code=503)
        self.assertNotContains(response, "<form", status_code=503)
        self.assertNotContains(response, "Private submission", status_code=503)
        self.assertNotIn("Private submission", str(logs.output))
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertEqual(AuditLog.objects.get(action=Action.LAB_CREATION_SUBMITTED).result, Result.SUCCESS)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertContains(self.reader.get(MINE), "Private submission", count=1)
