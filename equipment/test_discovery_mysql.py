import html
from datetime import timedelta
from unittest.mock import patch

from django.db import DatabaseError, connection
from django.urls import reverse
from django.utils import timezone
from django.test.utils import CaptureQueriesContext

from common.exceptions import ServiceUnavailable
from equipment.models import Equipment, EquipmentCategory
from equipment.occupation import occupation_by_equipment
from equipment.test_pages_mysql import EquipmentPagesMySQLTests
from fault.models import ActiveFault, FaultReport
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

    def test_search_treats_sql_special_characters_as_literal_text_within_lab(self):
        local = self.category()
        foreign_lab = Lab.objects.create(name="Foreign optics lab", created_by=self.outside)
        foreign = EquipmentCategory.objects.create(lab=foreign_lab, name="Optics")
        name = "O'Brien 50% UV_A"
        match = Equipment.objects.create(lab=self.lab, category=local, name=name, asset_code="OPT-1")
        Equipment.objects.create(lab=self.lab, category=local, name="OBrien 500 UVXA", asset_code="OPT-2")
        Equipment.objects.create(lab=foreign_lab, category=foreign, name=name, asset_code="OPT-3",
                                 location="Annex 80%")

        for query, expected in (("O'Brien", [match.pk]), ("50%", [match.pk]),
                                ("UV_A", [match.pk]), (name, [match.pk]), ("80%", [])):
            with self.subTest(query=query):
                response = self.member_client.get(self.root + "devices/", {"q": query})
                self.assertEqual(response.status_code, 200)
                page = response.context["page_obj"]
                self.assertEqual(page.paginator.count, len(expected))
                self.assertEqual([row["id"] for row in page], expected)

    def test_search_passes_quoted_term_to_mysql_as_a_bound_parameter(self):
        term = "O'Brien optics"
        patterns = []

        def observe_query(execute, sql, params, many, context):
            if " LIKE " in sql.upper() and Equipment._meta.db_table in sql:
                self.assertNotIn(term, sql)
                patterns.extend(value for value in (params or ()) if value == f"%{term}%")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe_query):
            response = self.member_client.get(self.root + "devices/", {"q": term})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(patterns, "Expected the equipment search term in the database parameters")

    def test_sqli_03_special_search_intersects_all_equipment_filters(self):
        """SQLI-03: special LIKE/SQL text remains a literal search intersection."""
        self.assert_innodb_tables(Equipment, EquipmentCategory, Lab, LabMembership)
        special = "O'R\"illy \\ 50%_UV -- SELECT"
        category = self.category()
        other_category = EquipmentCategory.objects.create(lab=self.lab, name="Other optics")
        target = Equipment.objects.create(
            lab=self.lab, category=category, name=f"Target {special}", asset_code="SQLI03-TARGET",
            model="M-50%_A", location="Bench \\ --", status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        search_miss = Equipment.objects.create(
            lab=self.lab, category=category, name="Plain calibrated laser", asset_code="SQLI03-NO-Q",
            status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        category_miss = Equipment.objects.create(
            lab=self.lab, category=other_category, name=f"Wrong category {special}",
            asset_code="SQLI03-NO-CATEGORY", status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        # The database invariant equip_open_only_when_available forces a non-AVAILABLE
        # device to have booking_open=False; this fixture isolates the explicit status filter.
        health_miss = Equipment.objects.create(
            lab=self.lab, category=category, name=f"Unhealthy {special}", asset_code="SQLI03-NO-HEALTH",
            status=Equipment.Status.SUSPECTED_FAULT, booking_open=False,
        )
        booking_miss = Equipment.objects.create(
            lab=self.lab, category=category, name=f"Closed booking {special}", asset_code="SQLI03-NO-BOOKING",
            status=Equipment.Status.AVAILABLE, booking_open=False,
        )
        effective_health_miss = Equipment.objects.create(
            lab=self.lab, category=category, name=f"Open fault health {special}",
            asset_code="SQLI03-OPEN-FAULT", status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        member_membership = LabMembership.objects.get(lab=self.lab, user=self.member)
        open_fault = FaultReport.objects.create(
            equipment=effective_health_miss, reporter=member_membership,
            description="SQLI-03 open fault", occurrence_stage="OTHER", reported_at=timezone.now(),
        )
        ActiveFault.objects.create(equipment=effective_health_miss, fault=open_fault)
        foreign_lab = Lab.objects.create(name="Foreign SQLI03 lab", created_by=self.outside)
        foreign_category = EquipmentCategory.objects.create(lab=foreign_lab, name="Foreign optics")
        foreign_device = Equipment.objects.create(
            lab=foreign_lab, category=foreign_category, name=f"Foreign {special}",
            asset_code="SQLI03-FOREIGN", status=Equipment.Status.AVAILABLE, booking_open=True,
        )

        before_rows = list(Equipment.objects.order_by("pk").values_list(
            "lab_id", "category_id", "asset_code", "name", "status", "booking_open",
        ))
        response = self.member_client.get(self.root + "devices/", {
            "q": special,
            "category": category.pk,
            "status": "AVAILABLE",
            "booking": "open",
        })

        self.assertEqual(response.status_code, 200)
        page = response.context["page_obj"]
        self.assertEqual(page.paginator.count, 1)
        self.assertEqual([row["id"] for row in page], [target.pk])
        self.assertContains(response, target.asset_code)
        for excluded in (
            search_miss, category_miss, health_miss, booking_miss, effective_health_miss, foreign_device,
        ):
            self.assertNotContains(response, excluded.asset_code)

        fault_response = self.member_client.get(self.root + "devices/", {
            "q": special,
            "category": category.pk,
            "status": Equipment.Status.SUSPECTED_FAULT,
            "booking": "closed",
        })
        self.assertEqual(fault_response.status_code, 200)
        fault_page = fault_response.context["page_obj"]
        self.assertEqual(fault_page.paginator.count, 1)
        self.assertEqual([row["id"] for row in fault_page], [health_miss.pk])
        self.assertContains(fault_response, health_miss.asset_code)
        for excluded in (
            target, search_miss, category_miss, booking_miss, effective_health_miss, foreign_device,
        ):
            self.assertNotContains(fault_response, excluded.asset_code)

        self.assertEqual(
            list(Equipment.objects.order_by("pk").values_list(
                "lab_id", "category_id", "asset_code", "name", "status", "booking_open",
            )),
            before_rows,
        )
        target.refresh_from_db()
        self.assertEqual((target.status, target.booking_open), (Equipment.Status.AVAILABLE, True))

    def test_sqli_04_cross_lab_direct_list_access_denied_with_matching_search(self):
        """SQLI-04: a lab member cannot search another lab's equipment list directly."""
        special = "O'R\"illy \\ 50%_UV -- SELECT"
        plain_name_marker = "SQLI04-PLAIN-NAME"
        foreign_lab = Lab.objects.create(name="Foreign SQLI04 lab", created_by=self.outside)
        foreign_category = EquipmentCategory.objects.create(lab=foreign_lab, name="Foreign SQLI04 optics")
        foreign_device = Equipment.objects.create(
            lab=foreign_lab, category=foreign_category,
            name=f"{plain_name_marker} Foreign target {special}",
            asset_code="SQLI04-FOREIGN", status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        foreign_url = f"/labs/{foreign_lab.pk}/equipment/devices/"

        self.assertFalse(self.member.is_staff)
        self.assertFalse(self.member.is_superuser)
        self.assertFalse(LabMembership.objects.filter(lab=foreign_lab, user=self.member).exists())
        before_rows = list(Equipment.objects.order_by("pk").values_list(
            "lab_id", "category_id", "asset_code", "name", "status", "booking_open",
        ))

        denied = self.member_client.get(foreign_url, {"q": special})
        # Existing page contract hides an unauthorized lab resource as 404.
        self.assertEqual(denied.status_code, 404)
        denied_body = html.unescape(denied.content.decode("utf-8", errors="replace"))
        self.assertNotIn(foreign_device.asset_code, denied_body)
        self.assertNotIn(foreign_device.name, denied_body)
        self.assertNotIn(plain_name_marker, denied_body)
        self.assertNotIn(foreign_category.name, denied_body)

        LabMembership.objects.create(lab=foreign_lab, user=self.outside, role="LEADER")
        allowed = self.outside_client.get(foreign_url, {"q": special})
        self.assertEqual(allowed.status_code, 200)
        page = allowed.context["page_obj"]
        self.assertEqual(page.paginator.count, 1)
        self.assertEqual([row["id"] for row in page], [foreign_device.pk])
        self.assertContains(allowed, foreign_device.asset_code)
        allowed_body = html.unescape(allowed.content.decode("utf-8", errors="replace"))
        self.assertIn(plain_name_marker, allowed_body)
        self.assertIn(foreign_device.name, allowed_body)
        self.assertIn(foreign_category.name, allowed_body)
        self.assertEqual(
            list(Equipment.objects.order_by("pk").values_list(
                "lab_id", "category_id", "asset_code", "name", "status", "booking_open",
            )),
            before_rows,
        )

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
        list_url = self.root + "devices/"
        page = self.other_client.get(url)
        self.assertContains(page, "有实际占用")
        self.assertContains(page, self.member.username)
        manager_url = reverse("usage:manage_detail", args=(self.lab.pk, usage.pk))
        self.assertContains(page, f'href="{manager_url}"')
        leader_list = self.other_client.get(list_url)
        self.assertContains(leader_list, "有实际占用")
        self.assertNotContains(leader_list, self.member.username)
        page = self.member_client.get(url)
        own_link = f'href="{reverse("usage:current")}"'
        main = page.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]
        self.assertIn(own_link, main)
        self.assertNotContains(page, "查看使用管理详情")
        self.assertNotContains(page, "当前使用者")
        member_list = self.member_client.get(list_url)
        self.assertContains(member_list, "有实际占用")
        self.assertNotContains(member_list, "查看使用管理详情")
        self.assertNotContains(member_list, f"/usages/{usage.pk}/")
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
        viewer_list = viewer_client.get(list_url)
        self.assertContains(viewer_list, "有实际占用")
        self.assertNotContains(viewer_list, self.member.username)
        self.assertNotContains(viewer_list, f"/usages/{usage.pk}/")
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
                self.assertContains(self.member_client.get(list_url), "暂无法确认")

    def test_inconsistent_occupation_and_authorization_end(self):
        category = self.category()
        item = Equipment.objects.create(lab=self.lab, category=category, name="Device", asset_code="D")
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        now = timezone.now()
        booking = Reservation.objects.create(membership=member, equipment=item, start_at=now,
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1), status="IN_USE",
            approval_method="AUTO", lab_name_snapshot="Lab", equipment_name_snapshot="Device")
        usage = UsageRecord.objects.create(reservation=booking, started_at=now, start_condition="NORMAL",
                                           authorization_ended_at=now, authorization_end_reason="OVERDUE")
        marker = ActiveUsage.objects.create(equipment=item, usage=usage)
        list_url, detail_url = self.root + "devices/", self.root + f"devices/{item.pk}/"
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "有实际占用")
        booking.effective_end_at = now + timedelta(minutes=30)
        booking.save(update_fields=["effective_end_at"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        booking.effective_end_at = booking.end_at
        booking.save(update_fields=["effective_end_at"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "有实际占用")
        other = Reservation.objects.create(membership=member, equipment=item, start_at=now,
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1), status="IN_USE",
            approval_method="AUTO", lab_name_snapshot="Lab", equipment_name_snapshot="Device")
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        other.delete()
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "有实际占用")
        spare_booking = Reservation.objects.create(membership=member, equipment=item, start_at=now,
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1), status="CANCELLED",
            approval_method="AUTO", lab_name_snapshot="Lab", equipment_name_snapshot="Device")
        spare_usage = UsageRecord.objects.create(reservation=spare_booking, started_at=now,
                                                start_condition="NORMAL")
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        spare_usage.delete()
        spare_booking.delete()
        other_category = EquipmentCategory.objects.create(lab=self.lab, name="Other", requires_qualification=False)
        other_item = Equipment.objects.create(lab=self.lab, category=other_category, name="Other Device",
                                              asset_code="D2")
        other_booking = Reservation.objects.create(membership=member, equipment=other_item, start_at=now,
            end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1), status="IN_USE",
            approval_method="AUTO", lab_name_snapshot="Lab", equipment_name_snapshot="Other Device")
        other_usage = UsageRecord.objects.create(reservation=other_booking, started_at=now,
                                                start_condition="NORMAL")
        marker.usage = other_usage
        marker.save(update_fields=["usage"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        marker.usage = usage
        marker.save(update_fields=["usage"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "有实际占用")
        marker.delete()
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        ActiveUsage.objects.create(equipment=item, usage=usage)
        usage.ended_at = now + timedelta(minutes=1)
        usage.save(update_fields=["ended_at"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "暂无法确认")
        foreign = Lab.objects.create(name="Foreign", created_by=self.outside)
        foreign_category = EquipmentCategory.objects.create(lab=foreign, name="Foreign Cat",
                                                            requires_qualification=False)
        foreign_item = Equipment.objects.create(lab=foreign, category=foreign_category,
                                                name="Foreign Device", asset_code="FD")
        foreign_member = LabMembership.objects.create(lab=foreign, user=self.outside, role="LEADER")
        foreign_booking = Reservation.objects.create(membership=foreign_member, equipment=foreign_item,
            start_at=now, end_at=now + timedelta(hours=1), effective_end_at=now + timedelta(hours=1),
            status="IN_USE", approval_method="AUTO", lab_name_snapshot="Foreign",
            equipment_name_snapshot="Foreign Device")
        foreign_usage = UsageRecord.objects.create(reservation=foreign_booking, started_at=now,
                                                   start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=foreign_item, usage=foreign_usage)
        projected = occupation_by_equipment(lab_id=self.lab.pk, equipment_ids=[foreign_item.pk],
                                            user_id=self.outside.pk, leader=True)
        self.assertEqual(projected[foreign_item.pk], {"state": "unknown"})
        self.assertEqual(self.member_client.get(list_url + f"{foreign_item.pk}/").status_code, 404)
        self.assertNotContains(self.member_client.get(list_url), "Foreign Device")

    def test_current_qualification_is_scoped_by_membership_time_and_version(self):
        category = self.category()
        item = Equipment.objects.create(lab=self.lab, category=category, name="Device", asset_code="D")
        exempt_category = EquipmentCategory.objects.create(lab=self.lab, name="Simple",
                                                           requires_qualification=False)
        exempt_item = Equipment.objects.create(lab=self.lab, category=exempt_category,
                                               name="Simple Device", asset_code="S")
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        now = timezone.now()
        grant = Qualification.objects.create(membership=member, category=category, granted_by=self.owner,
            trainer="trainer", training_date=now.date(), training_evidence="private", training_version=1,
            valid_from=now - timedelta(days=1), expires_at=now + timedelta(days=1),
            lab_name_snapshot="Lab", category_name_snapshot="category")
        url = self.root + f"devices/{item.pk}/"
        list_url = self.root + "devices/"
        self.assertContains(self.member_client.get(url), "当前有效")
        self.assertNotContains(self.member_client.get(url), "private")
        self.assertContains(self.member_client.get(list_url), "当前有效")
        self.assertContains(self.owner_client.get(url), "当前无有效资格")
        self.assertContains(self.owner_client.get(list_url), "当前无有效资格")
        exempt_detail = self.member_client.get(self.root + f"devices/{exempt_item.pk}/")
        self.assertContains(exempt_detail, "本人资格：")
        self.assertContains(exempt_detail, "无需资格")
        self.assertContains(self.member_client.get(list_url), "无需资格")
        category.training_version = 2
        category.save(update_fields=["training_version"])
        self.assertContains(self.member_client.get(url), "当前无有效资格")
        self.assertContains(self.member_client.get(list_url), "当前无有效资格")
        self.assertNotContains(self.member_client.get(list_url), "当前有效")
        category.training_version = 1
        category.save(update_fields=["training_version"])
        grant.expires_at = now - timedelta(seconds=1)
        grant.save(update_fields=["expires_at"])
        expired_page = self.member_client.get(url)
        self.assertContains(expired_page, "当前无有效资格")
        self.assertContains(expired_page, reverse("qualification:my_history"))
        self.assertContains(expired_page, "请联系本实验室负责人")
        self.assertNotContains(expired_page, "申请该类别资格")
        self.assertContains(self.member_client.get(list_url), "当前无有效资格")
        self.assertNotContains(self.member_client.get(list_url), "当前有效")

    def test_booking_open_effective_state_uses_status_flag_and_open_fault_marker(self):
        category = self.category(requires=False)
        item = Equipment.objects.create(lab=self.lab, category=category, name="Open Device", asset_code="OPEN")
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        list_url, detail_url = self.root + "devices/", self.root + f"devices/{item.pk}/"
        for url in (list_url, detail_url):
            page = self.member_client.get(url)
            self.assertTrue(page.context["open_for_booking"] if url == detail_url else page.context["page_obj"][0]["booking_open_effective"])
            self.assertContains(page, "已开放</span>")
        report = FaultReport.objects.create(equipment=item, reporter=member, description="leak",
            occurrence_stage="OTHER", reported_at=timezone.now())
        fault_marker = ActiveFault.objects.create(equipment=item, fault=report)
        for url in (list_url, detail_url):
            page = self.member_client.get(url)
            self.assertFalse(page.context["open_for_booking"] if url == detail_url else page.context["page_obj"][0]["booking_open_effective"])
            self.assertContains(page, "未开放</span>")
        filtered_open = self.member_client.get(list_url, {"booking": "open"})
        self.assertNotIn(item.pk, [row["id"] for row in filtered_open.context["page_obj"]])
        filtered_closed = self.member_client.get(list_url, {"booking": "closed"})
        self.assertIn(item.pk, [row["id"] for row in filtered_closed.context["page_obj"]])
        fault_marker.delete()
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "未开放</span>")
        report.delete()
        for url in (list_url, detail_url):
            page = self.member_client.get(url)
            self.assertTrue(page.context["open_for_booking"] if url == detail_url else page.context["page_obj"][0]["booking_open_effective"])
            self.assertContains(page, "已开放</span>")
        item.booking_open = False
        item.save(update_fields=["booking_open"])
        for url in (list_url, detail_url):
            self.assertContains(self.member_client.get(url), "未开放</span>")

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

    def test_both_ends_of_misplaced_historical_markers_agree_on_list_and_detail(self):
        category = self.category(requires=False)
        first, second = [Equipment.objects.create(lab=self.lab, category=category, name=code, asset_code=code)
                         for code in ("01", "02")]
        member = LabMembership.objects.get(lab=self.lab, user=self.member)
        end = timezone.now()
        start = end - timedelta(hours=1)
        fault = FaultReport.objects.create(equipment=first, reporter=member, occurrence_stage="OTHER",
                                           status="RESOLVED", closed_at=end)
        ActiveFault.objects.create(equipment=second, fault=fault)
        booking = Reservation.objects.create(equipment=first, membership=member, start_at=start, end_at=end,
                                             effective_end_at=end, status="COMPLETED", approval_method="AUTO",
                                             lab_name_snapshot="Lab", equipment_name_snapshot=first.name)
        ended = UsageRecord.objects.create(reservation=booking, started_at=start, ended_at=end,
                                           start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=second, usage=ended)
        url = self.root + "devices/"
        self.assertEqual(len(self.member_client.get(url, {"booking": "open"}).context["page_obj"]), 0)
        rows = list(self.member_client.get(url, {"booking": "closed"}).context["page_obj"])
        self.assertEqual([row["id"] for row in rows], [first.pk, second.pk])
        for row in rows:
            self.assertFalse(row["booking_open_effective"])
            self.assertEqual(row["occupation"], {"state": "unknown"})
            detail = self.member_client.get(url + f"{row['id']}/")
            self.assertContains(detail, "预约开放：未开放")
            self.assertContains(detail, "实际占用：暂无法确认")

    def test_list_projection_uses_bounded_queries_and_table_statuses(self):
        for n in range(20):
            category = EquipmentCategory.objects.create(lab=self.lab, name=f"类别{n:02}", requires_qualification=n > 0)
            Equipment.objects.create(lab=self.lab, category=category, name=f"Laser {n:02d}", asset_code=f"L{n}")
        url = self.root + "devices/"
        with CaptureQueriesContext(connection) as one:
            single = self.member_client.get(url, {"q": "Laser 00"})
        with CaptureQueriesContext(connection) as many:
            page = self.member_client.get(url, {"q": "Laser"})
        self.assertEqual(single.status_code, 200)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(many), len(one))
        self.assertContains(page, 'class="data-table equipment-table"')
        for value in ('class="table-wrap"', "card filter-bar", 'class="status',
                      "健康状态", "预约开放", "实际占用", "本人资格", "无需资格",
                      "无实际占用", "已开放", "当前无有效资格"):
            self.assertContains(page, value)
