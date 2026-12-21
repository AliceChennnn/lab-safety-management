from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import OperationalError
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from leave.models import LeaveRequest
from org.models import Lab, LabMembership
from qualification.models import Qualification
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Reservation, ReservationSlot
from .prefill import create_prefill_url
from .recommendations import recommend_for_blocked_start
from .weekly import build_week_projection


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ReservationWeekPagesMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.member_user, self.member_client = self._login("week-member")
        self.other_user, self.other_client = self._login("week-private-booker")
        outsider, self.outside_client = self._login("week-outsider")
        self.lab = Lab.objects.create(name="Week Lab", created_by=self.member_user)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.member_user)
        self.other_member = LabMembership.objects.create(lab=self.lab, user=self.other_user)
        self.other_lab = Lab.objects.create(name="Other Lab", created_by=outsider)
        LabMembership.objects.create(lab=self.other_lab, user=outsider)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Week Category", requires_qualification=False,
        )
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="WEEK-1",
            name="Week Device", location="Room A",
        )
        self.other_equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="WEEK-2",
            name="Alternative Device", location="Room B",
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
    def _at(year, month, day, hour, minute=0):
        return timezone.make_aware(datetime(year, month, day, hour, minute))

    @staticmethod
    def _fmt(value):
        return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")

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

    def _week_url(self, equipment=None, lab=None):
        return reverse("reservation:week", args=((lab or self.lab).pk, (equipment or self.equipment).pk))

    def _create_url(self, equipment=None, lab=None):
        return reverse("reservation:create", args=((lab or self.lab).pk, (equipment or self.equipment).pk))

    @staticmethod
    def _cells(response):
        return {
            cell["start_value"]: cell
            for row in response.context["rows"]
            for cell in row["cells"]
        }

    def test_week_matches_real_reservations_boundaries_and_keeps_booker_private(self):
        now = self._at(2026, 12, 21, 10, 7)
        first = self._reserve(
            self.equipment, self.other_member,
            self._at(2026, 12, 22, 10), self._at(2026, 12, 22, 11),
        )
        cross_week = self._reserve(
            self.equipment, self.other_member,
            self._at(2026, 12, 27, 23, 30), self._at(2026, 12, 28, 0, 30),
        )
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            response = self.member_client.get(self._week_url())
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "2026-12-21 至 2026-12-27")
            self.assertEqual(response.context["previous_week"], "2026-12-14")
            self.assertEqual(response.context["next_week"], "2026-12-28")
            self.assertEqual(response.context["current_week"], "2026-12-21")
            cells = self._cells(response)
            self.assertEqual(cells["2026-12-21T10:00"]["status"], "past")
            self.assertEqual(cells["2026-12-21T10:30"]["status"], "available")
            self.assertEqual(cells["2026-12-22T10:00"]["status"], "occupied")
            self.assertEqual(cells["2026-12-22T10:30"]["status"], "occupied")
            self.assertEqual(cells["2026-12-22T11:00"]["status"], "available")
            self.assertEqual(cells["2026-12-27T23:30"]["status"], "occupied")
            self.assertEqual(cells["2026-12-27T23:00"]["status"], "available")
            self.assertEqual(len(response.context["rows"]), 48)
            self.assertEqual(len(response.context["rows"][0]["cells"]), 7)
            self.assertNotContains(response, self.other_user.username)
            self.assertNotContains(response, reverse(
                "reservation:my_detail", args=(self.lab.pk, first.pk)))
            self.assertNotContains(response, reverse(
                "reservation:manage_detail", args=(self.lab.pk, cross_week.pk)))

            next_week = self.member_client.get(self._week_url(), {"week": "2026-12-28"})
            self.assertEqual(next_week.status_code, 200)
            self.assertEqual(next_week.context["week_label"], "2026-12-28 至 2027-01-03")
            next_cells = self._cells(next_week)
            self.assertEqual(next_cells["2026-12-28T00:00"]["status"], "occupied")

            previous_week = self.member_client.get(self._week_url(), {"week": "2026-12-27"})
            self.assertEqual(previous_week.context["week_label"], "2026-12-21 至 2026-12-27")

            clock.now.return_value = self._at(2026, 12, 21, 10, 0)
            boundary = self._cells(self.member_client.get(self._week_url()))
            self.assertEqual(boundary["2026-12-21T10:00"]["status"], "available")
            clock.now.return_value = datetime(2026, 12, 21, 10, 0, 0, 1, tzinfo=timezone.get_current_timezone())
            boundary = self._cells(self.member_client.get(self._week_url()))
            self.assertEqual(boundary["2026-12-21T10:00"]["status"], "past")

    def test_week_handles_actual_occupation_open_state_and_degradation_separately(self):
        now = self._at(2026, 12, 21, 10, 7)
        prior = self._reserve(
            self.equipment, self.other_member,
            self._at(2026, 12, 21, 8), self._at(2026, 12, 21, 9),
            status=Reservation.Status.IN_USE, slots=False,
        )
        usage = UsageRecord.objects.create(
            reservation=prior, started_at=prior.start_at, start_condition="NORMAL",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = now
            response = self.member_client.get(self._week_url())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["occupation"]["state"], "occupied")
            self.assertContains(response, "有实际占用")
            self.assertEqual(self._cells(response)["2026-12-21T11:00"]["status"], "available")
            self.assertContains(response, 'id="week-booking-form"')

            Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=False)
            response = self.member_client.get(self._week_url())
            self.assertFalse(response.context["open_for_booking"])
            self.assertEqual(self._cells(response)["2026-12-21T11:00"]["status"], "unavailable")
            self.assertNotContains(response, 'id="week-booking-form"')
            self.assertContains(response, "当前设备未开放预约")

            Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=True)
            FaultReport.objects.create(
                equipment=self.equipment, reporter=self.member, occurrence_stage="BEFORE", description="异常",
            )
            response = self.member_client.get(self._week_url())
            self.assertFalse(response.context["open_for_booking"])
            self.assertEqual(self._cells(response)["2026-12-21T11:00"]["status"], "unavailable")

        with patch("reservation.views.timezone", wraps=timezone) as clock, \
                patch("reservation.views.booking_open_for_display", return_value=None):
            clock.now.return_value = now
            response = self.member_client.get(self._week_url())
            self.assertContains(response, "预约开放状态暂无法确认")
            self.assertNotContains(response, 'id="week-booking-form"')
            self.assertNotContains(response, 'class="status status--success week-slot"')

        with patch("reservation.views.timezone", wraps=timezone) as clock, \
                patch("reservation.weekly.conflicting_slot_starts", side_effect=OperationalError("test")):
            clock.now.return_value = now
            response = self.member_client.get(self._week_url())
            self.assertTrue(response.context["conflict_error"])
            self.assertContains(response, "预约时段占用状态暂无法确认")
            self.assertNotContains(response, 'class="status status--success week-slot"')
            self.assertTrue(all(
                cell["status"] in ("past", "unavailable")
                for row in response.context["rows"] for cell in row["cells"]
            ))

        with patch("reservation.views.timezone", wraps=timezone) as clock, \
                patch(
                    "reservation.views.equipment_occupation_states_for_viewer",
                    return_value={self.equipment.pk: {"state": "unknown"}},
                ):
            clock.now.return_value = now
            response = self.member_client.get(self._week_url())
            self.assertEqual(response.context["occupation"]["state"], "unknown")
            self.assertContains(response, "当前实际占用：暂无法确认")
            self.assertNotContains(response, "无实际占用")

    def test_continuous_slot_form_fills_interval_and_rejects_tampering(self):
        base = (timezone.localtime(timezone.now()) + timedelta(days=1)).replace(
            hour=10, minute=0, second=0, microsecond=0,
        )
        url = self._create_url()
        start_one = base
        end_one = base + timedelta(hours=1)
        noncontiguous = self._post(
            self.member_client, url,
            start_at=self._fmt(start_one), end_at=self._fmt(end_one),
            slot_starts=f"{self._fmt(start_one)},{self._fmt(start_one + timedelta(hours=1))}",
        )
        self.assertEqual(noncontiguous.status_code, 400)
        self.assertContains(noncontiguous, "连续的 30 分钟", status_code=400)
        self.assertFalse(Reservation.objects.filter(equipment=self.equipment).exists())

        mismatched = self._post(
            self.member_client, url,
            start_at=self._fmt(start_one), end_at=self._fmt(end_one + timedelta(minutes=30)),
            slot_starts=f"{self._fmt(start_one)},{self._fmt(start_one + timedelta(minutes=30))}",
        )
        self.assertEqual(mismatched.status_code, 400)
        self.assertContains(mismatched, "预约起止时间不一致", status_code=400)
        self.assertFalse(Reservation.objects.filter(equipment=self.equipment).exists())

        contiguous = self._post(
            self.member_client, url,
            start_at=self._fmt(start_one), end_at=self._fmt(end_one),
            slot_starts=f"{self._fmt(start_one)},{self._fmt(start_one + timedelta(minutes=30))}",
        )
        self.assertEqual(contiguous.status_code, 302)
        created = Reservation.objects.get(equipment=self.equipment, membership=self.member)
        self.assertEqual(created.start_at, start_one)
        self.assertEqual(created.end_at, end_one)
        self.assertEqual(created.slots.count(), 2)

        manual_start = base + timedelta(hours=2)
        manual_end = manual_start + timedelta(minutes=30)
        manual = self._post(
            self.member_client, url, start_at=self._fmt(manual_start), end_at=self._fmt(manual_end),
        )
        self.assertEqual(manual.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.equipment, membership=self.member, start_at=manual_start, end_at=manual_end,
        ).exists())

    def test_conflict_recommendation_prefills_create_and_invalid_or_foreign_params_are_rejected(self):
        base = (timezone.localtime(timezone.now()) + timedelta(days=2)).replace(
            hour=10, minute=0, second=0, microsecond=0,
        )
        end = base + timedelta(hours=1)
        existing = self._reserve(self.equipment, self.other_member, base, end)
        response = self._post(
            self.member_client, self._create_url(),
            start_at=self._fmt(base), end_at=self._fmt(end),
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "预约发生冲突", status_code=409)
        self.assertEqual(len(response.context["recommendations"]), 1)
        recommendation = response.context["recommendations"][0]
        self.assertEqual(recommendation["equipment_id"], self.other_equipment.pk)
        self.assertEqual(recommendation["start_at"], base)
        self.assertEqual(recommendation["end_at"], end)
        self.assertEqual(
            recommendation["url"],
            create_prefill_url(lab_id=self.lab.pk, equipment_id=self.other_equipment.pk, start_at=base, end_at=end),
        )
        self.assertContains(response, recommendation["url"].replace("&", "&amp;"), status_code=409)
        self.assertFalse(Reservation.objects.filter(membership=self.member, equipment=self.equipment).exists())

        prefilled = self.member_client.get(recommendation["url"])
        self.assertEqual(prefilled.status_code, 200)
        self.assertTrue(prefilled.context["prefill"])
        self.assertEqual(prefilled.context["form"].initial["start_at"], timezone.localtime(base))
        self.assertContains(prefilled, f'value="{self._fmt(base)}"')
        self.assertContains(prefilled, f'value="{self._fmt(end)}"')
        self.assertContains(prefilled, "已根据推荐预填目标设备和时段")

        submitted = self._post(
            self.member_client, self._create_url(self.other_equipment),
            start_at=self._fmt(base), end_at=self._fmt(end),
        )
        self.assertEqual(submitted.status_code, 302)
        self.assertTrue(Reservation.objects.filter(
            equipment=self.other_equipment, membership=self.member,
            start_at=base, end_at=end, status=Reservation.Status.APPROVED,
        ).exists())
        self.assertTrue(Reservation.objects.filter(pk=existing.pk).exists())

        invalid_urls = (
            self._create_url() + f"?start_at={self._fmt(base)}",
            self._create_url() + "?start_at=bad&end_at=bad",
            self._create_url() + f"?start_at={self._fmt(end)}&end_at={self._fmt(base)}",
            self._create_url() + f"?start_at={self._fmt(base)}&end_at={self._fmt(end)}&extra=1",
            self._week_url() + "?week=not-a-date",
            self._week_url() + "?week=1999-01-01",
            self._week_url() + "?extra=1",
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertEqual(self.member_client.get(url).status_code, 400)

        foreign_urls = (
            self._week_url(lab=self.other_lab),
            self._create_url(lab=self.other_lab),
            reverse("reservation:week", args=(self.lab.pk, 999999)),
            reverse("reservation:create", args=(self.lab.pk, 999999)),
        )
        for url in foreign_urls:
            with self.subTest(url=url):
                self.assertIn(self.member_client.get(url).status_code, (403, 404))
                self.assertIn(self.outside_client.get(url).status_code, (403, 404))
        self.assertEqual(self.outside_client.get(self._week_url()).status_code, 404)
        self.assertEqual(self.outside_client.get(self._create_url()).status_code, 404)

    def test_blocked_start_recommendation_uses_same_prefill_link_contract(self):
        now = self._at(2026, 12, 21, 10, 0)
        reservation = self._reserve(
            self.equipment, self.member, now, now + timedelta(hours=1), slots=False,
        )
        blocker = self._reserve(
            self.equipment, self.other_member, now - timedelta(minutes=30), now + timedelta(hours=1),
            status=Reservation.Status.IN_USE,
        )
        usage = UsageRecord.objects.create(
            reservation=blocker, started_at=blocker.start_at, start_condition="NORMAL",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        recommended = recommend_for_blocked_start(
            user_id=self.member_user.pk, lab_id=self.lab.pk, reservation_id=reservation.pk, now=now,
        )
        self.assertEqual([item.equipment_id for item in recommended], [self.other_equipment.pk])
        link = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=recommended[0].equipment_id,
            start_at=recommended[0].start_at, end_at=recommended[0].end_at,
        )
        page = self.member_client.get(link)
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["prefill"])
        self.assertEqual(page.context["equipment"].pk, self.other_equipment.pk)
        self.assertEqual(page.context["form"].initial["start_at"], timezone.localtime(now))
        self.assertContains(page, f'value="{self._fmt(now)}"')

    def test_page_available_then_concurrent_submission_is_rejected_by_server(self):
        base = (timezone.localtime(timezone.now()) + timedelta(days=3)).replace(
            hour=10, minute=0, second=0, microsecond=0,
        )
        end = base + timedelta(hours=1)
        with patch("reservation.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = base - timedelta(hours=1)
            page = self.member_client.get(self._week_url())
        self.assertEqual(self._cells(page)[self._fmt(base)]["status"], "available")
        self._reserve(self.equipment, self.other_member, base, end)
        response = self._post(
            self.member_client, self._create_url(),
            start_at=self._fmt(base), end_at=self._fmt(end),
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "预约发生冲突", status_code=409)
        self.assertFalse(Reservation.objects.filter(membership=self.member).exists())
        self.assertEqual(Reservation.objects.filter(equipment=self.equipment).count(), 1)

    def test_submission_rechecks_qualification_leave_fault_and_open_changes(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
        now = timezone.now()
        grant = Qualification.objects.create(
            membership=self.member, category=self.category, granted_by=self.member_user,
            trainer="trainer", training_date=now.date(), training_evidence="private-evidence",
            training_version=1, valid_from=now - timedelta(days=1), expires_at=now + timedelta(days=30),
            lab_name_snapshot=self.lab.name, category_name_snapshot=self.category.name,
        )
        base = (timezone.localtime(now) + timedelta(days=1)).replace(
            hour=10, minute=0, second=0, microsecond=0,
        )
        end = base + timedelta(hours=1)
        data = {"start_at": self._fmt(base), "end_at": self._fmt(end)}

        self.assertEqual(self._post(self.member_client, self._create_url(), **data).status_code, 302)
        equipment = self.other_equipment
        other_data = {"start_at": self._fmt(base), "end_at": self._fmt(end)}

        Qualification.objects.filter(pk=grant.pk).update(expires_at=now - timedelta(seconds=1))
        rejected = self._post(self.member_client, self._create_url(equipment), **other_data)
        self.assertEqual(rejected.status_code, 409)
        self.assertContains(rejected, "当前资格未覆盖完整预约时段", status_code=409)
        self.assertFalse(Reservation.objects.filter(equipment=equipment).exists())

        Qualification.objects.filter(pk=grant.pk).update(expires_at=now + timedelta(days=30))
        leave = LeaveRequest.objects.create(
            membership=self.member, start_at=base, end_at=end, effective_end_at=end,
            status=LeaveRequest.Status.APPROVED, approval_method=LeaveRequest.ApprovalMethod.MANUAL,
            lab_name_snapshot=self.lab.name, reason="private-leave",
        )
        rejected = self._post(self.member_client, self._create_url(equipment), **other_data)
        self.assertEqual(rejected.status_code, 409)
        self.assertContains(rejected, "预约时段与已批准请假冲突", status_code=409)
        self.assertFalse(Reservation.objects.filter(equipment=equipment).exists())
        LeaveRequest.objects.filter(pk=leave.pk).update(status=LeaveRequest.Status.CANCELLED)

        Equipment.objects.filter(pk=equipment.pk).update(
            status=Equipment.Status.SUSPECTED_FAULT, booking_open=False,
        )
        rejected = self._post(self.member_client, self._create_url(equipment), **other_data)
        self.assertEqual(rejected.status_code, 409)
        self.assertFalse(Reservation.objects.filter(equipment=equipment).exists())

        Equipment.objects.filter(pk=equipment.pk).update(
            status=Equipment.Status.AVAILABLE, booking_open=True,
        )
        FaultReport.objects.create(
            equipment=equipment, reporter=self.member, occurrence_stage="BEFORE", description="异常",
        )
        rejected = self._post(self.member_client, self._create_url(equipment), **other_data)
        self.assertIn(rejected.status_code, (409, 503))
        self.assertFalse(Reservation.objects.filter(equipment=equipment).exists())

    def test_week_projection_is_pure_for_supplied_clock(self):
        week_start = self._at(2026, 12, 21, 0)
        now = self._at(2026, 12, 21, 10, 7)
        projection = build_week_projection(
            equipment_id=self.equipment.pk, week_start=week_start, now=now, open_for_booking=False,
        )
        self.assertTrue(projection["conflict_error"] is False)
        self.assertFalse(projection["has_available"])
        self.assertEqual(projection["rows"][0]["cells"][0]["status"], "past")
        self.assertEqual(projection["rows"][30]["cells"][1]["status"], "unavailable")