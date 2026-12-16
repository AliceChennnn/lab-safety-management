"""Real MySQL/InnoDB persistence tests for announcement audit contracts."""
from unittest.mock import patch

from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import record_event


class AnnouncementAuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create(username="platform-admin", account_type=User.AccountType.ADMIN)
        self.leader = User.objects.create(username="lab-leader")
        self.lab = Lab.objects.create(name="announcement-lab", created_by=self.leader)
        self.now = timezone.now()

    def _ctx(self, role):
        if role is ActorRole.PLATFORM_ADMIN:
            return OperationContext(
                self.admin.pk, role, Scope.PLATFORM, None, self.now,
                "announcement-request", "announcement-event", None,
            )
        if role is ActorRole.SYSTEM:
            return OperationContext(
                None, role, Scope.LAB, self.lab.pk, self.now,
                "system-request", "fault-confirmed:1:announcement", None,
            )
        return OperationContext(
            self.leader.pk, role, Scope.LAB, self.lab.pk, self.now,
            "announcement-request", "announcement-event", None,
        )

    def _record(self, action, role, target_id, before, after):
        return record_event(
            ctx=self._ctx(role),
            action=action,
            target_type="ANNOUNCEMENT",
            target_id=target_id,
            result=Result.SUCCESS,
            before_data=before,
            after_data=after,
        )

    def test_manual_lifecycle_and_system_creation_persist_only_frozen_fields(self):
        published = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        edited = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 2}
        withdrawn = {"source": "MANUAL", "status": "WITHDRAWN", "revision_no": 2}
        system_created = {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}

        with business_transaction():
            first = self._record("ANNOUNCEMENT_PUBLISHED", ActorRole.PLATFORM_ADMIN, 101, None, published)
            second = self._record("ANNOUNCEMENT_EDITED", ActorRole.LEADER, 101, published, edited)
            third = self._record("ANNOUNCEMENT_WITHDRAWN", ActorRole.LEADER, 101, edited, withdrawn)
            system = self._record(
                "SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 202, None, system_created,
            )

        self.assertEqual(
            list(AuditLog.objects.order_by("pk").values_list("action", "scope", "lab_id", "target_id")),
            [
                ("ANNOUNCEMENT_PUBLISHED", Scope.PLATFORM, None, 101),
                ("ANNOUNCEMENT_EDITED", Scope.LAB, self.lab.pk, 101),
                ("ANNOUNCEMENT_WITHDRAWN", Scope.LAB, self.lab.pk, 101),
                ("SYSTEM_ANNOUNCEMENT_CREATED", Scope.LAB, self.lab.pk, 202),
            ],
        )
        self.assertEqual(first.after_data, published)
        self.assertEqual(second.before_data, published)
        self.assertEqual(second.after_data, edited)
        self.assertEqual(third.after_data, withdrawn)
        self.assertEqual(system.actor_id, None)
        self.assertEqual(system.actor_role, ActorRole.SYSTEM)
        for log in (first, second, third, system):
            self.assertEqual(log.target_type, "ANNOUNCEMENT")
            self.assertEqual(log.result, Result.SUCCESS)
            self.assertEqual(log.detail, "")

    def test_system_replay_returns_existing_success_audit_without_duplicate(self):
        payload = {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}
        with business_transaction():
            first = self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 303, None, payload)
            replay = self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 303, None, payload)

        self.assertEqual(first.pk, replay.pk)
        self.assertEqual(
            AuditLog.objects.filter(
                action="SYSTEM_ANNOUNCEMENT_CREATED", target_type="ANNOUNCEMENT", target_id=303,
            ).count(),
            1,
        )

    def test_invalid_private_payload_rolls_back_same_business_savepoint(self):
        with self.assertRaises(ValueError), business_transaction():
            Lab.objects.create(name="should-rollback", created_by=self.leader)
            self._record(
                "ANNOUNCEMENT_PUBLISHED",
                ActorRole.PLATFORM_ADMIN,
                404,
                None,
                {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1, "title": "private"},
            )

        self.assertFalse(Lab.objects.filter(name="should-rollback").exists())
        self.assertFalse(AuditLog.objects.filter(target_id=404).exists())

    def test_audit_insert_failure_rolls_back_business_write(self):
        payload = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        with self.assertRaises(RuntimeError), business_transaction():
            Lab.objects.create(name="audit-failure-rollback", created_by=self.leader)
            with patch.object(AuditLog.objects, "create", side_effect=RuntimeError("audit down")):
                self._record("ANNOUNCEMENT_PUBLISHED", ActorRole.PLATFORM_ADMIN, 505, None, payload)

        self.assertFalse(Lab.objects.filter(name="audit-failure-rollback").exists())
        self.assertFalse(AuditLog.objects.filter(target_id=505).exists())
