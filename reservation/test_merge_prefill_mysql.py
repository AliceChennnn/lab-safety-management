"""Targeted integration tests for the #80/#81 merge prefill contract."""

from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from django.conf import settings
from django.http import QueryDict
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from common.exceptions import InvalidInput
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Reservation, ReservationSlot
from .prefill import create_prefill_url, parse_prefill_query, prefill_query


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ReservationMergePrefillMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.member_user, self.member_client = self._login("merge-member")
        self.other_user, self.other_client = self._login("merge-private-owner")
        outside_user, self.outside_client = self._login("merge-outsider")
        self.lab = Lab.objects.create(name="Merge Lab", created_by=self.member_user)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.member_user)
        self.other_member = LabMembership.objects.create(lab=self.lab, user=self.other_user)
        self.other_lab = Lab.objects.create(name="Merge Other Lab", created_by=outside_user)
        LabMembership.objects.create(lab=self.other_lab, user=outside_user)
        self.outside_client = self.outside_client
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="Merge Category", requires_qualification=False,
        )
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="MERGE-1",
            name="Source Device", location="Room A",
        )
        self.spare = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="MERGE-2",
            name="Spare Device", location="Room B",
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

    def _reserve(self, equipment, membership, start, end):
        reservation = Reservation.objects.create(
            membership=membership, equipment=equipment, start_at=start, end_at=end,
            effective_end_at=end, status=Reservation.Status.APPROVED,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=equipment.name,
        )
        total = int((end - start).total_seconds() // 1800)
        for index in range(total):
            ReservationSlot.objects.create(
                reservation=reservation, equipment=equipment,
                slot_start=start + timedelta(minutes=30 * index),
            )
        return reservation

    def _future_interval(self):
        base = (timezone.localtime(timezone.now()) + timedelta(days=2)).replace(
            hour=10, minute=0, second=0, microsecond=0,
        )
        return base, base + timedelta(hours=1)

    def test_prefill_contract_is_canonical_and_accepts_legacy_datetime_local(self):
        start, end = self._future_interval()
        query = prefill_query(start_at=start, end_at=end)
        self.assertEqual(
            query,
            urlencode({
                "start_at": timezone.localtime(start).isoformat(),
                "end_at": timezone.localtime(end).isoformat(),
            }),
        )
        self.assertEqual(set(parse_qs(query)), {"start_at", "end_at"})
        self.assertIn("%2B", query)
        parsed = parse_prefill_query(QueryDict(query))
        self.assertEqual(parsed, (start, end))

        legacy = urlencode({"start_at": self._fmt(start), "end_at": self._fmt(end)})
        legacy_start, legacy_end = parse_prefill_query(QueryDict(legacy))
        self.assertEqual(legacy_start, start)
        self.assertEqual(legacy_end, end)
        self.assertTrue(timezone.is_aware(legacy_start))
        self.assertIsNone(parse_prefill_query(QueryDict("")))

        duplicate = QueryDict(f"start_at={self._fmt(start)}&start_at={self._fmt(start)}&end_at={self._fmt(end)}")
        for bad in (
            duplicate,
            QueryDict(f"start_at={self._fmt(start)}"),
            QueryDict(f"start_at={self._fmt(end)}&end_at={self._fmt(start)}"),
            QueryDict(f"start_at=bad&end_at=bad"),
            QueryDict(f"start_at={self._fmt(start)}&end_at={self._fmt(end)}&extra=1"),
        ):
            with self.subTest(query=bad.urlencode()):
                with self.assertRaises(InvalidInput):
                    parse_prefill_query(bad)

        url = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=self.spare.pk, start_at=start, end_at=end,
        )
        self.assertEqual(urlsplit(url).query, query)

    def test_week_slot_link_prefills_create_with_timezone_aware_values(self):
        now = timezone.now()
        next_week_start = self._at(
            timezone.localtime(now).date().year, timezone.localtime(now).date().month,
            timezone.localtime(now).date().day, 0,
        )
        next_week_start = next_week_start - timedelta(days=next_week_start.weekday()) + timedelta(days=7)
        target = next_week_start + timedelta(days=1, hours=10)
        end = target + timedelta(hours=1)
        week_url = reverse("reservation:week", args=(self.lab.pk, self.equipment.pk))
        response = self.member_client.get(
            week_url, {"week": timezone.localtime(next_week_start).date().isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        create_url = reverse("reservation:create", args=(self.lab.pk, self.equipment.pk))
        self.assertContains(response, 'id="week-prefill-link"')
        self.assertContains(response, f'data-create-url="{create_url}"')
        self.assertContains(response, f'data-slot-start-iso="{timezone.localtime(target).isoformat()}"')
        self.assertContains(response, f'data-slot-end-iso="{timezone.localtime(end).isoformat()}"')

        link = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=self.equipment.pk, start_at=target, end_at=end,
        )
        prefilled = self.member_client.get(link)
        self.assertEqual(prefilled.status_code, 200)
        self.assertTrue(prefilled.context["prefill"])
        self.assertEqual(prefilled.context["form"].initial["start_at"], timezone.localtime(target))
        self.assertEqual(prefilled.context["form"].initial["end_at"], timezone.localtime(end))
        self.assertContains(prefilled, f'value="{self._fmt(target)}"')
        self.assertContains(prefilled, f'value="{self._fmt(end)}"')
        self.assertContains(prefilled, "已根据推荐预填目标设备和时段")
        self.assertFalse(Reservation.objects.filter(equipment=self.equipment).exists())

    def test_week_legacy_and_canonical_prefill_both_reach_create_and_bad_params_are_rejected(self):
        start, end = self._future_interval()
        create_url = reverse("reservation:create", args=(self.lab.pk, self.equipment.pk))
        legacy = self.member_client.get(create_url, {"start_at": self._fmt(start), "end_at": self._fmt(end)})
        self.assertEqual(legacy.status_code, 200)
        self.assertTrue(legacy.context["prefill"])
        self.assertContains(legacy, f'value="{self._fmt(start)}"')
        canonical = self.member_client.get(
            create_url, {"start_at": timezone.localtime(start).isoformat(),
                         "end_at": timezone.localtime(end).isoformat()},
        )
        self.assertEqual(canonical.status_code, 200)
        self.assertTrue(canonical.context["prefill"])
        for bad_url in (
            create_url + f"?start_at={self._fmt(start)}",
            create_url + f"?start_at={self._fmt(start)}&start_at={self._fmt(start)}&end_at={self._fmt(end)}",
            create_url + f"?start_at={self._fmt(start)}&end_at={self._fmt(end)}&slot_starts=x",
            create_url + f"?start_at={self._fmt(end)}&end_at={self._fmt(start)}",
            create_url + "?start_at=bad&end_at=bad",
        ):
            with self.subTest(url=bad_url):
                self.assertEqual(self.member_client.get(bad_url).status_code, 400)

    def test_conflict_recommendations_keep_only_canonical_interval_and_no_slot_starts(self):
        base, end = self._future_interval()
        self._reserve(self.equipment, self.other_member, base, end)
        response = self._post(
            self.member_client,
            reverse("reservation:create", args=(self.lab.pk, self.equipment.pk)),
            start_at=self._fmt(base), end_at=self._fmt(end),
            slot_starts=f"{self._fmt(base)},{self._fmt(base + timedelta(minutes=30))}",
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "预约发生冲突", status_code=409)
        self.assertEqual(len(response.context["recommendations"]), 1)
        recommendation = response.context["recommendations"][0]
        self.assertEqual(recommendation["equipment_id"], self.spare.pk)
        self.assertEqual(response.context["alternatives"], response.context["recommendations"])
        url = recommendation["url"]
        self.assertEqual(url, create_prefill_url(
            lab_id=self.lab.pk, equipment_id=self.spare.pk, start_at=base, end_at=end,
        ))
        query = QueryDict(urlsplit(url).query)
        self.assertEqual(set(query.keys()), {"start_at", "end_at"})
        self.assertEqual(parse_prefill_query(query), (base, end))
        self.assertNotIn("slot_starts", url)
        self.assertNotIn(self.other_user.username, response.content.decode())
        self.assertFalse(Reservation.objects.filter(membership=self.member, equipment=self.equipment).exists())

        prefilled = self.member_client.get(url)
        self.assertEqual(prefilled.status_code, 200)
        self.assertTrue(prefilled.context["prefill"])
        self.assertContains(prefilled, f'value="{self._fmt(base)}"')
        self.assertContains(prefilled, "已根据推荐预填目标设备和时段")
        self.assertEqual(self.outside_client.get(url).status_code, 404)

    def test_availability_conflict_uses_canonical_link_for_legacy_and_aware_queries(self):
        base, end = self._future_interval()
        self._reserve(self.equipment, self.other_member, base, end)
        availability = reverse("reservation:availability", args=(self.lab.pk, self.equipment.pk))
        expected = create_prefill_url(
            lab_id=self.lab.pk, equipment_id=self.spare.pk, start_at=base, end_at=end,
        )
        for params in (
            {"start_at": self._fmt(base), "end_at": self._fmt(end)},
            {"start_at": timezone.localtime(base).isoformat(), "end_at": timezone.localtime(end).isoformat()},
        ):
            with self.subTest(params=params):
                response = self.member_client.get(availability, params)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "该时段已有预约占用")
                self.assertContains(response, "看同类设备")
                self.assertContains(response, f'href="{expected.replace("&", "&amp;")}"')
                self.assertContains(response, f'value="{self._fmt(base)}"')
                self.assertContains(response, "改时段")
        self.assertEqual(Reservation.objects.filter(equipment=self.spare).count(), 0)