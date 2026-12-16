from contextlib import nullcontext
from datetime import timedelta
from dataclasses import replace
from unittest.mock import Mock, patch

from django.template import Context, Template
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from equipment.models import Equipment
from fault.models import FaultReport

from . import announcement_events as events
from . import announcements
from .announcements import _text
from .models import Announcement, AnnouncementRevision


class AnnouncementRules(SimpleTestCase):
    def setUp(self):
        self.ctx = OperationContext(
            2, ActorRole.LEADER, Scope.LAB, 3, timezone.now(), "request", "fault:4:1:fault_confirmed", None,
        )

    def test_bounded_plain_text(self):
        for field, limit in (("title", 100), ("content", 4000)):
            self.assertEqual(AnnouncementRevision._meta.get_field(field).max_length, limit)
            self.assertEqual(_text(field, "字" * limit), "字" * limit)
            for value in ("   ", "x" * (limit + 1), None, 12):
                with self.assertRaises(InvalidInput):
                    _text(field, value)
        value = _text("content", " <script> & ")
        self.assertEqual(value, "<script> &")
        self.assertEqual(Template("{{ value }}").render(Context({"value": value})), "&lt;script&gt; &amp;")

    def test_revision_write_guards(self):
        row = AnnouncementRevision(pk=4)
        row._state.adding = False
        for operation in (row.save, row.delete, AnnouncementRevision.objects.all().delete,
                          lambda: AnnouncementRevision.objects.update(content="replacement"),
                          lambda: AnnouncementRevision.objects.bulk_create([row], update_conflicts=True)):
            with self.assertRaises(TypeError):
                operation()

    def test_event_whitelist_and_canonical_key(self):
        args = dict(lab_id=3, event_type="FAULT_CONFIRMED", event_key=self.ctx.event_key,
                    data={"fault_id": 4}, ctx=self.ctx)
        events._contract(**args)
        for bad in (
            dict(lab_id=1), dict(lab_id=True), dict(event_type="FAULT_SUSPECTED"),
            dict(event_type="REPAIR_COMPLETED"), dict(event_key="fault:4:2:fault_confirmed"),
            dict(data={"fault_id": 5}), dict(data={"fault_id": True}), dict(data=None),
            dict(data={"fault_id": 4, "content": "private"}),
            dict(ctx=replace(self.ctx, actor_role=ActorRole.MEMBER)),
            dict(ctx=replace(self.ctx, event_key="different")),
        ):
            with self.subTest(bad=bad), self.assertRaises(events.AnnouncementEventConflict):
                events._contract(**(args | bad))

    def test_resolution_messages_require_actual_outcome(self):
        fault = FaultReport(
            pk=4, equipment_id=7, status="RESOLVED", confirmed_by_id=2, confirmed_at=self.ctx.now,
            closed_at=self.ctx.now, closed_by_id=2, description="private",
        )
        equipment = Equipment(pk=7, name="真实设备", status="AVAILABLE", booking_open=False)
        with (
            patch.object(events, "require_lab_leader"),
            patch.object(FaultReport.objects, "filter") as rows,
            patch.object(events, "get_equipment_in_lab", return_value=equipment),
            patch.object(events, "get_open_fault", return_value=None),
            patch.object(events.FaultBookingRecovery.objects, "filter") as recoveries,
        ):
            recoveries.return_value.first.return_value = None
            rows.return_value.only.return_value.first.return_value = fault
            key = "fault:4:1:repair_completed"
            title, content, verify = events.fault_message(
                lab_id=3, event_type="REPAIR_COMPLETED", event_key=key, data={"fault_id": 4},
                ctx=replace(self.ctx, event_key=key),
            )
            self.assertNotIn("private", title + content)
            self.assertIn("真实设备", content)
            self.assertIn("已完成维修，暂未开放预约", content)
            verify()
            equipment.booking_open = True
            with self.assertRaises(events.AnnouncementEventConflict):
                verify()
            historical = Mock(content=content, published_at=self.ctx.now)
            historical.revisions.filter.return_value.first.return_value = AnnouncementRevision(
                title=title, content=content, created_at=self.ctx.now,
            )
            verify(historical)

    def test_recovery_contract_requires_exact_fields_key_and_real_evidence(self):
        for event in ("BOOKING_REOPENED", "REPAIR_AND_REOPEN"):
            key = f"fault:4:1:{event.lower()}"
            data = {"fault_id": 4, "recovery_id": 8}
            args = dict(lab_id=3, event_type=event, event_key=key, data=data,
                        ctx=replace(self.ctx, event_key=key))
            events._contract(**args)
            for bad in ({"fault_id": 4}, {"recovery_id": 8}, data | {"title": "override"},
                        *(data | {"recovery_id": v} for v in (True, 0, -1, 2**63, "8", None))):
                with self.subTest(event=event, bad=bad), self.assertRaises(events.AnnouncementEventConflict):
                    events._contract(**(args | {"data": bad}))
            for wrong in (key.replace(":4:", ":8:"), key.replace(":1:", ":8:"), "fault:4:1:repair_completed"):
                with self.assertRaises(events.AnnouncementEventConflict):
                    events._contract(**(args | dict(event_key=wrong, ctx=replace(self.ctx, event_key=wrong))))
        for event in ("FAULT_CONFIRMED", "REPAIR_COMPLETED"):
            key = f"fault:4:1:{event.lower()}"
            with self.assertRaises(events.AnnouncementEventConflict):
                events._contract(3, event, key, data, replace(self.ctx, event_key=key))

    def test_recovery_binding_modes_operator_time_and_historical_replay(self):
        closed = self.ctx.now
        fault = FaultReport(pk=4, equipment_id=7, status="RESOLVED", confirmed_by_id=2, confirmed_at=closed,
                            closed_by_id=2, closed_at=closed)
        device = Equipment(pk=7, name="设备原名", status="AVAILABLE", booking_open=True)
        with (
            patch.object(events, "require_lab_leader"),
            patch.object(FaultReport.objects, "filter") as rows,
            patch.object(events, "get_equipment_in_lab", return_value=device),
            patch.object(events, "get_booking_recovery_in_lab") as lookup,
            patch.object(events, "get_open_fault", return_value=None) as marker,
            patch.object(events, "get_active_usage", return_value=None) as usage,
        ):
            rows.return_value.only.return_value.first.return_value = fault
            for combined in (False, True):
                event = "REPAIR_AND_REOPEN" if combined else "BOOKING_REOPENED"
                key = f"fault:4:1:{event.lower()}"
                now = closed if combined else closed + timedelta(minutes=5)
                actor = 2 if combined else 9
                ctx = replace(self.ctx, actor_id=actor, now=now, event_key=key)
                args = dict(lab_id=3, event_type=event, event_key=key, ctx=ctx,
                            data={"fault_id": 4, "recovery_id": 8})
                recovery = events.FaultBookingRecovery(pk=8, fault_id=4, reopened_by_id=actor,
                                                       reopened_at=now, with_repair=combined)
                lookup.return_value = recovery
                title, content, verify = events.fault_message(**args)
                lookup.assert_called_with(lab_id=3, fault_id=4, recovery_id=8)
                verify()
                for check in (usage, marker):
                    check.return_value = object()
                    with self.assertRaises(events.AnnouncementEventConflict):
                        verify()
                    check.return_value = None
                device.booking_open = False
                with self.assertRaises(events.AnnouncementEventConflict):
                    verify()
                existing = Mock(published_at=now, content=content)
                existing.revisions.filter.return_value.first.return_value = AnnouncementRevision(
                    title=title, content=content, created_at=now,
                )
                device.name = "新名称"
                later = replace(ctx, now=now + timedelta(days=1))
                _, _, replay = events.fault_message(**(args | {"ctx": later}))
                replay(existing)
                with self.assertRaises(events.AnnouncementEventConflict):
                    replay()
                device.booking_open = True
                device.name = "设备原名"
                for field, bad in (("with_repair", not combined), ("reopened_by_id", 10),
                                   ("reopened_at", closed - timedelta(seconds=1)),
                                   ("reopened_at", now + timedelta(seconds=1))):
                    original = getattr(recovery, field)
                    setattr(recovery, field, bad)
                    with self.assertRaises(events.AnnouncementEventConflict):
                        events.fault_message(**args)
                    setattr(recovery, field, original)
                lookup.side_effect = ResourceNotFound()
                with self.assertRaises(events.AnnouncementEventConflict):
                    events.fault_message(**args)
                lookup.side_effect = None

    def test_dismissed_reopening_only_and_historical_replay(self):
        now = self.ctx.now
        fault = FaultReport(pk=4, equipment_id=7, status="DISMISSED", reported_at=now - timedelta(hours=1),
                            closed_by_id=9, closed_at=now - timedelta(minutes=5))
        recovery = events.FaultBookingRecovery(pk=8, fault_id=4, reopened_by_id=2,
                                               reopened_at=now, with_repair=False)
        device = Equipment(pk=7, name="原设备", status="AVAILABLE", booking_open=True)
        self.enterContext(patch.object(events, "require_lab_leader"))
        rows = self.enterContext(patch.object(FaultReport.objects, "filter"))
        rows.return_value.only.return_value.first.return_value = fault
        self.enterContext(patch.object(events, "get_equipment_in_lab", return_value=device))
        self.enterContext(patch.object(events, "get_open_fault", return_value=None))
        self.enterContext(patch.object(events, "get_active_usage", return_value=None))
        self.enterContext(patch.object(events, "get_booking_recovery_in_lab", return_value=recovery))

        def message(event="BOOKING_REOPENED", when=now):
            key = f"fault:4:1:{event.lower()}"
            data = {"fault_id": 4}
            if event in ("BOOKING_REOPENED", "REPAIR_AND_REOPEN"):
                data["recovery_id"] = 8
            return events.fault_message(lab_id=3, event_type=event, event_key=key, data=data,
                                        ctx=replace(self.ctx, event_key=key, now=when))

        title, body, verify = message()
        verify()
        self.assertIn("已恢复开放预约", body)
        self.assertNotIn("维修", title + body)
        for event in ("FAULT_CONFIRMED", "REPAIR_COMPLETED", "REPAIR_AND_REOPEN"):
            with self.subTest(event=event), self.assertRaises(events.AnnouncementEventConflict):
                message(event)
        for obj, field, bad in (
            (fault, "closed_by_id", None), (fault, "closed_at", None),
            (fault, "closed_at", now + timedelta(seconds=1)), (recovery, "with_repair", True),
            (recovery, "reopened_by_id", 9), (recovery, "reopened_at", now + timedelta(seconds=1)),
        ):
            with patch.object(obj, field, bad), self.assertRaises(events.AnnouncementEventConflict):
                message()
        device.name, device.booking_open = "新名称", False
        with self.assertRaises(events.AnnouncementEventConflict):
            verify()
        existing = Mock(published_at=now, content=body)
        existing.revisions.filter.return_value.first.return_value = AnnouncementRevision(
            title=title, content=body, created_at=now,
        )
        _, _, replay = message(when=now + timedelta(days=1))
        replay(existing)
        with self.assertRaises(events.AnnouncementEventConflict):
            replay()

    def test_combined_and_separate_recovery_templates_and_exclusions(self):
        for event in ("REPAIR_COMPLETED", "BOOKING_REOPENED", "REPAIR_AND_REOPEN"):
            title, body = events._TEMPLATES[event]
            message = title + body.format(equipment_id=7, name="真实设备")
            self.assertIn("设备 #7（真实设备）", message)
            self.assertEqual("已完成维修" in message, event != "BOOKING_REOPENED")
            self.assertEqual("已恢复开放预约" in message, event != "REPAIR_COMPLETED")
            expected = (("fault:4:1:repair_completed", "fault:4:1:booking_reopened")
                        if event == "REPAIR_AND_REOPEN" else ("fault:4:1:repair_and_reopen",))
            self.assertEqual(events.incompatible_keys(4, event), expected)

    def test_edit_requires_current_integer_version_before_writing(self):
        parent = Mock(title="original", content="body")
        parent.revisions.order_by.return_value.first.return_value = AnnouncementRevision(
            revision_no=2, title="original", content="body",
        )
        with (
            patch.object(announcements, "business_savepoint", side_effect=nullcontext),
            patch.object(announcements, "_manual_target", return_value=(parent, self.ctx.now)),
            patch.object(announcements, "_append") as append,
        ):
            for version, error in ((True, InvalidInput), (0, InvalidInput), (1, StateConflict), (3, StateConflict)):
                with self.subTest(version=version), self.assertRaises(error):
                    announcements.edit_manual_announcement(
                        ctx=self.ctx, lab_id=3, announcement_id=4, title="new", content="new",
                        expected_revision_no=version,
                    )
            parent.save.assert_not_called()
            append.assert_not_called()
            self.assertEqual(parent.title, "original")
