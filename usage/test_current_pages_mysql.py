from datetime import timedelta
from uuid import uuid4

from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase

from .models import ActiveUsage, UsageAnomaly, UsageRecord


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CurrentUsagePagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.owner, self.owner_client = self.login("current-owner")
        self.leader, self.leader_client = self.login("current-leader")
        self.lab = Lab.objects.create(name="本地实验室", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        self.lead = LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        self.current = reverse("usage:current")
        self.monitor = reverse("usage:manage_list", args=(self.lab.pk,))

    def login(self, username):
        password = uuid4().hex
        user = User.objects.create_user(username=username, password=password)
        client = Client()
        self.assertEqual(client.post("/login/", {"username": username, "password": password}).status_code, 302)
        return user, client

    def make_usage(self, member, name, *, until=30, marker=True, finished=False):
        category, _ = EquipmentCategory.objects.get_or_create(lab=member.lab, name="光学")
        device = Equipment.objects.create(lab=member.lab, category=category, asset_code=name, name=name)
        start, end = self.now - timedelta(hours=1), self.now + timedelta(minutes=until)
        r = Reservation.objects.create(
            membership=member, equipment=device, start_at=start, end_at=end, effective_end_at=end,
            status=Reservation.Status.COMPLETED if finished else Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO, lab_name_snapshot=member.lab.name,
            equipment_name_snapshot=name,
        )
        usage = UsageRecord.objects.create(
            reservation=r, started_at=start, start_condition="NORMAL", ended_at=self.now if finished else None,
        )
        if marker:
            ActiveUsage.objects.create(usage=usage, equipment=device)
        return usage

    def test_personal_page_lists_only_own_actual_use_across_active_labs(self):
        mine = self.make_usage(self.member, "自己的设备")
        remote = Lab.objects.create(name="另一个实验室", created_by=self.owner)
        remote_member = LabMembership.objects.create(lab=remote, user=self.owner)
        self.make_usage(remote_member, "另一台设备")
        self.make_usage(self.lead, "他人的设备")
        self.make_usage(self.member, "历史设备", marker=False, finished=True)
        self.make_usage(self.member, "缺少占用标记", marker=False)
        response = self.owner_client.get(self.current)
        for label in ("自己的设备", "另一个实验室", "另一台设备", "剩余约 30 分钟", "设备仍在实际占用"):
            self.assertContains(response, label)
        for label in ("他人的设备", "历史设备", "缺少占用标记"):
            self.assertNotContains(response, label)
        self.assertContains(response, reverse("usage:my_detail", args=(self.lab.pk, mine.pk)))
        report_url = reverse("fault:report", args=(self.lab.pk,)) + f"?equipment_id={mine.reservation.equipment_id}"
        self.assertContains(response, report_url)
        scoped = self.owner_client.get(self.current, {"lab_id": self.lab.pk})
        self.assertContains(scoped, 'aria-current="page">我的当前使用')
        self.assertContains(scoped, "自己的设备")
        self.assertContains(scoped, "另一台设备")
        self.assertNotContains(scoped, "他人的设备")
        self.assertNotContains(scoped, "历史设备")
        for url in (reverse("usage:mine", args=(self.lab.pk,)), reverse("usage:my_history")):
            self.assertContains(self.owner_client.get(url), self.current)

    def test_reentry_and_archival_revoke_personal_current_links(self):
        previous = self.make_usage(self.member, "旧成员使用")
        self.member.status, self.member.active_marker = LabMembership.Status.ENDED, None
        self.member.save(update_fields=("status", "active_marker"))
        replacement = LabMembership.objects.create(lab=self.lab, user=self.owner)
        response = self.owner_client.get(self.current)
        self.assertNotContains(response, "旧成员使用")
        self.assertContains(response, "暂无已登记的当前占用")
        self.assertEqual(self.owner_client.get(reverse("usage:my_detail", args=(self.lab.pk, previous.pk))).status_code, 404)
        self.make_usage(replacement, "新成员使用")
        self.assertContains(self.owner_client.get(self.current), "新成员使用")
        Lab.objects.filter(pk=self.lab.pk).update(status=Lab.Status.ARCHIVED)
        self.assertNotContains(self.owner_client.get(self.current), "新成员使用")

    def test_manager_order_and_unsynchronized_overdue_are_read_only(self):
        normal = self.make_usage(self.lead, "正常使用", until=5)
        anomaly = self.make_usage(self.member, "异常使用", until=15)
        UsageRecord.objects.filter(pk=anomaly.pk).update(
            authorization_ended_at=self.now, authorization_end_reason=UsageAnomaly.Type.EQUIPMENT_FAULT,
        )
        UsageAnomaly.objects.create(usage=anomaly, anomaly_type=UsageAnomaly.Type.EQUIPMENT_FAULT,
                                    occurred_at=self.now, detail="不应展示的内部说明")
        overdue = self.make_usage(self.member, "未调度超时", until=0)
        response = self.leader_client.get(self.monitor)
        self.assertEqual([u.pk for u in response.context["page_obj"]], [overdue.pk, anomaly.pk, normal.pk])
        for label in ("超时未结束", "设备故障", "继续使用授权已终止", "设备仍在实际占用"):
            self.assertContains(response, label)
        self.assertNotContains(response, "不应展示的内部说明")
        self.assertFalse(UsageAnomaly.objects.filter(usage=overdue).exists())
        self.assertEqual(ActiveUsage.objects.count(), 3)
        self.assertEqual(self.owner_client.get(self.monitor).status_code, 403)

    def test_manager_sees_inconsistent_local_record_without_disposal_link(self):
        bad = self.make_usage(self.member, "缺失标记", marker=False)
        self.make_usage(self.member, "已结束", marker=False, finished=True)
        remote = Lab.objects.create(name="其他实验室", created_by=self.leader)
        remote_member = LabMembership.objects.create(lab=remote, user=self.owner)
        self.make_usage(remote_member, "其他实验室设备")
        response = self.leader_client.get(self.monitor)
        self.assertContains(response, "占用登记不一致")
        self.assertNotContains(response, reverse("usage:manage_detail", args=(self.lab.pk, bad.pk)))
        self.assertNotContains(response, "其他实验室设备")
        self.assertNotContains(response, "已结束")
