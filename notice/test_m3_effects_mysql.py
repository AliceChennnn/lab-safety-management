from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.enums import ActorRole
from fault import selectors as fault_selectors
from fault.models import FaultReport
from org.models import LabMembership
from reservation.models import Reservation
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord

from .models import Notification
from .services import NotificationContractError
from .test_notifications_mysql import NotificationWriteCase


class LifecycleNotificationTests(NotificationWriteCase):
    def params_for(self, event, target, pk, key, role=ActorRole.LEADER):
        actor = {ActorRole.LEADER: self.leader.pk, ActorRole.SYSTEM: None,
                 ActorRole.PLATFORM_ADMIN: self.admin.pk}[role]
        ctx = replace(self.ctx, actor_id=actor, actor_role=role, event_key=key)
        return dict(event_type=event, target_type=target, target_id=pk, event_key=key, ctx=ctx)

    def audit(self, params, action, before, after, reason="", **changes):
        ctx = params["ctx"]
        fields = dict(actor_id=ctx.actor_id, actor_role=ctx.actor_role, scope=ctx.scope, lab_id=ctx.lab_id,
                      occurred_at=ctx.now, request_id=ctx.request_id, action=action, result=Result.SUCCESS,
                      target_type=params["target_type"], target_id=params["target_id"],
                      reason_code=reason, before_data=before, after_data=after)
        return AuditLog.objects.create(**(fields | changes))

    def cancellation(self, reason, role=ActorRole.LEADER):
        actor = {ActorRole.LEADER: self.leader.pk, ActorRole.SYSTEM: None,
                 ActorRole.PLATFORM_ADMIN: self.admin.pk}[role]
        row = self.reservation("CANCELLED", cancelled_at=self.ctx.now, cancelled_by_id=actor,
                               cancel_reason=reason)
        suffix = "cancelled_by_fault" if reason == "FAULT_CONFIRMED" else "cancelled"
        return self.params_for("RESERVATION_" + suffix.upper(), "RESERVATION", row.pk,
                               f"reservation:{row.pk}:1:{suffix}", role)

    def cancel_log(self, params, reason, **changes):
        return self.audit(params, "RESERVATION_CANCELLED", {"status": "APPROVED"},
                          {"status": "CANCELLED"}, reason, **changes)

    def test_all_causes_owner_keys_and_replay(self):
        with self.locked():
            for reason, role in (
                ("FAULT_CONFIRMED", ActorRole.LEADER), ("QUALIFICATION_REVOKED", ActorRole.LEADER),
                ("QUALIFICATION_EXPIRED", ActorRole.SYSTEM), ("QUALIFICATION_LOST", ActorRole.LEADER),
                ("POLICY_CHANGED", ActorRole.LEADER), ("ACCOUNT_DISABLED", ActorRole.PLATFORM_ADMIN),
            ):
                params = self.cancellation(reason, role)
                with self.assertRaises(NotificationContractError):
                    self.notify(self.member, **params)
                self.cancel_log(params, reason)
                with self.assertRaises(NotificationContractError):
                    self.batch([], **params)
                if reason == "ACCOUNT_DISABLED":
                    with self.assertRaises(NotificationContractError):
                        self.notify(self.member, **params)
                    User.objects.filter(pk=self.member.pk).update(is_active=False)
                with self.assertRaises(NotificationContractError):
                    self.notify(self.outsider, **params)
                with self.assertRaises(NotificationContractError):
                    self.notify(self.member, **(params | {"ctx": replace(params["ctx"], event_key="other")}))
                row = self.notify(self.member, **params)
                User.objects.filter(pk=self.member.pk).update(is_active=True)
                retry = replace(params["ctx"], now=self.ctx.now + timedelta(days=1), request_id="retry")
                self.assertEqual(self.notify(self.member, **(params | {"ctx": retry})), row)
        self.assertEqual(Notification.objects.count(), 6)
        self.assertEqual(Notification.objects.values("content").distinct().count(), 6)

    def test_equipment_archive_cancellation_requires_leader_owner_and_matching_audit(self):
        reason = "EQUIPMENT_ARCHIVED"
        with self.locked():
            self.equipment.status = "ARCHIVED"
            self.equipment.booking_open = False
            self.equipment.save(update_fields=["status", "booking_open"])
            for role in (ActorRole.SYSTEM, ActorRole.PLATFORM_ADMIN):
                params = self.cancellation(reason, role)
                self.cancel_log(params, reason)
                with self.assertRaises(NotificationContractError):
                    self.notify(self.member, **params)
            wrong = self.cancellation(reason)
            self.cancel_log(wrong, "POLICY_CHANGED")
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **wrong)
            for before in ("PENDING", "APPROVED"):
                params = self.cancellation(reason)
                record_event(
                    ctx=params["ctx"], action=Action.RESERVATION_CANCELLED, result=Result.SUCCESS,
                    target_type="RESERVATION", target_id=params["target_id"], reason_code=reason,
                    before_data={"status": before}, after_data={"status": "CANCELLED"},
                )
                with self.assertRaises(NotificationContractError):
                    self.batch([self.member.pk, self.leader.pk], **params)
                row = self.notify(self.member, **params)
                self.assertEqual(row.content, "因设备已归档，你的一项预约已取消。")
                self.assertEqual(row.event_key, f"reservation:{params['target_id']}:1:cancelled")
                self.assertEqual(self.notify(self.member, **params), row)
        self.assertEqual(Notification.objects.count(), 2)

    def test_legacy_cancellation_still_accepts_empty_batch(self):
        with self.locked():
            self.assertEqual(self.batch([], **self.cancellation("LEADER_CANCELLED")), [])

    def test_fault_cannot_be_sent_as_generic_or_vice_versa(self):
        with self.locked():
            for reason, other in (("FAULT_CONFIRMED", "cancelled"), ("POLICY_CHANGED", "cancelled_by_fault")):
                params = self.cancellation(reason)
                self.cancel_log(params, reason)
                pk = params["target_id"]
                wrong = self.params_for("RESERVATION_" + other.upper(), "RESERVATION", pk,
                                        f"reservation:{pk}:1:{other}")
                with self.assertRaises(NotificationContractError):
                    self.notify(self.member, **wrong)
        self.assertFalse(Notification.objects.exists())

    def test_duplicate_audits_and_unknown_reason_rejected(self):
        with self.locked():
            params = self.cancellation("POLICY_CHANGED")
            self.cancel_log(params, "POLICY_CHANGED")
            self.cancel_log(params, "POLICY_CHANGED")
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **params)
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **self.cancellation("policy_changed"))

    def test_wrong_audit_and_operator(self):
        with self.locked():
            for change in (
                dict(actor_id=self.outsider.pk), dict(request_id="other"), dict(result=Result.FAILED),
                dict(occurred_at=self.ctx.now - timedelta(seconds=1)), dict(target_type="USER"),
                dict(reason_code="QUALIFICATION_REVOKED"), dict(before_data={"status": "COMPLETED"}),
                dict(after_data={"status": "CANCELLED", "extra": True}), dict(lab_id=self.other_lab.pk),
            ):
                params = self.cancellation("POLICY_CHANGED")
                self.cancel_log(params, "POLICY_CHANGED", **change)
                with self.subTest(change=change), self.assertRaises(NotificationContractError):
                    self.notify(self.member, **params)
            params = self.cancellation("QUALIFICATION_LOST", ActorRole.SYSTEM)
            self.cancel_log(params, "QUALIFICATION_LOST")
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **params)

    def dismissal(self):
        pk = self.fault_params(status="DISMISSED", closed_by=self.leader, closed_at=self.ctx.now)["target_id"]
        return self.params_for("FAULT_DISMISSED", "FAULT_REPORT", pk, f"fault_report:{pk}:1:dismissed")

    def test_wrong_closer_and_missing_selector_fail_closed(self):
        with self.locked():
            params = self.dismissal()
            self.audit(params, "FAULT_DISMISSED", {"status": "REPORTED"}, {"status": "DISMISSED"})
            with patch("notice.services.fault_selectors", object()):
                with self.assertRaisesRegex(NotificationContractError, "selector"):
                    self.notify(self.member, **params)
            FaultReport.objects.filter(pk=params["target_id"]).update(closed_by=self.outsider)
            with self.assertRaisesRegex(NotificationContractError, "dismissal mismatch"):
                self.notify(self.member, **params)

    def test_dismissal_real_selector_requires_exact_set_and_replays_history(self):
        with self.locked():
            params = self.dismissal()
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **params)
            record_event(
                ctx=params["ctx"], action=Action.FAULT_DISMISSED, result=Result.SUCCESS,
                target_type="FAULT_REPORT", target_id=params["target_id"],
                before_data={"status": "REPORTED"}, after_data={"status": "DISMISSED"},
            )
            start = self.ctx.now + timedelta(hours=1)
            end = start + timedelta(hours=1)
            self.reservation("APPROVED", membership=LabMembership.objects.get(lab=self.lab, user=self.leader),
                             start_at=start, end_at=end, effective_end_at=end)
            for ids in ([self.member.pk], [self.leader.pk],
                        [self.member.pk, self.leader.pk, self.outsider.pk]):
                with self.subTest(ids=ids), self.assertRaisesRegex(NotificationContractError, "recipient set"):
                    self.batch(ids, **params)
                self.assertFalse(Notification.objects.exists())
            row, other = self.batch([self.member.pk, self.leader.pk, self.member.pk], **params)
            self.assertEqual(other.recipient_id, self.leader.pk)
            with self.assertRaises(NotificationContractError):
                self.batch([self.member.pk, self.outsider.pk], **params)
            with patch.object(fault_selectors, "get_fault_dismissal_recipient_ids",
                              side_effect=AssertionError("historical lookup")):
                self.assertEqual(self.notify(self.member, **params), row)
        self.assertEqual(Notification.objects.count(), 2)

    def test_dismissal_mixed_batch_checks_entire_request_and_preserves_receipt(self):
        with self.locked(), patch.object(
            fault_selectors, "get_fault_dismissal_recipient_ids", create=True,
            return_value=(self.member.pk,),
        ) as selector:
            params = self.dismissal()
            self.audit(params, "FAULT_DISMISSED", {"status": "REPORTED"}, {"status": "DISMISSED"})
            row = self.notify(self.member, **params)
            Notification.objects.filter(pk=row.pk).update(read_at=self.ctx.now)
            original = Notification.objects.values().get(pk=row.pk)
            requested = [self.leader.pk, self.member.pk, self.leader.pk]
            # The pending leader alone matches the first result, but the old recipient is extra.
            for expected in ((self.leader.pk,), (self.member.pk, self.leader.pk, self.outsider.pk)):
                selector.return_value = expected
                with self.subTest(expected=expected), self.assertRaisesRegex(NotificationContractError, "recipient set"):
                    self.batch(requested, **params)
                self.assertEqual(list(Notification.objects.values()), [original])

            selector.return_value = (self.member.pk, self.leader.pk)
            selector.reset_mock()
            new, prior = self.batch(requested, **params)
            selector.assert_called_once_with(lab_id=self.lab.pk, fault_id=params["target_id"], now=self.ctx.now)
            self.assertEqual((new.recipient_id, prior.pk, prior.read_at), (self.leader.pk, row.pk, self.ctx.now))
            self.assertEqual(Notification.objects.values().get(pk=row.pk), original)
            selector.reset_mock()
            self.assertEqual(self.batch([self.member.pk], **params), [prior])
            self.assertEqual(self.batch(requested, **params), [new, prior])
            selector.assert_not_called()
        self.assertEqual(Notification.objects.count(), 2)

    def usage_params(self, reason, role):
        start = self.ctx.now - timedelta(minutes=5)
        usage = UsageRecord.objects.create(
            reservation=self.reservation("IN_USE"), started_at=start, start_condition="NORMAL",
            authorization_ended_at=start, authorization_end_reason="EQUIPMENT_FAULT",
        )
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        anomaly = UsageAnomaly.objects.create(usage=usage, anomaly_type=reason,
                                              occurred_at=self.ctx.now, detected_at=self.ctx.now)
        return self.params_for("USAGE_ANOMALY_USER", "USAGE_RECORD", usage.pk,
                               f"usage_anomaly:{anomaly.pk}:1:{reason.lower()}", role)

    def test_anomaly_owner_leader_and_earlier_termination(self):
        with self.locked():
            for reason, role in (("QUALIFICATION_LOST", ActorRole.LEADER),
                                 ("QUALIFICATION_LOST", ActorRole.SYSTEM),
                                 ("POLICY_CHANGED", ActorRole.LEADER),
                                 ("ACCOUNT_DISABLED", ActorRole.PLATFORM_ADMIN)):
                params = self.usage_params(reason, role)
                if reason == "ACCOUNT_DISABLED":
                    User.objects.filter(pk=self.member.pk).update(is_active=False)
                with self.assertRaises(NotificationContractError):
                    self.notify(self.member, **params)
                self.audit(params, "USAGE_ANOMALY_MARKED", None, {"anomaly_type": reason})
                with self.assertRaises(NotificationContractError):
                    self.notify(self.outsider, **params)
                leaders = params | {"event_type": "USAGE_ANOMALY_LEADER"}
                with self.assertRaises(NotificationContractError):
                    self.batch([self.leader.pk, self.member.pk], **leaders)
                row = self.notify(self.member, **params)
                self.notify(self.leader, **leaders)
                usage = UsageRecord.objects.get(pk=params["target_id"])
                self.assertEqual(usage.authorization_end_reason, "EQUIPMENT_FAULT")
                self.assertEqual(usage.activeusage.equipment_id, self.equipment.pk)
                usage.activeusage.delete()
                usage.ended_at = self.ctx.now
                usage.save(update_fields=["ended_at"])
                self.assertEqual(self.notify(self.member, **params), row)
        self.assertEqual(Notification.objects.count(), 8)

    def test_missing_occupation_or_wrong_snapshot(self):
        with self.locked():
            params = self.usage_params("POLICY_CHANGED", ActorRole.LEADER)
            self.audit(params, "USAGE_ANOMALY_MARKED", None, {"anomaly_type": "QUALIFICATION_LOST"})
            with self.assertRaises(NotificationContractError):
                self.notify(self.member, **params)
            ActiveUsage.objects.get(usage_id=params["target_id"]).delete()
            with self.assertRaisesRegex(NotificationContractError, "occupation"):
                self.notify(self.member, **params)

    def test_bad_second_delivery_rolls_back_changes(self):
        with self.assertRaises(NotificationContractError), self.locked():
            params = self.cancellation("FAULT_CONFIRMED")
            self.cancel_log(params, "FAULT_CONFIRMED")
            self.notify(self.member, **params)
            self.assertEqual(Notification.objects.count(), 1)
            self.notify(self.member, **self.dismissal())
        self.assertFalse(Notification.objects.exists())
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Reservation.objects.filter(status="CANCELLED").exists())
