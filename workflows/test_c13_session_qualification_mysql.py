from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import User
from accounts.permissions import require_authenticated
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AuthRequired, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from qualification.selectors import require_qualification_for_interval
from reservation.models import Reservation, ReservationSlot
from reservation.services import allocate_reservation_slots
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord
from workflows.qualification import grant_qualification
from workflows.reservation import approve_reservation, submit_reservation
from workflows.usage import finish_usage, start_usage


class C13SessionQualificationMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Reservation, ReservationSlot, UsageRecord, ActiveUsage)
        anchor = timezone.now() + timedelta(hours=2)
        self.start_at = anchor.replace(minute=0, second=0, microsecond=0)
        self.end_at = self.start_at + timedelta(hours=1)
        self.password = uuid4().hex
        self.owner = User.objects.create_user(username="c13-term-owner", password=self.password)
        self.leader = User.objects.create_user(username="c13-term-leader")
        self.lab = Lab.objects.create(name="C13 Term Lab", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        self.category = EquipmentCategory.objects.create(
            lab=self.lab, name="C13 Term Category", approval_mode=EquipmentCategory.ApprovalMode.MANUAL,
        )
        self.device = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="C13-TERM", name="C13 Term Device",
        )

    def login(self, *, now=None):
        now = timezone.now() if now is None else now
        with patch("django.utils.timezone.now", return_value=now):
            result = authenticate_login(
                username=self.owner.username, password=self.password, expected_type=User.AccountType.BUSINESS,
                request_ctx=LoginRequest(uuid4().hex, "192.0.2.103"),
            )
        self.assertIsNotNone(result.session_key)
        return RequestContext(self.owner.pk, result.session_key, uuid4().hex, "192.0.2.103")

    def grant(self, valid_from):
        return Qualification.objects.create(
            membership=self.member, category=self.category, valid_from=valid_from, expires_at=self.end_at,
            granted_by=self.leader, trainer="Trainer", training_date=valid_from.date(),
            training_evidence="Training verified", training_version=self.category.training_version,
            category_name_snapshot=self.category.name, lab_name_snapshot=self.lab.name,
        )

    def reserve_approved(self):
        reservation = Reservation.objects.create(
            membership=self.member, equipment=self.device,
            status=Reservation.Status.APPROVED, approval_method=Reservation.ApprovalMethod.MANUAL,
            start_at=self.start_at, end_at=self.end_at, effective_end_at=self.end_at,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.device.name,
        )
        ctx = OperationContext(
            actor_id=self.owner.pk, actor_role=ActorRole.MEMBER, scope=Scope.LAB, lab_id=self.lab.pk,
            now=self.start_at - timedelta(hours=1), request_id=uuid4().hex,
            event_key="c13-term-fixture", source_ip=None,
        )
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=ctx)
        return reservation

    def test_session_version_revoked_while_reservation_waits_for_user_lock(self):
        self.grant(timezone.now() - timedelta(days=1))
        request = self.login()
        self.assertEqual(require_authenticated(request).pk, self.owner.pk)
        before = Session.objects.values("session_data", "expire_date").get(pk=request.session_key)
        reached_user_lock = Event()
        worker_ids = []

        def observe(execute, sql, params, many, context):
            if User._meta.db_table in sql and "FOR UPDATE" in sql.upper():
                reached_user_lock.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [10])
                    cursor.execute("SELECT CONNECTION_ID()")
                    worker_ids.append(cursor.fetchone()[0])
                with connection.execute_wrapper(observe):
                    return submit_reservation(
                        request_ctx=request, lab_id=self.lab.pk, equipment_id=self.device.pk,
                        start_at=self.start_at, end_at=self.end_at,
                    )
            finally:
                connection.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            holder_id = cursor.fetchone()[0]
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                owner = User.objects.select_for_update().get(pk=self.owner.pk)
                pending = pool.submit(submit)
                self.assertTrue(reached_user_lock.wait(timeout=10), "Workflow did not reach the User row lock")
                self.assertFalse(pending.done())
                self.assertNotEqual(worker_ids[0], holder_id)
                owner.session_version += 1
                owner.save(update_fields=("session_version",))
            with self.assertRaises(AuthRequired):
                pending.result(timeout=20)

        self.assertEqual(
            Session.objects.values("session_data", "expire_date").get(pk=request.session_key), before,
        )
        with self.assertRaises(AuthRequired):
            require_authenticated(request)
        self.assertFalse(Reservation.objects.exists())
        self.assertFalse(ReservationSlot.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action__startswith="RESERVATION_").exists())
        denial = AuditLog.objects.get(request_id=request.request_id)
        self.assertEqual(
            (denial.action, denial.result, denial.reason_code, denial.actor_id, denial.actor_role,
             denial.scope, denial.lab_id, denial.target_id),
            ("AUTH_PROTECTED_ACCESS", Result.DENIED, "AUTH_REQUIRED", None, ActorRole.ANONYMOUS,
             Scope.PLATFORM, None, None),
        )

    def test_start_rejects_qualification_covering_only_remaining_reservation(self):
        reservation = self.reserve_approved()
        now = self.start_at + timedelta(minutes=8)
        request = self.login(now=now - timedelta(minutes=2))
        before = Session.objects.values("session_data", "expire_date").get(pk=request.session_key)
        grant = self.grant(self.start_at + timedelta(minutes=1))

        # The same real grant is valid at the decision time and covers [now, end).
        require_qualification_for_interval(
            membership_id=self.member.pk, equipment_id=self.device.pk,
            start_at=now, end_at=self.end_at, now=now,
        )
        with patch("django.utils.timezone.now", return_value=now), self.assertRaisesRegex(StateConflict, "完整预约"):
            start_usage(request_ctx=request, lab_id=self.lab.pk, reservation_id=reservation.pk)

        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.APPROVED)
        self.assertEqual(reservation.slots.count(), 2)
        self.assertFalse(UsageRecord.objects.exists())
        self.assertFalse(ActiveUsage.objects.exists())
        denial = AuditLog.objects.get(request_id=request.request_id, action="USAGE_STARTED")
        self.assertEqual(
            (denial.result, denial.reason_code, denial.actor_id, denial.scope, denial.target_id),
            (Result.DENIED, "STATE_CONFLICT", self.owner.pk, Scope.PLATFORM, None),
        )
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(
            Session.objects.values("session_data", "expire_date").get(pk=request.session_key), before,
        )

        # Only extend coverage over the original first minute. The same workflow now succeeds.
        grant.valid_from = self.start_at
        grant.save(update_fields=("valid_from",))
        with patch("django.utils.timezone.now", return_value=now):
            usage = start_usage(request_ctx=request, lab_id=self.lab.pk, reservation_id=reservation.pk)
        self.assertEqual(ActiveUsage.objects.get(equipment=self.device).usage_id, usage.pk)
        row = AuditLog.objects.get(action="USAGE_STARTED", result=Result.SUCCESS)
        self.assertEqual((row.target_id, row.actor_id, row.after_data),
                         (usage.pk, self.owner.pk, {"start_condition": "NORMAL"}))


    def test_real_qualification_grant_manual_reservation_and_usage_finish_chain(self):
        booking_now = self.start_at - timedelta(minutes=3)
        leader_password = uuid4().hex
        self.leader.set_password(leader_password)
        self.leader.save(update_fields=("password",))
        with patch("django.utils.timezone.now", return_value=booking_now):
            login = authenticate_login(
                username=self.leader.username, password=leader_password, expected_type=User.AccountType.BUSINESS,
                request_ctx=LoginRequest(uuid4().hex, "192.0.2.104"),
            )
            leader_ctx = RequestContext(self.leader.pk, login.session_key, uuid4().hex, "192.0.2.104")
            owner_ctx = self.login(now=booking_now)
            qualification = grant_qualification(
                request_ctx=leader_ctx, lab_id=self.lab.pk, beneficiary_membership_id=self.member.pk,
                category_id=self.category.pk, trainer="Trainer", training_date=(booking_now - timedelta(days=1)).date(),
                training_evidence="Training verified", expires_at=self.end_at,
            )
            requested = submit_reservation(
                request_ctx=owner_ctx, lab_id=self.lab.pk, equipment_id=self.device.pk,
                start_at=self.start_at, end_at=self.end_at,
            )
            self.assertEqual(requested.status, Reservation.Status.PENDING)
            self.assertFalse(requested.slots.exists())
            approved = approve_reservation(
                request_ctx=leader_ctx, lab_id=self.lab.pk, reservation_id=requested.pk,
            )
        self.assertEqual(approved.slots.count(), 2)
        self.assertEqual(qualification.expires_at, self.end_at)

        with patch("django.utils.timezone.now", return_value=self.start_at + timedelta(minutes=2)):
            usage = start_usage(request_ctx=owner_ctx, lab_id=self.lab.pk, reservation_id=approved.pk)
        self.assertTrue(ActiveUsage.objects.filter(equipment=self.device, usage=usage).exists())
        with patch("django.utils.timezone.now", return_value=self.start_at + timedelta(minutes=10)):
            finished = finish_usage(
                request_ctx=owner_ctx, lab_id=self.lab.pk, usage_id=usage.pk,
                condition="NORMAL", confirmed_stopped=True,
            )

        self.assertEqual((finished.reservation_id, finished.ended_by_id, finished.end_method),
                         (approved.pk, self.owner.pk, UsageRecord.EndMethod.OWNER))
        approved.refresh_from_db()
        self.assertEqual(
            (approved.status, approved.effective_end_at),
            (Reservation.Status.COMPLETED, self.start_at + timedelta(minutes=30)),
        )
        self.assertEqual(list(approved.slots.values_list("slot_start", flat=True)), [self.start_at])
        self.assertFalse(ActiveUsage.objects.filter(equipment=self.device).exists())
        self.assertCountEqual(
            AuditLog.objects.filter(lab_id=self.lab.pk, result=Result.SUCCESS)
            .values_list("action", "target_type", "target_id", "actor_id"),
            [
                ("QUALIFICATION_GRANTED", "QUALIFICATION", qualification.pk, self.leader.pk),
                ("RESERVATION_SUBMITTED", "RESERVATION", approved.pk, self.owner.pk),
                ("RESERVATION_APPROVED", "RESERVATION", approved.pk, self.leader.pk),
                ("USAGE_STARTED", "USAGE_RECORD", usage.pk, self.owner.pk),
                ("USAGE_ENDED", "USAGE_RECORD", usage.pk, self.owner.pk),
            ],
        )
        self.assertCountEqual(
            Notification.objects.filter(lab_id=self.lab.pk).values_list("event_type", "target_id", "recipient_id"),
            [
                ("QUALIFICATION_GRANTED", qualification.pk, self.owner.pk),
                ("MANUAL_RESERVATION_SUBMITTED", approved.pk, self.leader.pk),
                ("MANUAL_RESERVATION_APPROVED", approved.pk, self.owner.pk),
            ],
        )
