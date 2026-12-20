from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from django.urls import reverse

from common.enums import ActorRole
from org.models import LabMembership
from qualification.models import Qualification
from reservation.models import Reservation, ReservationSlot
from usage.models import ActiveUsage, UsageRecord

from .models import Notification
from .services import NotificationContractError, NotificationEventConflict
from .targets import resolve_notification_target
from .test_notifications_mysql import NotificationWriteCase


class ReminderNotificationMySQLTests(NotificationWriteCase):
    def setUp(self):
        super().setUp()
        now = self.ctx.now
        self.grant = Qualification.objects.create(
            membership=self.membership, category=self.category, training_version=self.category.training_version,
            valid_from=now - timedelta(days=2), granted_by=self.leader, training_date=now.date(),
            expires_at=now + timedelta(days=4), lab_name_snapshot=self.lab.name,
            category_name_snapshot=self.category.name,
        )
        next_slot = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0) + timedelta(minutes=30)
        self.booking = self.reservation("APPROVED", start_at=next_slot, end_at=next_slot + timedelta(minutes=30),
                                        effective_end_at=next_slot + timedelta(minutes=30))
        ReservationSlot.objects.create(reservation=self.booking, equipment=self.equipment, slot_start=next_slot)
        current = self.reservation("IN_USE", start_at=next_slot - timedelta(minutes=30), end_at=next_slot,
                                   effective_end_at=next_slot)
        self.use = UsageRecord.objects.create(reservation=current, started_at=current.start_at, start_condition="NORMAL")
        ActiveUsage.objects.create(usage=self.use, equipment=self.equipment)
        self.events = (
            ("QUALIFICATION_EXPIRING_WEEK", "QUALIFICATION", self.grant.pk, "expires_week", now),
            ("QUALIFICATION_EXPIRING_DAY", "QUALIFICATION", self.grant.pk, "expires_day", now + timedelta(days=3)),
            ("RESERVATION_STARTING_SOON", "RESERVATION", self.booking.pk, "starting_soon", now),
            ("USAGE_ENDING_SOON", "USAGE_RECORD", self.use.pk, "ending_soon", next_slot - timedelta(minutes=10)),
        )

    def arguments(self, event):
        kind, target, pk, purpose, now = event
        key = f"{target.lower()}:{pk}:1:{purpose}"
        return dict(event_type=kind, target_type=target, target_id=pk, event_key=key,
                    ctx=replace(self.ctx, now=now, event_key=key))

    def test_first_delivery_binds_real_subject_and_requires_system_scope_key_and_empty_data(self):
        for event in self.events:
            args = self.arguments(event)
            context = args["ctx"]
            for changes in (
                {"ctx": replace(context, actor_id=self.leader.pk, actor_role=ActorRole.LEADER)},
                {"ctx": replace(context, lab_id=self.other_lab.pk)},
                {"ctx": replace(context, event_key="other")},
                {"target_id": args["target_id"] + 1},
                {"data": {"description": "free text"}},
            ):
                with self.subTest(event=event[0], changes=changes), self.assertRaises(NotificationContractError):
                    with self.locked():
                        self.notify(self.member, **(args | changes))
            for recipients in ([self.leader.pk], [self.member.pk, self.leader.pk], []):
                with self.subTest(event=event[0], recipients=recipients), self.assertRaises(NotificationContractError):
                    with self.locked():
                        self.batch(recipients, **args)
            with self.locked():
                row = self.notify(self.member, **args)
            self.assertEqual((row.event_type, row.event_key, row.target_id, row.lab_id, row.created_at),
                             (args["event_type"], args["event_key"], args["target_id"], self.lab.pk, context.now))
        self.assertEqual(Notification.objects.count(), 4)

    def test_historical_replay_after_cancellation_preserves_original_read_receipt(self):
        args = self.arguments(self.events[2])
        with self.locked():
            row = self.notify(self.member, **args)
        read_at = args["ctx"].now + timedelta(seconds=1)
        Notification.objects.filter(pk=row.pk).update(read_at=read_at)
        Reservation.objects.filter(pk=self.booking.pk).update(status=Reservation.Status.CANCELLED)
        ctx = replace(args["ctx"], now=read_at + timedelta(days=1))
        with self.locked():
            replay = self.notify(self.member, **(args | {"ctx": ctx}))
        self.assertEqual((replay.pk, replay.created_at, replay.read_at), (row.pk, row.created_at, read_at))
        with self.assertRaises(NotificationEventConflict), self.locked():
            self.notify(self.member, **(args | {"ctx": replace(ctx, lab_id=self.other_lab.pk)}))
        with self.assertRaises(NotificationContractError), self.locked():
            self.notify(self.leader, **args)
        self.assertEqual(Notification.objects.count(), 1)

    def test_each_reminder_links_only_to_the_owners_current_authorized_detail(self):
        password = uuid4().hex
        self.member.set_password(password)
        self.member.save(update_fields=["password"])
        login = self.client.post(reverse("accounts:login"), {"username": self.member.username, "password": password})
        self.assertEqual(login.status_code, 302)
        routes = ("qualification:my_detail", "qualification:my_detail", "reservation:my_detail", "usage:my_detail")
        with self.locked():
            rows = [self.notify(self.member, **self.arguments(event)) for event in self.events]
        for row, route in zip(rows, routes, strict=True):
            detail = reverse(route, args=(self.lab.pk, row.target_id))
            page = self.client.get(reverse("notice:notification_detail", args=(row.pk,)))
            self.assertContains(page, f'href="{detail}"')
            self.assertEqual(self.client.get(detail).status_code, 200)
            self.assertIsNone(resolve_notification_target(account=self.leader, notification_id=row.pk))

        Qualification.objects.filter(pk=self.grant.pk).update(status=Qualification.Status.REVOKED, active_marker=None)
        self.assertIsNone(resolve_notification_target(account=self.member, notification_id=rows[0].pk))
        LabMembership.objects.filter(pk=self.membership.pk).update(status="ENDED", active_marker=None,
                                                                   ended_at=self.ctx.now)
        LabMembership.objects.create(lab=self.lab, user=self.member, role=LabMembership.Role.LEADER)
        for row, route in zip(rows, routes, strict=True):
            page = self.client.get(reverse("notice:notification_detail", args=(row.pk,)))
            self.assertContains(page, row.content)
            self.assertIsNone(page.context["target_url"])
            self.assertEqual(self.client.get(reverse(route, args=(self.lab.pk, row.target_id))).status_code, 404)
