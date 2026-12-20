"""Targeted MySQL regression tests for PR #81 review remediation."""

from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.http import QueryDict
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.exceptions import InvalidInput
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .page_forms import ReservationForm
from .prefill import create_prefill_url, parse_prefill_query
from .recommendations import recommend_for_blocked_start


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ReservationReviewRemediationMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.member_user, self.member_client = self._login("review-member")
        self.other_user, self.other_client = self._login("review-private-booker")
        outsider, self.outside_client = self._login("review-outsider")
        self.lab = Lab.objects.create(name="Review Lab", created_by=self.member_user)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.member_user)
        self.other_member = LabMembership.objects.create(lab=self.lab, user=self.other_user)
        self.other_lab = Lab.objects.create(name="Review Other Lab", created_by=outsider)
        LabMembership.objects.create(lab=self.other_lab, user=outsider)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Review Category", requires_qualification=False,
        )
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="REVIEW-1",
            name="Review Device", location="Room A",
        )
        self.spare = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="REVIEW-2",
            name="Review Spare", location="Room B",
        )

    def _login(self, username):
        secret = uuid4().hex
        user = User.objects.create_user(username=username, password=secret)
        client = Client(enforce_csrf_checks=True)
        client.get("/login/")
        self.assertEqual(self._post(client, "/login/", username=username, password=secret).status_code, 302)
        return user, client

    @staticmethod
    def _post(client, url, **data):
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        return client.post(url, {"csrfmiddlewaretoken": token, **data})

    @staticmethod
    def _fmt(value):
        return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")

    @staticmethod
    def _future_interval(days=2, hour=10):
        base = (timezone.localtime(timezone.now()) + timedelta(days=days)).replace(
            hour=hour, minute=0, second=0, microsecond=0,
        )
        return base, base + timedelta(hours=1)

    def _url(self, name, equipment=None):
        return reverse(name, args=(self.lab.pk, (equipment or self.equipment).pk))

    def _reserve(self, equipment, membership, start, end, *, status=Reservation.Status.APPROVED, slots=True):
        reservation = Reservation.objects.create(
            membership=membership, equipment=equipment, start_at=start, end_at=end,
            effective_end_at=end, status=status, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=equipment.name,
        )
        if slots:
            total = int((end - start).total_seconds() // 1800)
            for index in range(total):
                ReservationSlot.objects.create(
                    reservation=reservation, equipment=equipment,
                    slot_start=start + timedelta(minutes=30 * index),
                )
        return reservation

    def test_malformed_and_impossible_dates_are_rejected_without_500(self):
        create_url = self._url("reservation:create")
        availability_url = self._url("reservation:availability")
        for value in (
            "2026-02-30", "2025-02-29", "2026-13-01", "2026-00-10",
            "2026-01-00", "2026-01-32", "not-a-date", "9999-12-31", "0001-01-01",
        ):
            with self.subTest(date=value):
                week = self.member_client.get(self._url("reservation:week"), {"week": value})
                self.assertEqual(week.status_code, 400)

        for start_raw, end_raw in (
            ("2026-02-30T10:00:00+08:00", "2026-02-30T11:00:00+08:00"),
            ("2025-02-29T10:00:00+08:00", "2025-02-29T11:00:00+08:00"),
            ("2026-13-01T10:00:00+08:00", "2026-13-01T11:00:00+08:00"),
            ("2026-01-01T25:00:00+08:00", "2026-01-01T26:00:00+08:00"),
            ("2026-01-01T10:60:00+08:00", "2026-01-01T11:60:00+08:00"),
            ("2026-01-01T10:00:00+25:00", "2026-01-01T11:00:00+25:00"),
            ("9999-12-31T23:59:59-23:59", "9999-12-31T23:59:59-23:59"),
            ("0001-01-01T00:00:00+08:00", "0001-01-01T01:00:00+08:00"),
            ("2026-01-01T10:00", "2026-01-01T10:00"),
        ):
            with self.subTest(start=start_raw, end=end_raw):
                prefill = self.member_client.get(create_url, {"start_at": start_raw, "end_at": end_raw})
                self.assertEqual(prefill.status_code, 400)
                availability = self.member_client.get(
                    availability_url, {"start_at": start_raw, "end_at": end_raw},
                )
                self.assertEqual(availability.status_code, 200)
                self.assertNotContains(availability, "该时段无预约占用")
                self.assertNotContains(availability, "该时段已有预约占用")
                with self.assertRaises(InvalidInput):
                    parse_prefill_query(QueryDict(f"start_at={start_raw}&end_at={end_raw}"))

        for raw in ("2026-02-30T10:00", "2025-02-29T10:00", "2026-01-01T25:00", "2026-01-01T10:60"):
            with self.subTest(week=raw):
                self.assertEqual(self.member_client.get(self._url("reservation:week"), {"week": raw}).status_code, 400)

    def test_slot_selection_order_duplicate_and_invalid_values_are_strict(self):
        base, end = self._future_interval()
        url = self._url("reservation:create")
        first, second = base, base + timedelta(minutes=30)
        payloads = (
            f"{self._fmt(second)},{self._fmt(first)}",
            f"{self._fmt(first)},{self._fmt(first)}",
            f"{self._fmt(first)},{self._fmt(first + timedelta(hours=1))}",
            "2026-02-30T10:00,2026-02-30T10:30",
            "2026-01-01T25:00,2026-01-01T25:30",
            "2026-01-01T10:00:00+08:00,2026-01-01T10:30:00+25:00",
        )
        for slot_starts in payloads:
            with self.subTest(slot_starts=slot_starts):
                response = self._post(
                    self.member_client, url,
                    start_at=self._fmt(first), end_at=self._fmt(second),
                    slot_starts=slot_starts,
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Reservation.objects.filter(equipment=self.equipment).exists())

        accepted = self._post(
            self.member_client, url,
            start_at=self._fmt(first), end_at=self._fmt(end),
            slot_starts=f"{self._fmt(first)},{self._fmt(second)}",
        )
        self.assertEqual(accepted.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.equipment, membership=self.member, start_at=first, end_at=end,
        ).exists())

    def test_failed_week_submission_drops_slot_starts_and_allows_manual_resubmit(self):
        base, end = self._future_interval()
        self._reserve(self.equipment, self.other_member, base, end)
        first = self._post(
            self.member_client, self._url("reservation:create"),
            start_at=self._fmt(base), end_at=self._fmt(end),
            slot_starts=f"{self._fmt(base)},{self._fmt(base + timedelta(minutes=30))}",
        )
        self.assertEqual(first.status_code, 409)
        self.assertNotContains(first, 'name="slot_starts"', status_code=409)
        self.assertContains(first, "已保留所选时段", status_code=409)
        manual_start = base + timedelta(hours=1)
        manual_end = manual_start + timedelta(hours=1)
        manual = self._post(
            self.member_client, self._url("reservation:create"),
            start_at=self._fmt(manual_start), end_at=self._fmt(manual_end),
        )
        self.assertEqual(manual.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.equipment, membership=self.member,
            start_at=manual_start, end_at=manual_end,
        ).exists())

        invalid_slots = self._post(
            self.member_client, self._url("reservation:create", self.spare),
            start_at=self._fmt(base), end_at=self._fmt(end),
            slot_starts=f"{self._fmt(base)},{self._fmt(end)}",
        )
        self.assertEqual(invalid_slots.status_code, 400)
        self.assertContains(invalid_slots, "连续的 30 分钟", status_code=400)
        self.assertNotContains(invalid_slots, 'name="slot_starts"', status_code=400)
        manual_spare_start = base + timedelta(hours=2)
        manual_spare_end = manual_spare_start + timedelta(minutes=30)
        manual_spare = self._post(
            self.member_client, self._url("reservation:create", self.spare),
            start_at=self._fmt(manual_spare_start), end_at=self._fmt(manual_spare_end),
        )
        self.assertEqual(manual_spare.status_code, 302)

        ordinary_get = self.member_client.get(self._url("reservation:create"))
        self.assertNotContains(ordinary_get, 'name="slot_starts"')
        self.assertContains(ordinary_get, "确认预约")
        self.assertContains(ordinary_get, "正式提交预约")
        free_start = base + timedelta(days=1)
        free_end = free_start + timedelta(minutes=30)
        availability = self.member_client.get(self._url("reservation:availability"), {
            "start_at": self._fmt(free_start), "end_at": self._fmt(free_end),
        })
        self.assertContains(availability, "下一步：确认预约")

    def test_recommendation_approval_mode_and_distinct_empty_or_unavailable_messages(self):
        base, end = self._future_interval()
        self._reserve(self.equipment, self.other_member, base, end)
        data = {"start_at": self._fmt(base), "end_at": self._fmt(end)}
        auto = self._post(self.member_client, self._url("reservation:create"), **data)
        self.assertEqual(auto.status_code, 409)
        self.assertContains(auto, "看同类设备", status_code=409)
        self.assertContains(auto, "审批方式：自动审批", status_code=409)
        self.assertContains(auto, self.spare.name, status_code=409)

        self.other_member.role = LabMembership.Role.LEADER
        self.other_member.save(update_fields=["role"])
        EquipmentCategory.objects.filter(pk=self.category.pk).update(
            approval_mode=EquipmentCategory.ApprovalMode.MANUAL,
        )
        manual = self._post(self.member_client, self._url("reservation:create"), **data)
        self.assertEqual(manual.status_code, 409)
        self.assertContains(manual, "审批方式：人工审批", status_code=409)

        Equipment.objects.filter(pk=self.spare.pk).update(booking_open=False)
        empty_message = "当前没有符合条件的同类设备，可返回设备列表查看其他设备或稍后再试。"
        empty = self._post(self.member_client, self._url("reservation:create"), **data)
        self.assertEqual(empty.status_code, 409)
        self.assertContains(empty, empty_message, status_code=409)
        self.assertNotContains(empty, "推荐查询暂时不可用", status_code=409)
        empty_availability = self.member_client.get(self._url("reservation:availability"), data)
        self.assertEqual(empty_availability.status_code, 200)
        self.assertContains(empty_availability, "该时段已有预约占用")
        self.assertContains(empty_availability, empty_message)
        self.assertNotContains(empty_availability, "推荐查询暂时不可用")

        Equipment.objects.filter(pk=self.spare.pk).update(booking_open=True)
        unavailable_message = "暂时无法查询同类设备（推荐查询暂时不可用），仍可修改时段。"
        with patch("reservation.views.recommend_for_reservation_conflict", side_effect=OperationalError("down")):
            unavailable = self._post(self.member_client, self._url("reservation:create"), **data)
        self.assertEqual(unavailable.status_code, 409)
        self.assertContains(unavailable, unavailable_message, status_code=409)
        self.assertNotContains(unavailable, "当前没有符合条件的同类设备", status_code=409)
        with patch("reservation.views.recommend_for_reservation_conflict", side_effect=OperationalError("down")):
            unavailable_availability = self.member_client.get(self._url("reservation:availability"), data)
        self.assertEqual(unavailable_availability.status_code, 200)
        self.assertContains(unavailable_availability, unavailable_message)
        self.assertNotContains(unavailable_availability, "当前没有符合条件的同类设备")

    def test_extreme_time_conversion_in_reservation_form_returns_safe_400(self):
        base, end = self._future_interval()
        slot_starts = f"{self._fmt(base)},{self._fmt(base + timedelta(minutes=30))}"
        extreme_cases = (
            ("start_at", "0001-01-01T00:00:00+14:00", self._fmt(end)),
            ("end_at", self._fmt(base), "9999-12-31T23:59:59-23:59"),
        )
        for field_name, start_raw, end_raw in extreme_cases:
            with self.subTest(field=field_name):
                form = ReservationForm({
                    "start_at": start_raw, "end_at": end_raw, "slot_starts": slot_starts,
                })
                self.assertFalse(form.is_valid())
                self.assertIn(field_name, form.errors)
                self.assertIn("预约时间无效。", form.errors[field_name])
                response = self._post(
                    self.member_client, self._url("reservation:create"),
                    start_at=start_raw, end_at=end_raw, slot_starts=slot_starts,
                )
                self.assertEqual(response.status_code, 400)
                self.assertContains(response, "预约时间无效。", status_code=400)
                self.assertNotContains(response, "Traceback", status_code=400)

        normal = self._post(
            self.member_client, self._url("reservation:create"),
            start_at=self._fmt(base), end_at=self._fmt(end), slot_starts=slot_starts,
        )
        self.assertEqual(normal.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.equipment, membership=self.member, start_at=base, end_at=end,
        ).exists())

    def test_blocked_start_recommendation_reaches_prefilled_create_page_and_submits(self):
        now = self._future_interval(days=1, hour=10)[0]
        reservation = self._reserve(self.equipment, self.member, now, now + timedelta(hours=1), slots=False)
        blocker = self._reserve(
            self.equipment, self.other_member,
            now - timedelta(minutes=30), now + timedelta(hours=1),
            status=Reservation.Status.IN_USE, slots=False,
        )
        usage = UsageRecord.objects.create(
            reservation=blocker, started_at=blocker.start_at, start_condition="NORMAL",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        recommended = recommend_for_blocked_start(
            user_id=self.member_user.pk, lab_id=self.lab.pk, reservation_id=reservation.pk, now=now,
        )
        self.assertEqual([item.equipment_id for item in recommended], [self.spare.pk])
        link = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=self.spare.pk,
            start_at=recommended[0].start_at, end_at=recommended[0].end_at,
        )
        page = self.member_client.get(link)
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["prefill"])
        self.assertContains(page, f'value="{self._fmt(now)}"')
        submitted = self._post(
            self.member_client, self._url("reservation:create", self.spare),
            start_at=self._fmt(now), end_at=self._fmt(now + timedelta(hours=1)),
        )
        self.assertEqual(submitted.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.spare, membership=self.member, start_at=now,
        ).exists())
        self.assertTrue(Reservation.objects.filter(pk=reservation.pk).exists())
        self.assertEqual(UsageRecord.objects.filter(pk=usage.pk).count(), 1)