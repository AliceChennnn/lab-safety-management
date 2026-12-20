from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from notice.models import Notification
from org.models import LabCreationRequest, LabJoinRequest
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation, ReservationSlot
from usage.models import ActiveUsage, UsageRecord

from .mysql import BusinessMySQLTestCase


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class M2IntegrationMySQLTests(BusinessMySQLTestCase):
    def post(self, client, route, args=(), *, status=302, **data):
        url = reverse(route, args=args)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(url, {"csrfmiddlewaretoken": token, **data})
        form_errors = response.context["form"].errors if response.context and "form" in response.context else ""
        self.assertEqual(response.status_code, status, f"{route}: {form_errors}")
        return response

    def login(self, username, *, admin=False):
        password = uuid4().hex
        client = Client(enforce_csrf_checks=True)
        if admin:
            User.objects.create_user(username=username, password=password, account_type=User.AccountType.ADMIN)
        else:
            client.get(reverse("accounts:register"))
            self.post(client, "accounts:register", username=username, password1=password, password2=password)
        route = "accounts:platform_login" if admin else "accounts:login"
        client.get(reverse(route))
        self.post(client, route, username=username, password=password)
        return User.objects.get(username=username), client

    def notice_link(self, user, client, event, target, route, args):
        delivery = Notification.objects.get(recipient=user, event_type=event, target_id=target)
        page = client.get(reverse("notice:notification_detail", args=[delivery.pk]))
        expected = reverse(route, args=args)
        self.assertContains(page, f'href="{expected}"')
        self.assertEqual(client.get(expected).status_code, 200)

    def test_register_to_qualified_usage_completion_and_independent_fault_report(self):
        self.assert_innodb_tables(User, AuditLog, Reservation, ActiveUsage, Notification, ActiveFault)
        reference = timezone.now() + timedelta(minutes=10)
        start = reference.replace(second=0, microsecond=0) + timedelta(minutes=30 - reference.minute % 30)
        self.enterContext(patch("django.utils.timezone.now", return_value=start - timedelta(minutes=5)))
        admin, platform = self.login("p09-admin", admin=True)
        leader, reviewer = self.login("p09-leader")
        user, member = self.login("p09-member")
        self.post(reviewer, "org:creation_request_create", proposed_name="P09 lab")
        creation = LabCreationRequest.objects.get(applicant=leader)
        self.post(platform, "org:creation_review_approve", (creation.pk,))
        creation.refresh_from_db()
        self.assertEqual(creation.reviewed_by, admin)
        lab_id = creation.created_lab_id

        self.post(member, "org:join_request_create", (lab_id,))
        join = LabJoinRequest.objects.get(applicant=user, lab_id=lab_id)
        self.post(reviewer, "org:join_review_approve", (lab_id, join.pk))
        join.refresh_from_db()
        self.assertEqual(join.created_membership.user, user)

        self.post(reviewer, "equipment:category_create", (lab_id,), name="P09 category",
                  requires_qualification="true", approval_mode="MANUAL", reason="Integration equipment")
        category = EquipmentCategory.objects.get(lab_id=lab_id)
        self.post(reviewer, "equipment:equipment_create", (lab_id, category.pk),
                  name="P09 meter", asset_code="P09-01", reason="Integration equipment")
        device = Equipment.objects.get(category=category)

        interval = {"start_at": start.isoformat(), "end_at": (start + timedelta(hours=1)).isoformat()}
        self.post(member, "reservation:create", (lab_id, device.pk), status=409, **interval)
        self.assertFalse(Reservation.objects.exists())

        self.post(member, "qualification:request_create", (lab_id,), category_id=category.pk,
                  trainer="P09 trainer", training_date=timezone.localdate().isoformat(),
                  training_evidence="Hands-on check")
        qualification = QualificationRequest.objects.get(beneficiary_membership=join.created_membership)
        self.post(reviewer, "qualification:request_approve", (lab_id, qualification.pk))
        self.assertTrue(Qualification.objects.filter(
            membership=join.created_membership, category=category, status="ACTIVE",
        ).exists())

        self.post(member, "reservation:create", (lab_id, device.pk), **interval)
        reservation = Reservation.objects.get(equipment=device, membership=join.created_membership)
        self.assertEqual(reservation.status, Reservation.Status.PENDING)
        self.assertFalse(ReservationSlot.objects.filter(reservation=reservation).exists())
        self.notice_link(leader, reviewer, "MANUAL_RESERVATION_SUBMITTED", reservation.pk,
                         "reservation:manage_detail", (lab_id, reservation.pk))
        self.post(reviewer, "reservation:approve", (lab_id, reservation.pk))
        self.assertTrue(ReservationSlot.objects.filter(reservation=reservation).exists())
        self.notice_link(user, member, "MANUAL_RESERVATION_APPROVED", reservation.pk,
                         "reservation:my_detail", (lab_id, reservation.pk))

        # Advance the business clock into the real start window without waiting for wall time.
        with patch("django.utils.timezone.now", return_value=start + timedelta(minutes=1)):
            start_page = member.get(reverse("usage:start", args=(lab_id, reservation.pk)))
            self.assertContains(start_page, 'value="normal"')
            self.assertContains(start_page, 'value="on"')
            self.assertContains(start_page, "开始截止时间")
            self.post(member, "usage:start", (lab_id, reservation.pk), status=400)
            self.assertFalse(UsageRecord.objects.filter(reservation=reservation).exists())
            self.assertFalse(ActiveUsage.objects.filter(equipment=device).exists())
            reservation.refresh_from_db()
            self.assertEqual(reservation.status, Reservation.Status.APPROVED)

            self.post(member, "usage:start", (lab_id, reservation.pk), fault_found="normal")
            actual = UsageRecord.objects.get(reservation=reservation)
            self.assertTrue(ActiveUsage.objects.filter(equipment=device, usage=actual).exists())
            self.assertContains(member.get(reverse("usage:current")), device.name)
            self.assertNotContains(reviewer.get(reverse("usage:current")), device.name)
            self.assertContains(reviewer.get(reverse("usage:manage_list", args=(lab_id,))), device.name)
            self.post(member, "usage:start", (lab_id, reservation.pk), status=409, fault_found="normal")
            self.assertEqual(UsageRecord.objects.filter(reservation=reservation).count(), 1)

        with patch("django.utils.timezone.now", return_value=start + timedelta(minutes=2)):
            self.post(member, "usage:finish", (lab_id, actual.pk), status=400, condition="NORMAL")
            self.assertTrue(ActiveUsage.objects.filter(equipment=device, usage=actual).exists())
            self.post(member, "usage:finish", (lab_id, actual.pk), condition="NORMAL", confirmed_stopped="on")
            self.assertFalse(ActiveUsage.objects.filter(equipment=device).exists())
            self.assertNotContains(member.get(reverse("usage:current")), device.name)
            self.assertNotContains(reviewer.get(reverse("usage:manage_list", args=(lab_id,))), device.name)
            reservation.refresh_from_db()
            actual.refresh_from_db()
            self.assertEqual(reservation.status, Reservation.Status.COMPLETED)
            self.assertEqual(actual.end_method, UsageRecord.EndMethod.OWNER)
            self.post(member, "fault:report", (lab_id,), equipment_id=device.pk,
                      occurrence_stage="AFTER", description="P09 observed problem")
            fault = FaultReport.objects.get(equipment=device)
            self.assertTrue(ActiveFault.objects.filter(equipment=device, fault=fault).exists())
            device.refresh_from_db()
            self.assertEqual((device.status, device.booking_open), ("SUSPECTED_FAULT", False))
            self.notice_link(leader, reviewer, "FAULT_SUSPECTED", fault.pk, "fault:detail", (lab_id, fault.pk))

        for action, actor, target in (
            ("LAB_CREATION_APPROVED", admin, creation.pk), ("LAB_JOIN_APPROVED", leader, join.pk),
            ("EQUIPMENT_CATEGORY_CREATED", leader, category.pk), ("EQUIPMENT_CREATED", leader, device.pk),
            ("QUALIFICATION_APPROVED", leader, qualification.pk),
            ("RESERVATION_SUBMITTED", user, reservation.pk), ("RESERVATION_APPROVED", leader, reservation.pk),
            ("USAGE_STARTED", user, actual.pk), ("USAGE_ENDED", user, actual.pk),
            ("FAULT_REPORTED", user, fault.pk),
        ):
            with self.subTest(action=action):
                self.assertEqual(AuditLog.objects.filter(action=action, actor=actor, target_id=target,
                                                         result="SUCCESS").count(), 1)
