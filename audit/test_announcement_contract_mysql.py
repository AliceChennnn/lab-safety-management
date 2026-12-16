"""Real MySQL/InnoDB persistence tests for announcement audit contracts."""
from datetime import timedelta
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

_SYSTEM_PAYLOAD = {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}


class AnnouncementAuditMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create(username="platform-admin", account_type=User.AccountType.ADMIN)
        self.leader = User.objects.create(username="lab-leader")
        self.lab = Lab.objects.create(name="announcement-lab", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="other-announcement-lab", created_by=self.leader)
        self.now = timezone.now()

    def _ctx(self, role, *, lab=None, request_id="announcement-request", now=None):
        if role is ActorRole.PLATFORM_ADMIN:
            return OperationContext(
                self.admin.pk, role, Scope.PLATFORM, None, now or self.now,
                request_id, "announcement-event", None,
            )
        if role is ActorRole.SYSTEM:
            return OperationContext(
                None, role, Scope.LAB, (lab or self.lab).pk, now or self.now,
                request_id, "fault-confirmed:1:announcement", None,
            )
        return OperationContext(
            self.leader.pk, role, Scope.LAB, (lab or self.lab).pk, now or self.now,
            request_id, "announcement-event", None,
        )

    def _record(self, action, role, target_id, before, after, *, ctx=None):
        return record_event(
            ctx=ctx or self._ctx(role),
            action=action,
            target_type="ANNOUNCEMENT",
            target_id=target_id,
            result=Result.SUCCESS,
            before_data=before,
            after_data=after,
        )

    def test_six_manual_role_scope_combinations_persist_frozen_fields(self):
        published = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        edited = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 2}
        withdrawn = {"source": "MANUAL", "status": "WITHDRAWN", "revision_no": 2}

        with business_transaction():
            platform_published = self._record(
                "ANNOUNCEMENT_PUBLISHED", ActorRole.PLATFORM_ADMIN, 101, None, published,
            )
            platform_edited = self._record(
                "ANNOUNCEMENT_EDITED", ActorRole.PLATFORM_ADMIN, 101, published, edited,
            )
            platform_withdrawn = self._record(
                "ANNOUNCEMENT_WITHDRAWN", ActorRole.PLATFORM_ADMIN, 101, edited, withdrawn,
            )
            lab_published = self._record(
                "ANNOUNCEMENT_PUBLISHED", ActorRole.LEADER, 102, None, published,
            )
            lab_edited = self._record(
                "ANNOUNCEMENT_EDITED", ActorRole.LEADER, 102, published, edited,
            )
            lab_withdrawn = self._record(
                "ANNOUNCEMENT_WITHDRAWN", ActorRole.LEADER, 102, edited, withdrawn,
            )

        self.assertEqual(
            list(AuditLog.objects.order_by("pk").values_list(
                "action", "actor_role", "scope", "lab_id", "target_id",
            )),
            [
                ("ANNOUNCEMENT_PUBLISHED", ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None, 101),
                ("ANNOUNCEMENT_EDITED", ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None, 101),
                ("ANNOUNCEMENT_WITHDRAWN", ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None, 101),
                ("ANNOUNCEMENT_PUBLISHED", ActorRole.LEADER, Scope.LAB, self.lab.pk, 102),
                ("ANNOUNCEMENT_EDITED", ActorRole.LEADER, Scope.LAB, self.lab.pk, 102),
                ("ANNOUNCEMENT_WITHDRAWN", ActorRole.LEADER, Scope.LAB, self.lab.pk, 102),
            ],
        )
        self.assertEqual(platform_published.after_data, published)
        self.assertEqual(platform_edited.before_data, published)
        self.assertEqual(platform_edited.after_data, edited)
        self.assertEqual(platform_withdrawn.before_data, edited)
        self.assertEqual(platform_withdrawn.after_data, withdrawn)
        self.assertEqual(lab_published.after_data, published)
        self.assertEqual(lab_edited.after_data, edited)
        self.assertEqual(lab_withdrawn.after_data, withdrawn)
        for log in (platform_published, platform_edited, platform_withdrawn,
                    lab_published, lab_edited, lab_withdrawn):
            self.assertEqual(log.target_type, "ANNOUNCEMENT")
            self.assertEqual(log.result, Result.SUCCESS)
            self.assertEqual(log.detail, "")

    def test_system_created_persists_only_frozen_fields(self):
        with business_transaction():
            system = self._record(
                "SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 202, None, _SYSTEM_PAYLOAD,
            )
        self.assertEqual(system.actor_id, None)
        self.assertEqual(system.actor_role, ActorRole.SYSTEM)
        self.assertEqual(system.scope, Scope.LAB)
        self.assertEqual(system.lab_id, self.lab.pk)
        self.assertEqual(system.target_type, "ANNOUNCEMENT")
        self.assertEqual(system.target_id, 202)
        self.assertEqual(system.reason_code, "")
        self.assertIsNone(system.before_data)
        self.assertEqual(system.after_data, _SYSTEM_PAYLOAD)

    def test_system_announcement_manual_edit_and_withdraw_are_rejected(self):
        with business_transaction():
            self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 205, None, _SYSTEM_PAYLOAD)
        with self.assertRaises(ValueError):
            self._record(
                "ANNOUNCEMENT_EDITED", ActorRole.LEADER, 205, _SYSTEM_PAYLOAD,
                {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 2},
            )
        with self.assertRaises(ValueError):
            self._record(
                "ANNOUNCEMENT_WITHDRAWN", ActorRole.LEADER, 205, _SYSTEM_PAYLOAD,
                {"source": "SYSTEM", "status": "WITHDRAWN", "revision_no": 1},
            )
        self.assertEqual(
            AuditLog.objects.filter(target_id=205).count(),
            1,
        )

    def test_system_replay_returns_existing_success_audit_without_duplicate(self):
        with business_transaction():
            first = self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 303, None, _SYSTEM_PAYLOAD)
        retry_ctx = self._ctx(
            ActorRole.SYSTEM,
            request_id="different-retry-request",
            now=self.now + timedelta(seconds=30),
        )
        with business_transaction():
            replay = self._record(
                "SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 303, None, _SYSTEM_PAYLOAD, ctx=retry_ctx,
            )

        self.assertEqual(first.pk, replay.pk)
        self.assertEqual(
            AuditLog.objects.filter(
                action="SYSTEM_ANNOUNCEMENT_CREATED", target_type="ANNOUNCEMENT", target_id=303,
            ).count(),
            1,
        )

    def test_system_replay_from_other_lab_is_rejected_without_new_audit(self):
        with business_transaction():
            self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 304, None, _SYSTEM_PAYLOAD)
        with self.assertRaises(ValueError), business_transaction():
            self._record(
                "SYSTEM_ANNOUNCEMENT_CREATED",
                ActorRole.SYSTEM,
                304,
                None,
                _SYSTEM_PAYLOAD,
                ctx=self._ctx(ActorRole.SYSTEM, lab=self.other_lab),
            )
        self.assertEqual(
            AuditLog.objects.filter(
                action="SYSTEM_ANNOUNCEMENT_CREATED", target_type="ANNOUNCEMENT", target_id=304,
            ).count(),
            1,
        )

    def test_system_replay_conflicting_semantics_is_rejected_without_new_audit(self):
        base = self._ctx(ActorRole.SYSTEM)
        conflicts = (
            {"scope": Scope.PLATFORM, "lab_id": None},
            {"actor_role": ActorRole.LEADER, "actor_id": self.leader.pk},
            {"reason_code": "UNEXPECTED"},
            {"before_data": {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}},
            {"after_data": {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}},
            {"after_data": {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 2}},
            {"result": Result.FAILED},
        )
        base_kwargs = dict(
            actor_id=base.actor_id,
            actor_role=base.actor_role,
            scope=base.scope,
            lab_id=base.lab_id,
            occurred_at=self.now,
            request_id=base.request_id,
            action="SYSTEM_ANNOUNCEMENT_CREATED",
            target_type="ANNOUNCEMENT",
            result=Result.SUCCESS,
            reason_code="",
            before_data=None,
            after_data=_SYSTEM_PAYLOAD,
        )
        for index, overrides in enumerate(conflicts, start=310):
            with self.subTest(overrides=overrides):
                AuditLog.objects.create(**{**base_kwargs, "target_id": index, **overrides})
                with self.assertRaises(ValueError), business_transaction():
                    self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, index, None, _SYSTEM_PAYLOAD)
                self.assertEqual(AuditLog.objects.filter(target_id=index).count(), 1)

    def test_system_replay_conflict_rolls_back_outer_business_transaction(self):
        base = self._ctx(ActorRole.SYSTEM)
        AuditLog.objects.create(
            actor_id=base.actor_id,
            actor_role=base.actor_role,
            scope=base.scope,
            lab_id=self.other_lab.pk,
            occurred_at=self.now,
            request_id=base.request_id,
            action="SYSTEM_ANNOUNCEMENT_CREATED",
            target_type="ANNOUNCEMENT",
            target_id=350,
            result=Result.SUCCESS,
            reason_code="",
            before_data=None,
            after_data=_SYSTEM_PAYLOAD,
        )
        with self.assertRaises(ValueError), business_transaction():
            Lab.objects.create(name="system-replay-rollback", created_by=self.leader)
            self._record("SYSTEM_ANNOUNCEMENT_CREATED", ActorRole.SYSTEM, 350, None, _SYSTEM_PAYLOAD)

        self.assertFalse(Lab.objects.filter(name="system-replay-rollback").exists())
        self.assertEqual(AuditLog.objects.filter(target_id=350).count(), 1)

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