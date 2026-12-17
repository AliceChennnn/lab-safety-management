from uuid import uuid4

from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from common.context import RequestContext
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from . import equipment_policy as workflow


class EquipmentPolicyWorkflowTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.actor = User.objects.create_user(username="policy-leader")
        self.lab = Lab.objects.create(name="PolicyLab", created_by=self.actor)
        self.membership = LabMembership.objects.create(user=self.actor, lab=self.lab, role="LEADER")
        self.req_ctx = self.login(self.actor)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Cat", requires_qualification=True,
            approval_mode="AUTO", training_requirement="Old", policy_version=1, training_version=1,
        )

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        login = authenticate_login(
            username=user.username, password=secret, expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def test_sole_leader_direct_policy_change_audits_once_and_bumps_version(self):
        result = workflow.submit_policy_change(
            request_ctx=self.req_ctx, lab_id=self.lab.pk,
            kind="CHANGE_CATEGORY_APPROVAL_MODE", target_id=self.category.pk,
            value="MANUAL", reason="manual",
        )
        self.assertTrue(result.changed)
        self.category.refresh_from_db()
        self.assertEqual((self.category.approval_mode, self.category.policy_version), ("MANUAL", 2))
        log = AuditLog.objects.get(request_id=self.req_ctx.request_id)
        self.assertEqual((log.action, log.target_type, log.target_id, log.before_data, log.after_data),
                         ("EQUIPMENT_POLICY_CHANGED", "EQUIPMENT_CATEGORY", self.category.pk,
                          {"policy_version": 1}, {"policy_version": 2}))

    def test_archive_workflow_audits_ordinary_archive(self):
        equipment = Equipment.objects.create(lab=self.lab, category=self.category, name="E", asset_code="A1")
        result = workflow.archive_equipment(
            request_ctx=self.req_ctx, lab_id=self.lab.pk, equipment_id=equipment.pk,
        )
        equipment.refresh_from_db()
        self.assertEqual((equipment.status, equipment.booking_open), ("ARCHIVED", False))
        log = AuditLog.objects.get(request_id=self.req_ctx.request_id)
        self.assertEqual((log.action, log.target_type, log.target_id, log.before_data, log.after_data),
                         ("EQUIPMENT_ARCHIVED", "EQUIPMENT", equipment.pk,
                          {"status": "AVAILABLE"}, {"status": "ARCHIVED", "booking_open": False}))