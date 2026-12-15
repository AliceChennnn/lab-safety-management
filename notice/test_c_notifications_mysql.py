from dataclasses import replace

from accounts.models import User
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from org.models import LabMembership
from reservation.models import Reservation
from usage.models import UsageAnomaly, UsageRecord

from .models import Notification
from .services import NotificationContractError
from .test_notifications_mysql import NotificationWriteCase


class CNotificationTests(NotificationWriteCase):
    def setUp(self):
        super().setUp()
        self.leader_membership = LabMembership.objects.get(user=self.leader)
        self.foreign = LabMembership.objects.get(user=self.outsider)
        self.usage = UsageRecord.objects.create(pk=91, reservation=self.reservation("IN_USE"), start_condition="NORMAL")
        self.anomaly = UsageAnomaly.objects.create(
            pk=72, usage=self.usage, anomaly_type="OVERDUE", occurred_at=self.ctx.now,
        )

    def reject(self, recipient, params, **changes):
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(recipient, **(params | changes))

    def res_params(self, row, event, purpose):
        return dict(
            event_type=event, target_type="RESERVATION", target_id=row.pk,
            event_key=f"reservation:{row.pk}:1:{purpose}",
        )

    def usage_params(self, purpose="overdue", *, leader=False):
        return dict(
            event_type="USAGE_ANOMALY_LEADER" if leader else "USAGE_ANOMALY_USER",
            target_type="USAGE_RECORD", target_id=self.usage.pk,
            event_key=f"usage_anomaly:{self.anomaly.pk}:1:{purpose}",
        )

    def test_reservation_state_method_recipient_and_key(self):
        for status, event, purpose, recipient, wrong in (
            ("PENDING", "MANUAL_RESERVATION_SUBMITTED", "submitted", self.leader, self.member),
            ("APPROVED", "MANUAL_RESERVATION_APPROVED", "approved", self.member, self.leader),
            ("REJECTED", "MANUAL_RESERVATION_REJECTED", "rejected", self.member, self.leader),
            ("CANCELLED", "RESERVATION_CANCELLED", "cancelled", self.member, self.leader),
            ("EXPIRED", "RESERVATION_EXPIRED", "expired", self.member, self.leader),
        ):
            with self.subTest(event=event):
                row = self.reservation("COMPLETED")
                params = self.res_params(row, event, purpose)
                self.reject(recipient, params)
                query = Reservation.objects.filter(pk=row.pk)
                query.update(status=status, approval_method="AUTO")
                if event.startswith("MANUAL_"):
                    self.reject(recipient, params)
                    query.update(approval_method="MANUAL")
                self.reject(wrong, params)
                self.reject(recipient, params, event_key=f"reservation:{row.pk}:2:{purpose}")
                self.reject(recipient, params, event_key=f"reservation:{row.pk}:1:other")
                self.reject(recipient, params, target_id=row.pk + 1)
                self.reject(recipient, params, ctx=replace(self.ctx, lab_id=self.other_lab.pk))
                with self.locked():
                    self.assertEqual(self.notify(recipient, **params).target_id, row.pk)
        self.assertEqual(Notification.objects.count(), 5)

    def test_missing_reservation_with_matching_key_is_rejected(self):
        self.reject(self.member, dict(target_id=999999, event_key="reservation:999999:1:expired"))
        self.assertFalse(Notification.objects.exists())

    def test_submission_excludes_leader_owner_and_replays_after_approval(self):
        LabMembership.objects.filter(pk=self.membership.pk).update(role="LEADER")
        row = self.reservation("PENDING")
        params = self.res_params(row, "MANUAL_RESERVATION_SUBMITTED", "submitted")
        self.reject(self.member, params)
        with self.locked():
            original = self.notify(self.leader, **params)
        Reservation.objects.filter(pk=row.pk).update(status="APPROVED")
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).pk, original.pk)
        self.assertEqual(Notification.objects.count(), 1)

    def test_passive_cancellations_and_usage_reach_former_disabled_member(self):
        LabMembership.objects.filter(pk=self.membership.pk).update(
            status="ENDED", active_marker=None, ended_at=self.ctx.now,
        )
        User.objects.filter(pk=self.member.pk).update(is_active=False)
        for reason in ("LEADER_CANCELLED", "LEAVE_APPROVED"):
            row = self.reservation("CANCELLED", cancel_reason=reason, approval_method="AUTO")
            params = self.res_params(row, "RESERVATION_CANCELLED", "cancelled")
            with self.locked():
                self.assertEqual(self.notify(self.member, **params).recipient_id, self.member.pk)
        with self.locked():
            self.assertEqual(self.notify(self.member, **self.usage_params()).target_id, self.usage.pk)

    def test_fault_reporter_may_receive_and_linked_user_can_differ(self):
        for usage in (None, self.usage):
            params = self.fault_params(reporter=self.leader_membership, usage=usage)
            self.reject(self.leader, params, event_key=f"fault_report:{params['target_id']}:1:review")
            self.reject(self.leader, params, target_id=params["target_id"] + 1)
            with self.locked():
                self.assertEqual(self.notify(self.leader, **params).recipient_id, self.leader.pk)

    def test_fault_rejects_wrong_reporter_device_status_and_missing_report(self):
        other = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="E2", name="Meter",
        )
        for params in (
            self.fault_params(reporter=self.foreign),
            self.fault_params(equipment=other, usage=self.usage),
            self.fault_params(status="CONFIRMED"),
            dict(self.fault_params(), target_id=999999, event_key="fault_report:999999:1:reported"),
        ):
            self.reject(self.leader, params)
        self.assertFalse(Notification.objects.exists())

    def test_all_three_events_reject_each_inconsistent_lab_relation(self):
        fault = self.fault_params(usage=self.usage)
        res = self.res_params(self.usage.reservation, "MANUAL_RESERVATION_APPROVED", "approved")
        row = Reservation.objects.filter(pk=self.usage.reservation_id)
        row.update(status="APPROVED")
        for query, field, bad, original in (
            (row, "membership", self.foreign, self.membership),
            (Equipment.objects.filter(pk=self.equipment.pk), "lab", self.other_lab, self.lab),
            (EquipmentCategory.objects.filter(pk=self.category.pk), "lab", self.other_lab, self.lab),
        ):
            with self.subTest(model=query.model):
                query.update(**{field: bad})
                owner = self.outsider if field == "membership" else self.member
                self.reject(owner, res)
                self.reject(owner, self.usage_params())
                self.reject(self.leader, fault)
                query.update(**{field: original})
        self.assertFalse(Notification.objects.exists())

    def test_anomaly_id_must_belong_to_target_and_match_purpose(self):
        other = UsageRecord.objects.create(pk=73, reservation=self.reservation("IN_USE"), start_condition="NORMAL")
        # A usage ID used as an anomaly ID even resolves to a real anomaly, on another record.
        UsageAnomaly.objects.create(
            pk=self.usage.pk, usage=other, anomaly_type="OVERDUE", occurred_at=self.ctx.now,
        )
        params = self.usage_params()
        for key in (
            "usage_anomaly:91:1:overdue", "usage_anomaly:74:1:overdue",
            "usage_anomaly:72:1:equipment_fault", "usage_record:72:1:overdue",
            "usage_anomaly:72:2:overdue", "usage_anomaly:72:1:unknown",
            f"usage_anomaly:{2**63}:1:overdue",
        ):
            with self.subTest(key=key):
                self.reject(self.member, params, event_key=key)
        self.reject(self.member, params, target_id=other.pk)
        self.reject(self.member, params, target_id=self.anomaly.pk)
        self.reject(self.member, params, target_type="USAGE_ANOMALY")
        self.reject(self.leader, params)
        self.reject(self.outsider, self.usage_params(leader=True))
        with self.locked():
            self.assertEqual(self.notify(self.member, **params).target_id, self.usage.pk)

    def test_both_anomalies_share_key_across_templates_and_exclude_owner_leader(self):
        LabMembership.objects.filter(pk=self.membership.pk).update(role="LEADER")
        for purpose in ("overdue", "equipment_fault"):
            if purpose == "equipment_fault":
                self.anomaly = UsageAnomaly.objects.create(
                    usage=self.usage, anomaly_type="EQUIPMENT_FAULT", occurred_at=self.ctx.now,
                )
            leaders = self.usage_params(purpose, leader=True)
            self.reject(self.member, leaders)
            with self.locked():
                owner = self.notify(self.member, **self.usage_params(purpose))
                leader = self.notify(self.leader, **leaders)
            self.assertEqual(owner.event_key, leader.event_key)
            self.assertEqual((owner.target_id, leader.target_id), (self.usage.pk, self.usage.pk))
        self.assertEqual(Notification.objects.count(), 4)

    def test_anomaly_mixed_batch_rechecks_binding_only_for_new_leader(self):
        params = self.usage_params(leader=True)
        with self.locked():
            original = self.notify(self.leader, **params)
        LabMembership.objects.create(user=self.outsider, lab=self.lab, role="LEADER")
        UsageAnomaly.objects.filter(pk=self.anomaly.pk).update(anomaly_type="EQUIPMENT_FAULT")
        with self.assertRaises(NotificationContractError), self.locked():
            self.batch([self.leader.pk, self.outsider.pk], **params)
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).pk, original.pk)
        self.assertEqual(Notification.objects.count(), 1)

    def test_fault_replay_survives_state_change_but_mixed_batch_rechecks_target(self):
        params = self.fault_params()
        with self.locked():
            original = self.notify(self.leader, **params)
        LabMembership.objects.filter(pk=self.membership.pk).update(role="LEADER")
        FaultReport.objects.filter(pk=params["target_id"]).update(status="DISMISSED")
        with self.assertRaises(NotificationContractError), self.locked():
            self.batch([self.leader.pk, self.member.pk], **params)
        with self.locked():
            self.assertEqual(self.notify(self.leader, **params).pk, original.pk)
        self.assertEqual(Notification.objects.count(), 1)
