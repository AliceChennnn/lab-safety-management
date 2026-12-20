from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError, connection
from django.urls import reverse
from django.utils import timezone

from common.exceptions import ServiceUnavailable
from equipment.models import Equipment
from equipment.test_pages_mysql import EquipmentPagesMySQLTests
from fault.models import FaultReport
from org.models import Lab, LabMembership
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageRecord


class EquipmentDiscoveryMySQLTests(EquipmentPagesMySQLTests):
    def test_open_filter_and_detail_agree_with_workbench_on_unmarked_report(self):
        category = self.category()
        device = Equipment.objects.create(lab=self.lab, category=category, name="仪器", asset_code="BAD-MARK")
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        FaultReport.objects.create(equipment=device, reporter=member, occurrence_stage="OTHER", description="异常")
        url = self.root + "devices/"
        self.assertNotContains(self.member_client.get(url, {"booking": "open"}), device.asset_code)
        self.assertContains(self.member_client.get(url, {"booking": "closed"}), device.asset_code)
        detail_url = url + f"{device.pk}/"
        self.assertContains(self.member_client.get(detail_url), "预约开放：未开放")
        with patch("equipment.views.selectors.booking_open_equipment_in_lab", side_effect=DatabaseError("test")):
            self.assertContains(self.member_client.get(detail_url), "预约开放：暂无法确认")

    def test_search_filter_and_archived_detail(self):
        category = self.category()
        item = Equipment.objects.create(lab=self.lab, category=category, name="Laser", asset_code="ABC-42",
                                        model="M-XYZ", location="North bench")
        archived = Equipment.objects.create(lab=self.lab, category=category, name="Old", asset_code="OLD",
                                            status="ARCHIVED", booking_open=False)
        foreign = Lab.objects.create(name="Foreign", created_by=self.outside)
        foreign_category = self.category()
        Equipment.objects.create(lab=foreign, category=foreign_category, name="Laser Foreign", asset_code="F")
        url = self.root + "devices/"
        for query in (" Laser ", "BC-4", "XYZ", "North"):
            response = self.member_client.get(url, {"q": query, "category": category.pk,
                                                     "status": "AVAILABLE", "booking": "open"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([row["id"] for row in response.context["page_obj"]], [item.pk])
        self.assertNotContains(self.member_client.get(url), "Old")
        self.assertContains(self.member_client.get(url, {"status": "ARCHIVED"}), "Old")
        detail = self.member_client.get(url + f"{archived.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, "查询预约时段")
        self.assertNotContains(detail, "报告故障")
        self.assertEqual(self.outside_client.get(url + f"{item.pk}/").status_code, 404)
        self.assertEqual(self.member_client.get(url, {"status": "INVALID"}).status_code, 400)

    def test_occupation_privacy_pending_and_unknown(self):
        category = self.category()
        item = Equipment.objects.create(lab=self.lab, category=category, name="Device", asset_code="D")
        self.member.username = "private-occupant-872"
        self.member.save(update_fields=["username"])
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        owner = LabMembership.objects.get(lab=self.lab, user=self.owner)
        now = timezone.now()
        booking = Reservation.objects.create(membership=member, equipment=item, start_at=now,
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1), status="IN_USE",
            approval_method="AUTO", lab_name_snapshot="Lab", equipment_name_snapshot="Device")
        usage = UsageRecord.objects.create(reservation=booking, started_at=now, start_condition="NORMAL")
        marker = ActiveUsage.objects.create(equipment=item, usage=usage)
        request = QualificationRequest.objects.create(requested_by=self.owner, beneficiary_membership=owner,
            category=category, trainer="trainer", training_date=now.date(), training_evidence="private",
            expected_training_version=category.training_version)
        url = self.root + f"devices/{item.pk}/"
        page = self.other_client.get(url)
        self.assertContains(page, "有实际占用")
        self.assertContains(page, self.member.username)
        manager_url = reverse("usage:manage_detail", args=(self.lab.pk, usage.pk))
        self.assertContains(page, f'href="{manager_url}"')
        page = self.member_client.get(url)
        own_link = f'href="{reverse("usage:current")}"'
        main = page.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]
        self.assertIn(own_link, main)
        self.assertNotContains(page, "查看使用管理详情")
        viewer, viewer_client = self.login("viewer")
        LabMembership.objects.create(lab=self.lab, user=viewer)
        page = viewer_client.get(url)
        self.assertContains(page, "有实际占用")
        self.assertNotContains(page, self.member.username)
        self.assertNotContains(page, "查看使用管理详情")
        self.assertNotIn("own", page.context["occupation"])
        self.assertNotIn("usage_id", page.context["occupation"])
        main = page.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]
        self.assertNotIn(own_link, main)
        self.assertNotContains(page, f'href="{manager_url}"')
        page = self.owner_client.get(url)
        self.assertContains(page, f"/qualification-requests/{request.pk}/")
        self.assertNotContains(page, "申请资格</a>")
        request.status = QualificationRequest.Status.REJECTED
        request.save(update_fields=["status"])
        page = self.owner_client.get(url)
        self.assertContains(page, "查看最近资格申请")
        self.assertContains(page, "已驳回")
        form_page = self.owner_client.get(f"/labs/{self.lab.pk}/qualification-requests/new/", {"category": category.pk})
        self.assertEqual(str(form_page.context["form"]["category_id"].value()), str(category.pk))
        marker.delete()
        page = self.member_client.get(url)
        self.assertContains(page, "暂无法确认")
        ActiveUsage.objects.create(equipment=item, usage=usage)
        for error in (ServiceUnavailable(), DatabaseError("test")):
            def unavailable(execute, sql, params, many, context):
                if ActiveUsage._meta.db_table in sql:
                    raise error
                return execute(sql, params, many, context)

            with self.subTest(error=type(error).__name__), connection.execute_wrapper(unavailable):
                self.assertContains(self.member_client.get(url), "实际占用：暂无法确认")

    def test_current_qualification_is_scoped_by_membership_time_and_version(self):
        category = self.category()
        item = Equipment.objects.create(lab=self.lab, category=category, name="Device", asset_code="D")
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        now = timezone.now()
        grant = Qualification.objects.create(membership=member, category=category, granted_by=self.owner,
            trainer="trainer", training_date=now.date(), training_evidence="private", training_version=1,
            valid_from=now - timedelta(days=1), expires_at=now + timedelta(days=1),
            lab_name_snapshot="Lab", category_name_snapshot="category")
        url = self.root + f"devices/{item.pk}/"
        self.assertContains(self.member_client.get(url), "当前有效")
        self.assertNotContains(self.member_client.get(url), "private")
        self.assertContains(self.owner_client.get(url), "当前无有效资格")
        category.training_version = 2
        category.save(update_fields=["training_version"])
        self.assertContains(self.member_client.get(url), "当前无有效资格")
        category.training_version = 1
        category.save(update_fields=["training_version"])
        grant.expires_at = now - timedelta(seconds=1)
        grant.save(update_fields=["expires_at"])
        self.assertContains(self.member_client.get(url), "当前无有效资格")

    def test_filtered_pagination_preserves_scope_and_parameters(self):
        category = self.category()
        for n in range(21):
            Equipment.objects.create(lab=self.lab, category=category, name=f"Laser {n:02d}", asset_code=f"L{n}")
        url = self.root + "devices/"
        first = self.member_client.get(url, {"q": "Laser", "category": category.pk})
        self.assertEqual(first.context["page_obj"].paginator.count, 21)
        self.assertContains(first, "q=Laser")
        self.assertContains(first, f"category={category.pk}")
        second = self.member_client.get(url, {"q": "Laser", "category": category.pk, "page": 2})
        self.assertEqual(len(second.context["page_obj"]), 1)
        self.assertEqual(self.member_client.head(url, {"q": "Laser"}).status_code, 200)
