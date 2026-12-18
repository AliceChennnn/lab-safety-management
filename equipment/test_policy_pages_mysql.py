from uuid import uuid4

from django.conf import settings
from django.test import Client

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase


class PolicyPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.leader, self.leader_client = self.login("policy-page-leader")
        self.reviewer, self.reviewer_client = self.login("policy-page-reviewer")
        self.member, self.member_client = self.login("policy-page-member")
        self.outsider, self.outsider_client = self.login("policy-page-outsider")
        self.lab = Lab.objects.create(name="PolicyPageLab", created_by=self.leader)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=self.reviewer, role="LEADER")
        LabMembership.objects.create(lab=self.lab, user=self.member, role="MEMBER")
        self.root = f"/labs/{self.lab.pk}/equipment/"
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Cat", requires_qualification=True, approval_mode="AUTO",
            training_requirement="Old", policy_version=1, training_version=1,
        )

    def login(self, name):
        secret = uuid4().hex
        user = User.objects.create_user(username=name, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        response = self.post(client, "/login/", username=name, password=secret)
        self.assertEqual(response.status_code, 302)
        return user, client

    def post(self, client, url, **data):
        data["csrfmiddlewaretoken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, data)

    def submit(self):
        return self.post(
            self.leader_client, self.root + "policies/new/",
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="manual safety",
        )

    def test_policy_create_approve_history_and_permissions(self):
        self.assertEqual(self.member_client.get(self.root + "policies/new/").status_code, 403)
        self.assertEqual(self.outsider_client.get(self.root + "requests/").status_code, 404)
        response = self.submit()
        self.assertEqual(response.status_code, 302)
        request = EquipmentPolicyRequest.objects.get(lab=self.lab)
        self.assertEqual(request.status, "PENDING")
        detail = self.reviewer_client.get(response.url)
        self.assertContains(detail, "设备安全策略申请")
        self.assertContains(detail, "CHANGE_CATEGORY_APPROVAL_MODE")
        self.assertContains(detail, "原策略版本：1")
        self.assertNotContains(self.leader_client.get(response.url), ">批准<")
        approved = self.post(self.reviewer_client, response.url + "approve/")
        self.assertEqual(approved.status_code, 302)
        self.category.refresh_from_db()
        request.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version,
                          request.status, request.reviewed_by_id), ("MANUAL", 2, "APPROVED", self.reviewer.pk))
        approved_detail = self.leader_client.get(response.url)
        self.assertContains(approved_detail, "原策略版本：1")
        self.assertContains(approved_detail, "审批人：policy-page-reviewer")
        self.assertEqual(self.member_client.get(response.url).status_code, 403)
        listed = self.reviewer_client.get(self.root + "requests/")
        self.assertContains(listed, f"申请 #{request.pk}")
        self.assertContains(listed, "APPROVED")

    def test_policy_reject_requires_reason_and_cross_lab_detail_hidden(self):
        response = self.submit()
        request = EquipmentPolicyRequest.objects.get(lab=self.lab)
        rejected = self.post(self.reviewer_client, response.url + "reject/", reason="not safe")
        self.assertEqual(rejected.status_code, 302)
        request.refresh_from_db()
        self.assertEqual((request.status, request.review_reason), ("REJECTED", "not safe"))
        self.category.refresh_from_db()
        self.assertEqual(self.category.approval_mode, "AUTO")
        other_leader, other_client = self.login("other-policy-leader")
        other_lab = Lab.objects.create(name="OtherPolicyLab", created_by=other_leader)
        LabMembership.objects.create(lab=other_lab, user=other_leader, role="LEADER")
        self.assertEqual(
            other_client.get(f"/labs/{other_lab.pk}/equipment/requests/{request.pk}/").status_code, 404,
        )

    def test_archive_page_uses_workflow_and_rejects_member(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="A1")
        url = self.root + f"devices/{equipment.pk}/archive/"
        self.assertEqual(self.post(self.member_client, url, confirm="true").status_code, 403)
        response = self.post(self.leader_client, url, confirm="true")
        self.assertEqual(response.status_code, 302)
        equipment.refresh_from_db()
        self.assertEqual((equipment.status, equipment.booking_open), ("ARCHIVED", False))
        detail = self.leader_client.get(self.root + f"devices/{equipment.pk}/")
        self.assertContains(detail, "ARCHIVED")
        self.assertNotContains(detail, "归档设备</button>")
