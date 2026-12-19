from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client
from django.utils import timezone

from accounts.models import User
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from notice.services import NotificationContractError
from notice.models import Notification
from audit.models import AuditLog
from qualification.models import Qualification
from tests.mysql import BusinessMySQLTestCase


class QualificationRegrantPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.leader, self.leader_client = self.login("rg-page-leader")
        self.member, self.member_client = self.login("rg-page-member")
        self.outside, self.outside_client = self.login("rg-page-outside")
        self.lab = Lab.objects.create(name="重授页面实验室", created_by=self.leader)
        self.member_membership = LabMembership.objects.create(
            user=self.member, lab=self.lab, role="MEMBER",
        )
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.foreign_lab = Lab.objects.create(name="外实验室", created_by=self.outside)
        LabMembership.objects.create(user=self.outside, lab=self.foreign_lab, role="LEADER")
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="重授类别", requires_qualification=True, training_version=2,
        )
        self.now = timezone.now()
        self.qualification = Qualification.objects.create(
            membership=self.member_membership, category=self.category, status="ACTIVE",
            active_marker=1, valid_from=self.now - timedelta(days=2), expires_at=None,
            granted_by=self.leader, granted_at=self.now - timedelta(days=2),
            trainer="旧培训", training_date=timezone.localdate(self.now),
            training_evidence="旧证据", training_version=1,
            lab_name_snapshot=self.lab.name, category_name_snapshot=self.category.name,
        )
        self.root = f"/labs/{self.lab.pk}/qualifications/"

    def login(self, name):
        secret = uuid4().hex
        user = User.objects.create_user(username=name, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        response = self.post(client, "/login/", username=name, password=secret)
        self.assertEqual(response.status_code, 302)
        return user, client

    def post(self, client, url, **data):
        data.setdefault("csrfmiddlewaretoken", client.cookies[settings.CSRF_COOKIE_NAME].value)
        return client.post(url, data)

    def form_data(self, **overrides):
        url = self.root + f"{self.qualification.pk}/regrant/"
        response = self.leader_client.get(url)
        token = response.context["form"]["expected_state"].value()
        return {
            "trainer": "新培训人",
            "training_date": timezone.localdate(self.now).isoformat(),
            "training_evidence": "新培训证据",
            "expires_at": "",
            "expected_state": token,
            **overrides,
        }

    def test_stale_form_does_not_replace_new_qualification(self):
        url = self.root + f"{self.qualification.pk}/regrant/"
        old = self.form_data()
        self.assertEqual(self.post(self.leader_client, url, **old).status_code, 302)
        current = Qualification.objects.get(membership=self.member_membership, category=self.category, status="ACTIVE")
        audit_count = AuditLog.objects.filter(action="QUALIFICATION_GRANTED", result="SUCCESS").count()
        notice_count = Notification.objects.count()
        self.assertEqual(self.post(self.leader_client, url, **old).status_code, 409)
        current.refresh_from_db()
        self.assertEqual(current.status, "ACTIVE")
        self.assertEqual(Qualification.objects.filter(membership=self.member_membership, category=self.category).count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="QUALIFICATION_GRANTED", result="SUCCESS").count(), audit_count)
        self.assertEqual(Notification.objects.count(), notice_count)

    def test_historical_record_can_regrant_and_empty_snapshot_detects_new_grant(self):
        url = self.root + f"{self.qualification.pk}/regrant/"
        self.qualification.status, self.qualification.active_marker = "REVOKED", None
        self.qualification.save(update_fields=["status", "active_marker"])
        empty_snapshot = self.form_data()
        self.assertEqual(self.post(self.leader_client, url, **empty_snapshot).status_code, 302)
        current = Qualification.objects.get(membership=self.member_membership, category=self.category, status="ACTIVE")
        self.assertEqual(self.post(self.leader_client, url, **empty_snapshot).status_code, 409)
        current.refresh_from_db()
        self.assertEqual(current.status, "ACTIVE")
        fresh = self.form_data()
        self.assertEqual(self.post(self.leader_client, url, **fresh).status_code, 302)

    def test_stale_training_version_is_rejected(self):
        url = self.root + f"{self.qualification.pk}/regrant/"
        old = self.form_data()
        EquipmentCategory.objects.filter(pk=self.category.pk).update(training_version=3)
        self.assertEqual(self.post(self.leader_client, url, **old).status_code, 409)
        self.qualification.refresh_from_db()
        self.assertEqual(self.qualification.status, "ACTIVE")

    def test_leader_list_detail_and_regrant_page_preserve_history(self):
        listing = self.leader_client.get(self.root)
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "重授类别")
        detail_url = self.root + f"{self.qualification.pk}/"
        detail = self.leader_client.get(detail_url)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "永久")

        regrant_url = detail_url + "regrant/"
        regrant_page = self.leader_client.get(regrant_url)
        self.assertEqual(regrant_page.status_code, 200)
        self.assertNotContains(regrant_page, "Expected state")
        self.assertContains(regrant_page, 'type="hidden"')
        self.assertContains(regrant_page, 'name="expected_state"')
        invalid = self.post(self.leader_client, regrant_url, **self.form_data(trainer="  "))
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(Qualification.objects.count(), 1)

        response = self.post(self.leader_client, regrant_url, **self.form_data(
            expires_at=(self.now + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M"),
        ))
        self.assertEqual(response.status_code, 302)
        self.qualification.refresh_from_db()
        self.assertEqual((self.qualification.status, self.qualification.active_marker), ("SUPERSEDED", None))
        active = Qualification.objects.get(membership=self.member_membership,
                                           category=self.category, status="ACTIVE")
        self.assertEqual(active.training_version, 2)
        self.assertIsNotNone(active.expires_at)
        self.assertEqual(response.url, self.root + f"{active.pk}/")
        self.assertContains(self.leader_client.get(self.root), "SUPERSEDED")

    def test_page_permissions_csrf_cross_lab_and_demoted_leader(self):
        self.assertEqual(self.member_client.get(self.root).status_code, 403)
        self.assertEqual(self.member_client.get(self.root + f"{self.qualification.pk}/").status_code, 403)
        self.assertEqual(self.member_client.get(self.root + f"{self.qualification.pk}/regrant/").status_code, 403)
        regrant_url = self.root + f"{self.qualification.pk}/regrant/"
        revoke_url = self.root + f"{self.qualification.pk}/revoke/"
        self.assertEqual(self.post(self.member_client, regrant_url, **self.form_data()).status_code, 403)
        self.assertEqual(self.post(self.member_client, revoke_url).status_code, 403)
        self.assertEqual(self.outside_client.get(self.root).status_code, 404)
        self.assertEqual(self.outside_client.get(regrant_url).status_code, 404)
        self.assertEqual(self.post(self.outside_client, revoke_url).status_code, 404)
        missing_csrf = self.leader_client.post(regrant_url, self.form_data())
        self.assertEqual(missing_csrf.status_code, 403)
        self.assertEqual(self.leader_client.post(revoke_url, {}).status_code, 403)
        self.assertEqual(Qualification.objects.count(), 1)
        old_form = self.form_data()
        LabMembership.objects.filter(user=self.leader, lab=self.lab).update(role="MEMBER")
        self.assertEqual(self.leader_client.get(regrant_url).status_code, 403)
        self.assertEqual(self.post(self.leader_client, regrant_url, **old_form).status_code, 403)
        self.assertEqual(self.post(self.leader_client, revoke_url).status_code, 403)
        self.assertEqual(Qualification.objects.count(), 1)

    def test_revoke_page_failure_keeps_qualification_and_success_uses_formal_notice(self):
        revoke_url = self.root + f"{self.qualification.pk}/revoke/"
        missing_csrf = self.leader_client.post(revoke_url, {})
        self.assertEqual(missing_csrf.status_code, 403)
        self.leader_client.raise_request_exception = False
        with patch("workflows.qualification_regrant.notice.create_notification",
                   side_effect=NotificationContractError("injected failure")):
            response = self.post(self.leader_client, revoke_url)
        self.assertIn(response.status_code, (500, 503))
        self.qualification.refresh_from_db()
        self.assertEqual((self.qualification.status, self.qualification.active_marker), ("ACTIVE", 1))

        response = self.post(self.leader_client, revoke_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.root + f"{self.qualification.pk}/")
        self.qualification.refresh_from_db()
        self.assertEqual((self.qualification.status, self.qualification.active_marker), ("REVOKED", None))
        detail = self.leader_client.get(response.url)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "REVOKED")
