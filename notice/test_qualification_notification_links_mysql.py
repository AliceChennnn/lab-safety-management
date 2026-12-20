from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.test import Client
from django.utils import timezone

from accounts.models import User
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from tests.mysql import BusinessMySQLTestCase

from .models import Notification
from .targets import resolve_notification_target


class QualificationNotificationLinksMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Notification, Lab, LabMembership, EquipmentCategory,
                                  QualificationRequest, Qualification)
        self.leader, self.reviewer = self.login("reviewer")
        self.user, self.reader = self.login("applicant")
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user, role="MEMBER")
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Category", requires_qualification=True,
        )
        self.root = f"/labs/{self.lab.pk}/"
        self.training = {
            "category_id": self.category.pk, "trainer": "老师", "training_evidence": "考核通过",
            "training_date": (timezone.localdate() - timedelta(days=1)).isoformat(),
        }

    def login(self, name):
        password = uuid4().hex
        user = User.objects.create_user(username=name, password=password)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        self.post(client, "/login/", username=name, password=password)
        return user, client

    def post(self, client, url, *, status=302, **data):
        data["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(client.post(url, data).status_code, status)

    def submit(self):
        self.post(self.reader, self.root + "qualification-requests/new/", **self.training)
        item = QualificationRequest.objects.get()
        return self.root + f"qualification-requests/{item.pk}/"

    def grant(self):
        self.post(self.reviewer, self.root + "qualifications/grant/",
                  beneficiary_membership_id=self.member.pk, **self.training)
        qualification = Qualification.objects.get()
        row = Notification.objects.get(recipient=self.user, event_type="QUALIFICATION_GRANTED")
        self.check_notice(self.reader, row, self.root + f"my-qualifications/{qualification.pk}/")
        return row

    def check_notice(self, client, row, expected=None):
        page = client.get(f"/me/notifications/{row.pk}/")
        self.assertContains(page, row.content)
        self.assertEqual(page.context["target_url"], expected)
        if expected:
            self.assertContains(page, f'href="{expected}"')
            detail = client.get(expected)
            self.assertEqual(detail.status_code, 200)
        else:
            self.assertNotIn("url", page.context["target"])
        before = row.read_at
        row.refresh_from_db()
        self.assertEqual(row.read_at, before)
        if expected:
            return detail

    def end_membership(self):
        LabMembership.objects.filter(pk=self.member.pk).update(
            status="ENDED", ended_at=timezone.now(), active_marker=None,
        )

    def test_submission_after_approval_demotion_and_archive(self):
        url = self.submit()
        submitted = Notification.objects.get(recipient=self.leader, event_type="QUALIFICATION_SUBMITTED")
        self.check_notice(self.reviewer, submitted, url)
        self.post(self.reviewer, url + "approve/")
        self.check_notice(self.reviewer, submitted, url)
        result = Notification.objects.get(recipient=self.user, event_type="QUALIFICATION_APPROVED")
        self.check_notice(self.reader, result, url)
        LabMembership.objects.filter(pk=self.member.pk).update(role="LEADER")
        LabMembership.objects.filter(lab=self.lab, user=self.leader).update(role="MEMBER")
        self.check_notice(self.reviewer, submitted)
        Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=timezone.now())
        self.check_notice(self.reader, result)

    def test_leader_applicant_can_read_but_not_review(self):
        LabMembership.objects.filter(pk=self.member.pk).update(role="LEADER")
        url = self.submit()
        row = Notification.objects.get(recipient=self.user, event_type="QUALIFICATION_SUBMITTED")
        detail = self.check_notice(self.reader, row, url)
        self.assertNotContains(detail, url + "approve/")
        self.assertNotContains(detail, url + "reject/")
        self.post(self.reader, url + "approve/", status=403)
        LabMembership.objects.filter(pk=self.member.pk).update(role="MEMBER")
        self.check_notice(self.reader, row)
        self.assertEqual(self.reader.get(url).status_code, 200)

    def test_rejection_does_not_follow_rejoined_user_even_as_leader(self):
        url = self.submit()
        self.post(self.reviewer, url + "reject/", review_reason="需补充")
        row = Notification.objects.get(recipient=self.user, event_type="QUALIFICATION_REJECTED")
        self.check_notice(self.reader, row, url)
        Notification.objects.filter(pk=row.pk).update(read_at=timezone.now())
        row.refresh_from_db()
        self.end_membership()
        self.check_notice(self.reader, row)
        new = LabMembership.objects.create(lab=self.lab, user=self.user, role="MEMBER")
        self.check_notice(self.reader, row)
        LabMembership.objects.filter(pk=new.pk).update(role="LEADER")
        self.assertEqual(self.reader.get(url).status_code, 200)
        self.check_notice(self.reader, row)

    def test_grant_expired_without_materialization(self):
        row = self.grant()
        now = timezone.now()
        Qualification.objects.update(valid_from=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        self.check_notice(self.reader, row)
        self.assertEqual(Qualification.objects.get().status, "ACTIVE")

    def test_grant_invalidated(self):
        row = self.grant()
        Qualification.objects.update(status="INVALIDATED", active_marker=None, invalidated_at=timezone.now())
        self.check_notice(self.reader, row)

    def test_grant_outdated_training(self):
        row = self.grant()
        EquipmentCategory.objects.filter(pk=self.category.pk).update(training_version=2)
        self.check_notice(self.reader, row)

    def test_grant_membership_ended(self):
        row = self.grant()
        self.end_membership()
        self.check_notice(self.reader, row)

    def bad_binding(self, source, **changes):
        # 模拟历史错误绑定，绕开只接受合法新事件的写服务。
        fields = dict(recipient=source.recipient, lab=source.lab, event_type=source.event_type,
                      target_type=source.target_type, target_id=source.target_id)
        return Notification.objects.create(event_key=uuid4().hex, title="历史", content="历史正文",
                                           **(fields | changes))

    def test_request_binding_and_inbox_ownership(self):
        url = self.submit()
        row = Notification.objects.get(recipient=self.leader, event_type="QUALIFICATION_SUBMITTED")
        self.assertIsNone(resolve_notification_target(account=self.user, notification_id=row.pk))
        self.assertEqual(self.reader.get(f"/me/notifications/{row.pk}/").status_code, 404)
        foreign = Lab.objects.create(name="Other", created_by=self.leader)
        LabMembership.objects.create(lab=foreign, user=self.leader, role="LEADER")
        for changes in ({"lab": foreign}, {"lab": None}, {"target_id": 2**63 - 1},
                        {"target_type": "QUALIFICATION"}):
            with self.subTest(changes=changes):
                self.check_notice(self.reviewer, self.bad_binding(row, **changes))
        self.check_notice(self.reader, self.bad_binding(row, recipient=self.user))
        self.post(self.reviewer, url + "approve/")
        result = Notification.objects.get(recipient=self.user, event_type="QUALIFICATION_APPROVED")
        self.check_notice(self.reviewer, self.bad_binding(result, recipient=self.leader))
        # 原成员关系仍匹配，但历史申请的申请账号与受益人不一致。
        QualificationRequest.objects.filter(pk=result.target_id).update(requested_by=self.leader)
        self.check_notice(self.reader, result)

    def test_grant_binding_and_unsupported_event(self):
        row = self.grant()
        foreign = Lab.objects.create(name="Other", created_by=self.user)
        LabMembership.objects.create(lab=foreign, user=self.user, role="LEADER")
        self.check_notice(self.reviewer, self.bad_binding(row, recipient=self.leader))
        for changes in ({"lab": foreign}, {"target_id": 2**63 - 1}, {"target_type": "QUALIFICATION_REQUEST"},
                        {"event_type": "QUALIFICATION_REVOKED"}):
            with self.subTest(changes=changes):
                self.check_notice(self.reader, self.bad_binding(row, **changes))
