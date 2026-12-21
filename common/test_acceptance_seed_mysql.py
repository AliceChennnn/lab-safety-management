from io import StringIO
from secrets import token_urlsafe
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from accounts.models import User
from audit.models import AuditLog
from common.management.commands.seed_acceptance_data import Seed, USERNAMES
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from fault.models import FaultReport
from leave.models import LeaveRequest
from notice.models import Announcement, Notification
from org.models import Lab
from org.selectors import get_effective_leader_count
from qualification.models import Qualification, QualificationRequest
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord


class AcceptanceSeedMySQLTests(BusinessMySQLTestCase):
    def test_seed_business_consistency_and_repeat(self):
        password = "A1" + token_urlsafe(24)
        Seed(password, StringIO()).run()
        self.assertSetEqual(set(User.objects.values_list("username", flat=True)), set(USERNAMES))
        self.assertEqual(Lab.objects.count(), 4)
        self.assertEqual(sorted(get_effective_leader_count(lab.pk) for lab in Lab.objects.filter(status="ACTIVE")), [0, 1, 2])
        self.assertEqual(Lab.objects.filter(status="ARCHIVED").count(), 1)
        self.assertEqual(EquipmentCategory.objects.count(), 6)
        self.assertEqual(Equipment.objects.count(), 16)
        self.assertEqual(Equipment.objects.filter(status="AVAILABLE", booking_open=True).count(), 12)
        self.assertSetEqual(set(Equipment.objects.values_list("status", flat=True)),
                            {"AVAILABLE", "SUSPECTED_FAULT", "FAULTED", "ARCHIVED"})
        self.assertEqual(Qualification.objects.filter(status="ACTIVE").count(), 2)
        self.assertTrue(QualificationRequest.objects.filter(status="PENDING").exists())
        self.assertTrue(EquipmentPolicyRequest.objects.filter(status="PENDING").exists())
        self.assertEqual(Reservation.objects.filter(status="APPROVED").count(), 4)
        self.assertEqual(Reservation.objects.filter(status="CANCELLED").count(), 2)
        self.assertTrue(LeaveRequest.objects.filter(status="APPROVED").exists())
        self.assertEqual(FaultReport.objects.count(), 3)
        self.assertFalse(User.objects.get(username="demo_qian").is_active)
        self.assertFalse(ActiveUsage.objects.exists())
        self.assertFalse(UsageRecord.objects.exists())
        models = (User, Lab, Equipment, Qualification, Reservation, LeaveRequest, FaultReport,
                  Announcement, Notification, AuditLog)
        before = [model.objects.count() for model in models]
        # Only the deliberately different Django test database name is exempted in this test.
        with patch("common.management.commands.seed_acceptance_data.check_environment"):
            call_command("seed_acceptance_data", stdout=StringIO())
        self.assertEqual([model.objects.count() for model in models], before)
        for name, path in (("demo_admin", "/platform/login/"), ("demo_lin", "/login/"),
                           ("demo_chen", "/login/")):
            with self.subTest(username=name):
                client = Client(enforce_csrf_checks=True)
                self.assertEqual(client.get(path).status_code, 200)
                response = client.post(path, {"username": name, "password": password,
                                              "csrfmiddlewaretoken": client.cookies["csrftoken"].value})
                self.assertRedirects(response, "/", fetch_redirect_response=False)
                self.assertEqual(client.get("/").status_code, 200)

    def test_nonempty_database_is_refused(self):
        User.objects.create_user(username="existing")
        with patch("common.management.commands.seed_acceptance_data.check_environment"):
            with self.assertRaisesMessage(CommandError, "数据库已有业务数据"):
                call_command("seed_acceptance_data", stdout=StringIO())
        self.assertEqual(list(User.objects.values_list("username", flat=True)), ["existing"])
        self.assertFalse(Lab.objects.exists())
