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

    def test_scoped_approval_choice_and_comparison_survive_changes_and_legacy_rows(self):
        page = self.root + f"categories/{self.category.pk}/"
        url = page + "policies/approval_mode/"
        self.assertContains(self.leader_client.get(page), f'href="{url}"')
        self.assertNotContains(self.member_client.get(page), url)
        form = self.leader_client.get(url)
        self.assertContains(form, '<option value="MANUAL">人工审批</option>', html=True)
        self.assertContains(form, "当前设置：自动审批")
        self.assertNotContains(form, 'name="target_id"')
        self.assertNotContains(form, 'name="kind"')
        self.assertEqual(self.post(self.leader_client, url, value="MANUAL", reason="换模式",
                                   target_id=self.category.pk).status_code, 400)
        result = self.post(self.leader_client, url, value="MANUAL", reason="换模式")
        self.assertEqual(result.status_code, 302)
        request = EquipmentPolicyRequest.objects.get()
        comparison = self.reviewer_client.get(result.url)
        self.assertContains(comparison, "<tr><td>自动审批</td><td>人工审批</td></tr>", html=True)
        self.assertEqual(self.post(self.reviewer_client, result.url + "approve/").status_code, 302)
        EquipmentCategory.objects.filter(pk=self.category.pk).update(name="新名称")
        historical = self.reviewer_client.get(result.url)
        self.assertContains(historical, "<tr><td>自动审批</td><td>人工审批</td></tr>", html=True)
        self.assertContains(historical, "变更对象：Cat")
        EquipmentPolicyRequest.objects.filter(pk=request.pk).update(comparison_snapshot=None)
        legacy = self.reviewer_client.get(result.url)
        self.assertContains(legacy, "<tr><td>旧申请未保存原设置</td><td>人工审批</td></tr>", html=True)

    def test_device_category_choices_scoped_and_snapshot_uses_labels_at_submission(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="光谱仪", asset_code="SP-1")
        alternative = EquipmentCategory.objects.create(lab=self.lab, name="测量设备")
        foreign_lab = Lab.objects.create(name="另一实验室", created_by=self.outsider)
        foreign = EquipmentCategory.objects.create(lab=foreign_lab, name="外部设备类别")
        page = self.root + f"devices/{equipment.pk}/"
        url = page + "policies/category_id/"
        self.assertContains(self.leader_client.get(page), f'href="{url}"')
        self.assertEqual(self.member_client.get(url).status_code, 403)
        self.assertEqual(self.leader_client.get(page + "policies/approval_mode/").status_code, 404)
        form = self.leader_client.get(url)
        self.assertContains(form, "当前设置：Cat")
        self.assertContains(form, f'<option value="{alternative.pk}">测量设备</option>', html=True)
        self.assertNotContains(form, foreign.name)
        self.assertEqual(self.post(self.leader_client, url, value=foreign.pk, reason="换类别").status_code, 400)
        result = self.post(self.leader_client, url, value=alternative.pk, reason="换类别")
        self.assertEqual(result.status_code, 302)
        EquipmentCategory.objects.filter(pk=alternative.pk).update(name="已改名")
        detail = self.reviewer_client.get(result.url)
        self.assertContains(detail, "光谱仪 · SP-1")
        self.assertContains(detail, "<tr><td>Cat</td><td>测量设备</td></tr>", html=True)

    def test_scoped_text_and_qualification_forms_bind_the_field(self):
        category_url = self.root + f"categories/{self.category.pk}/policies/"
        training_url = category_url + "training_requirement/"
        page = self.leader_client.get(training_url)
        self.assertContains(page, "当前设置：Old")
        self.assertContains(page, "<textarea", count=2)
        result = self.post(self.leader_client, training_url, value="新培训要求", reason="课程调整")
        self.assertContains(self.reviewer_client.get(result.url), "<tr><td>Old</td><td>新培训要求</td></tr>", html=True)
        url = category_url + "requires_qualification/"
        page = self.leader_client.get(url)
        self.assertContains(page, '<option value="false">无需资格</option>', html=True)
        self.assertEqual(self.post(self.leader_client, url, value="not-boolean", reason="切换").status_code, 400)
        result = self.post(self.leader_client, url, value="false", reason="切换")
        self.assertContains(self.reviewer_client.get(result.url), "<tr><td>要求资格</td><td>无需资格</td></tr>", html=True)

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
