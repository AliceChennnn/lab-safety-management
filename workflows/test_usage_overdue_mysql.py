from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import IntegrityError, connection

from accounts.models import User
from audit.models import AuditLog
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable
from common.transactions import business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from usage.selectors import list_actual_usage_details, list_due_usage_ids

from . import usage_overdue


class UsageOverdueMySQLTests(BusinessMySQLTestCase):
    cutoff = datetime(2027, 1, 4, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(UsageRecord, ActiveUsage, UsageAnomaly, AuditLog, Notification)
        self.user = User.objects.create_user(username="overdue-owner")
        self.lab = Lab.objects.create(name="Local lab", created_by=self.user)
        self.owner = LabMembership.objects.create(user=self.user, lab=self.lab, role=LabMembership.Role.LEADER)
        self.leader = self.make_leader("overdue-peer", self.lab)
        self.make_leader("overdue-disabled", self.lab, is_active=False)
        self.other_lab = Lab.objects.create(name="Other lab", created_by=self.user)
        self.other_owner = self.make_leader("overdue-other", self.other_lab)

    def make_leader(self, username, lab, *, is_active=True):
        user = User.objects.create_user(username=username, is_active=is_active)
        return LabMembership.objects.create(user=user, lab=lab, role=LabMembership.Role.LEADER)

    def usage(self, owner, asset_code, *, cutoff=None, stopped=False):
        cutoff = self.cutoff if cutoff is None else cutoff
        start = cutoff - timedelta(hours=1)
        lab = owner.lab
        category = EquipmentCategory.objects.create(lab=lab, name=asset_code)
        equipment = Equipment.objects.create(lab=lab, category=category, name=asset_code, asset_code=asset_code)
        booking = Reservation.objects.create(
            membership=owner, equipment=equipment, start_at=start, end_at=cutoff, effective_end_at=cutoff,
            status="COMPLETED" if stopped else "IN_USE", approval_method="AUTO",
            lab_name_snapshot=lab.name, equipment_name_snapshot=equipment.name,
        )
        ReservationSlot.objects.create(reservation=booking, equipment=equipment, slot_start=start)
        active = UsageRecord.objects.create(
            reservation=booking, started_at=start, ended_at=cutoff if stopped else None, start_condition="NORMAL",
        )
        if not stopped:
            ActiveUsage.objects.create(usage=active, equipment=equipment)
        return active

    def process(self, now, *ids):
        with patch.object(usage_overdue.timezone, "now", return_value=now):
            return usage_overdue.process_due_usages(lab_id=self.lab.pk, usage_ids=ids)

    def test_candidates_and_worker_bind_actual_scope_and_inclusive_cutoff(self):
        due = self.usage(self.owner, "due")
        future = self.usage(self.owner, "future", cutoff=self.cutoff + timedelta(minutes=30))
        stopped = self.usage(self.owner, "ended", stopped=True)
        foreign = self.usage(self.other_owner, "foreign")
        unbound = self.usage(self.owner, "misbound")
        ActiveUsage.objects.filter(usage=unbound).delete()
        ActiveUsage.objects.filter(usage=foreign).update(equipment=unbound.reservation.equipment)

        before = self.cutoff - timedelta(microseconds=1)
        self.assertEqual(list_due_usage_ids(now=before), [])
        self.assertEqual(list_due_usage_ids(now=self.cutoff, limit=1), [due.pk])
        self.assertEqual(list_due_usage_ids(now=self.cutoff, after_id=due.pk), [])
        for invalid in ({"now": self.cutoff.replace(tzinfo=None)}, {"after_id": 2**63}, {"limit": 101}, {"lab_id": True}):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidInput):
                list_due_usage_ids(**({"now": self.cutoff} | invalid))
        for invalid_ids in ([False], [0], [2**63], [due.pk] * 101):
            with self.assertRaises(InvalidInput):
                self.process(self.cutoff, *invalid_ids)
        ids = (due.pk, due.pk, future.pk, stopped.pk, foreign.pk, unbound.pk)
        self.assertEqual(self.process(before, *ids), [])
        self.assertEqual(self.process(self.cutoff, *ids), [due.pk])
        self.assertEqual(self.process(self.cutoff, *ids), [])
        self.assertEqual(list_due_usage_ids(now=self.cutoff, lab_id=self.lab.pk), [])
        event = UsageAnomaly.objects.get(usage=due)
        self.assertEqual((event.anomaly_type, event.occurred_at, event.detected_at),
                         ("OVERDUE", self.cutoff, self.cutoff))
        log = AuditLog.objects.get(action="USAGE_OVERDUE")
        self.assertEqual((log.actor_id, log.actor_role, log.lab_id, log.target_type, log.target_id),
                         (None, "SYSTEM", self.lab.pk, "USAGE_RECORD", due.pk))
        self.assertEqual((log.before_data, log.after_data), (None, {"anomaly_type": "OVERDUE"}))
        self.assertCountEqual(Notification.objects.values_list("recipient_id", "event_type", "target_id", "event_key"), [
            (self.owner.user_id, "USAGE_ANOMALY_USER", due.pk, f"usage_anomaly:{event.pk}:1:overdue"),
            (self.leader.user_id, "USAGE_ANOMALY_LEADER", due.pk, f"usage_anomaly:{event.pk}:1:overdue"),
        ])
        due.refresh_from_db()
        due.reservation.refresh_from_db()
        self.assertEqual((due.authorization_ended_at, due.authorization_end_reason), (self.cutoff, "OVERDUE"))
        self.assertEqual((due.ended_at, due.reservation.status), (None, "IN_USE"))
        self.assertTrue(ActiveUsage.objects.filter(usage=due).exists())
        self.assertTrue(due.reservation.slots.exists())

    def test_actual_use_projection_includes_historical_membership_but_only_real_local_markers(self):
        active = self.usage(self.owner, "active")
        second = self.usage(self.owner, "second")
        self.usage(self.owner, "stopped", stopped=True)
        self.usage(self.other_owner, "foreign")
        incorrect = self.usage(self.owner, "incorrect")
        ActiveUsage.objects.filter(usage=incorrect).delete()
        LabMembership.objects.filter(pk=self.owner.pk).update(
            status="ENDED", active_marker=None, ended_at=self.cutoff,
        )
        User.objects.filter(pk=self.user.pk).update(is_active=False)

        filters = {"lab_id": self.lab.pk, "user_id": self.user.pk}
        self.assertEqual(list_actual_usage_details(**filters, limit=1), [{
            "id": active.pk, "started_at": active.started_at, "authorization_ended_at": None,
            "membership_id": self.owner.pk, "equipment_id": active.reservation.equipment_id,
            "user_id": self.user.pk, "reservation_end_at": self.cutoff,
        }])
        self.assertEqual(
            [row["id"] for row in list_actual_usage_details(**filters, after_id=active.pk)], [second.pk],
        )
        self.assertEqual(list_actual_usage_details(**filters, membership_id=self.other_owner.pk), [])
        with self.assertRaises(InvalidInput):
            list_actual_usage_details(**filters, limit=101)

    def test_overdue_keeps_earlier_authorization_end(self):
        usage = self.usage(self.owner, "early")
        earlier = self.cutoff - timedelta(minutes=30)
        UsageRecord.objects.filter(pk=usage.pk).update(
            authorization_ended_at=earlier, authorization_end_reason="EQUIPMENT_FAULT",
        )
        UsageAnomaly.objects.create(usage=usage, anomaly_type="EQUIPMENT_FAULT", occurred_at=earlier, detected_at=earlier)
        self.assertEqual(self.process(self.cutoff, usage.pk), [usage.pk])
        usage.refresh_from_db()
        self.assertEqual((usage.authorization_ended_at, usage.authorization_end_reason), (earlier, "EQUIPMENT_FAULT"))
        self.assertCountEqual(UsageAnomaly.objects.values_list("anomaly_type", flat=True), ["EQUIPMENT_FAULT", "OVERDUE"])
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

    def test_rejected_leader_notification_rolls_back_required_writes(self):
        usage = self.usage(self.owner, "rollback")
        insert = f"INSERT INTO {connection.ops.quote_name(Notification._meta.db_table)} "
        column = connection.ops.quote_name("target_id")

        def reject_leader(execute, sql, params, many, context):
            if sql.startswith(insert) and "USAGE_ANOMALY_LEADER" in (params or ()):
                self.assertTrue(Notification.objects.filter(target_id=usage.pk, event_type="USAGE_ANOMALY_USER").exists())
                self.assertTrue(AuditLog.objects.filter(target_id=usage.pk, action="USAGE_OVERDUE").exists())
                self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="OVERDUE").exists())
                columns = sql[sql.index("(") + 1:sql.index(")")].split(", ")
                values = list(params)
                values[columns.index(column)] = 0
                return execute(sql, tuple(values), many, context)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(reject_leader), self.assertRaises(IntegrityError) as raised:
            self.process(self.cutoff, usage.pk)
        self.assertEqual(raised.exception.args[0], 3819)
        usage.refresh_from_db()
        self.assertIsNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def eligibility_ctx(self, actor, role=ActorRole.LEADER):
        return OperationContext(
            actor.pk, role, Scope.LAB, self.lab.pk, self.cutoff - timedelta(minutes=5),
            "eligibility-request", "eligibility-event", None,
        )

    def mark_eligibility(self, ctx, *usages, **kwargs):
        options = {"anomaly_type": UsageAnomaly.Type.POLICY_CHANGED} | kwargs
        ids = [usage.pk for usage in usages]
        with business_transaction():
            lock_users(user_ids={
                ctx.actor_id, self.owner.user_id, self.leader.user_id,
                *(usage.reservation.membership.user_id for usage in usages),
            })
            list(Reservation.objects.filter(pk__in=[usage.reservation_id for usage in usages])
                 .select_for_update().order_by("pk"))
            list(UsageRecord.objects.filter(pk__in=ids).select_for_update().order_by("pk"))
            list(ActiveUsage.objects.filter(usage_id__in=ids).select_for_update().order_by("pk"))
            return usage_overdue.mark_usage_anomalies_with_events(ctx=ctx, usage_ids=ids, **options)

    def test_eligibility_revalidates_lab_leader_and_all_target_ids(self):
        local = self.usage(self.owner, "elig-local")
        foreign = self.usage(self.other_owner, "elig-foreign")
        local_leader = self.eligibility_ctx(self.leader.user)
        outsider = self.eligibility_ctx(self.other_owner.user)
        with self.assertRaises(ResourceNotFound):
            self.mark_eligibility(outsider, local)
        with self.assertRaises(ResourceNotFound):
            self.mark_eligibility(local_leader, local, foreign)
        with self.assertRaises(AccessDenied):
            self.mark_eligibility(replace(local_leader, actor_role=ActorRole.MEMBER), local)
        with self.assertRaises(InvalidInput):
            self.mark_eligibility(local_leader, local, anomaly_type=UsageAnomaly.Type.MEMBERSHIP_LOST)
        with self.assertRaises(InvalidInput):
            self.mark_eligibility(local_leader, local, occurred_at=local_leader.now + timedelta(seconds=1))
        with self.assertRaises(InvalidInput):
            self.mark_eligibility(local_leader, local, occurred_at=local.started_at - timedelta(seconds=1))
        self.assertFalse(UsageAnomaly.objects.exists())

    def test_account_eligibility_binds_only_the_disabled_business_owner(self):
        admin = User.objects.create_user(username="elig-admin", account_type=User.AccountType.ADMIN)
        ctx = self.eligibility_ctx(admin, ActorRole.PLATFORM_ADMIN)
        disabled = self.usage(self.owner, "elig-disabled")
        unrelated = self.usage(self.leader, "elig-unrelated")
        options = {"anomaly_type": UsageAnomaly.Type.ACCOUNT_DISABLED, "affected_user_id": self.owner.user_id}

        with self.assertRaises(ResourceNotFound):
            self.mark_eligibility(ctx, disabled, **options)
        User.objects.filter(pk=self.owner.user_id).update(is_active=False)
        with self.assertRaises(ResourceNotFound):
            self.mark_eligibility(ctx, disabled, unrelated, **options)
        with self.assertRaises(AccessDenied):
            self.mark_eligibility(replace(ctx, actor_id=self.leader.user_id), disabled, **options)
        User.objects.filter(pk=admin.pk).update(is_active=False)
        with self.assertRaises(AccessDenied):
            self.mark_eligibility(ctx, disabled, **options)
        self.assertFalse(UsageAnomaly.objects.exists())

    def test_eligibility_rechecks_actual_marker_and_avoids_stopped_usage(self):
        stopped = self.usage(self.owner, "elig-stopped", stopped=True)
        unbound = self.usage(self.owner, "elig-no-marker")
        ActiveUsage.objects.filter(usage=unbound).delete()
        ctx = self.eligibility_ctx(self.leader.user)
        self.assertEqual(self.mark_eligibility(ctx, stopped), [])
        with self.assertRaises(ServiceUnavailable):
            self.mark_eligibility(ctx, unbound)
        self.assertFalse(UsageAnomaly.objects.exists())

    def test_eligibility_rejected_audit_receipt_rolls_back_anomaly_and_authorization(self):
        usage = self.usage(self.owner, "elig-audit-rejected")
        ctx = self.eligibility_ctx(self.leader.user)

        def reject(**params):
            self.assertTrue(UsageAnomaly.objects.filter(
                usage=usage, anomaly_type=UsageAnomaly.Type.QUALIFICATION_LOST,
            ).exists())
            self.assertEqual(params["ctx"].actor_id, ctx.actor_id)
            self.assertEqual(params["target_id"], usage.pk)
            self.assertEqual(params["after_data"], {"anomaly_type": "QUALIFICATION_LOST"})
            return None

        with patch.object(usage_overdue.audit, "record_event", side_effect=reject), self.assertRaises(ServiceUnavailable):
            self.mark_eligibility(ctx, usage, anomaly_type=UsageAnomaly.Type.QUALIFICATION_LOST)
        usage.refresh_from_db()
        self.assertIsNone(usage.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertFalse(UsageAnomaly.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_two_worker_connections_write_one_event(self):
        usage = self.usage(self.owner, "competing")
        ready = Barrier(2, timeout=8)

        def process():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    connection_id = cursor.fetchone()[0]
                ready.wait()
                return connection_id, usage_overdue.process_due_usages(lab_id=self.lab.pk, usage_ids=[usage.pk])
            finally:
                connection.close()

        with patch.object(usage_overdue.timezone, "now", return_value=self.cutoff), ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(process), pool.submit(process)]
            first, second = (call.result(timeout=12) for call in calls)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(sorted((first[1], second[1])), [[], [usage.pk]])
        self.assertEqual(UsageAnomaly.objects.filter(usage=usage, anomaly_type="OVERDUE").count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="USAGE_OVERDUE", target_id=usage.pk).count(), 1)
        self.assertEqual(Notification.objects.filter(target_type="USAGE_RECORD", target_id=usage.pk).count(), 2)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
