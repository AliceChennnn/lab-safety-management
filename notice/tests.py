from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

from django.conf import settings
from django.db import OperationalError, models
from django.db.migrations.loader import MigrationLoader
from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import RequestContext, system_context
from common.enums import ActorRole, Scope
from common.exceptions import ExpectedBusinessError

from .events import EVENTS, RecipientKind
from .models import Notification
from .services import (
    NotificationContractError,
    create_notifications,
)


EXPECTED_EVENT_CONTRACTS = {
    "ACCOUNT_DISABLED": (RecipientKind.SUBJECT, Scope.PLATFORM, "USER"),
    "ACCOUNT_RESTORED": (RecipientKind.SUBJECT, Scope.PLATFORM, "USER"),
    "LAB_CREATION_SUBMITTED": (RecipientKind.PLATFORM_ADMIN, Scope.PLATFORM, "LAB_CREATION_REQUEST"),
    "LAB_CREATION_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_CREATION_REQUEST"),
    "LAB_CREATION_REJECTED": (RecipientKind.SUBJECT, Scope.PLATFORM, "LAB_CREATION_REQUEST"),
    "LAB_JOIN_SUBMITTED": (RecipientKind.LAB_LEADER, Scope.LAB, "LAB_JOIN_REQUEST"),
    "LAB_JOIN_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_JOIN_REQUEST"),
    "LAB_JOIN_INVALIDATED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_JOIN_REQUEST"),
    "LAB_JOIN_REJECTED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_JOIN_REQUEST"),
    "EQUIPMENT_POLICY_SUBMITTED": (RecipientKind.LAB_LEADER, Scope.LAB, "EQUIPMENT_POLICY_REQUEST"),
    "EQUIPMENT_POLICY_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "EQUIPMENT_POLICY_REQUEST"),
    "EQUIPMENT_POLICY_REJECTED": (RecipientKind.SUBJECT, Scope.LAB, "EQUIPMENT_POLICY_REQUEST"),
    "EQUIPMENT_POLICY_INVALIDATED": (RecipientKind.SUBJECT, Scope.LAB, "EQUIPMENT_POLICY_REQUEST"),
    "QUALIFICATION_SUBMITTED": (RecipientKind.LAB_LEADER, Scope.LAB, "QUALIFICATION_REQUEST"),
    "QUALIFICATION_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION_REQUEST"),
    "QUALIFICATION_REJECTED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION_REQUEST"),
    "QUALIFICATION_REQUEST_INVALIDATED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION_REQUEST"),
    "QUALIFICATION_GRANTED": (RecipientKind.LAB_MEMBER, Scope.LAB, "QUALIFICATION"),
    "QUALIFICATION_REVOKED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION"),
    "QUALIFICATION_EXPIRED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION"),
    "QUALIFICATION_EXPIRING_WEEK": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION"),
    "QUALIFICATION_EXPIRING_DAY": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION"),
    "QUALIFICATION_INVALIDATED": (RecipientKind.SUBJECT, Scope.LAB, "QUALIFICATION"),
    "MANUAL_RESERVATION_SUBMITTED": (RecipientKind.LAB_LEADER, Scope.LAB, "RESERVATION"),
    "MANUAL_RESERVATION_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "MANUAL_RESERVATION_REJECTED": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "RESERVATION_CANCELLED": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "RESERVATION_CANCELLED_BY_FAULT": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "RESERVATION_EXPIRED": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "RESERVATION_STARTING_SOON": (RecipientKind.SUBJECT, Scope.LAB, "RESERVATION"),
    "LAB_LEADER_APPOINTED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_MEMBERSHIP"),
    "LAB_LEADER_REMOVED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_MEMBERSHIP"),
    "LAB_DISSOLVED": (RecipientKind.SUBJECT, Scope.LAB, "LAB"),
    "MEMBER_REMOVED": (RecipientKind.SUBJECT, Scope.LAB, "LAB_MEMBERSHIP"),
    "LEAVE_ENDED_EARLY": (RecipientKind.LAB_LEADER, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_TERMINATED": (RecipientKind.SUBJECT, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_CANCELLED_BY_DISABLE": (RecipientKind.SUBJECT, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_SUBMITTED": (RecipientKind.LAB_LEADER, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_APPROVED": (RecipientKind.SUBJECT, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_REJECTED": (RecipientKind.SUBJECT, Scope.LAB, "LEAVE_REQUEST"),
    "LEAVE_EXPIRED": (RecipientKind.SUBJECT, Scope.LAB, "LEAVE_REQUEST"),
    "FAULT_SUSPECTED": (RecipientKind.LAB_LEADER, Scope.LAB, "FAULT_REPORT"),
    "FAULT_DISMISSED": (RecipientKind.SUBJECT, Scope.LAB, "FAULT_REPORT"),
    "USAGE_ANOMALY_USER": (RecipientKind.SUBJECT, Scope.LAB, "USAGE_RECORD"),
    "USAGE_ENDING_SOON": (RecipientKind.SUBJECT, Scope.LAB, "USAGE_RECORD"),
    "USAGE_ANOMALY_LEADER": (RecipientKind.LAB_LEADER, Scope.LAB, "USAGE_RECORD"),
}


class NotificationModelTests(SimpleTestCase):
    def test_field_types_and_lengths(self):
        fields = Notification._meta
        self.assertIsInstance(fields.pk, models.BigAutoField)
        for name, field_type, max_length in (
            ("event_type", models.CharField, 64),
            ("event_key", models.CharField, 191),
            ("title", models.CharField, 100),
            ("content", models.TextField, 2000),
            ("target_type", models.CharField, 32),
        ):
            with self.subTest(field=name):
                field = fields.get_field(name)
                self.assertIsInstance(field, field_type)
                self.assertEqual(field.max_length, max_length)
                self.assertFalse(field.null)
        self.assertEqual(fields.get_field("target_type").get_default(), "")
        self.assertIsInstance(fields.get_field("target_id"), models.PositiveBigIntegerField)
        self.assertTrue(fields.get_field("target_id").null)
        self.assertIs(fields.get_field("created_at").default, timezone.now)
        self.assertTrue(fields.get_field("read_at").null)

    def test_protected_foreign_keys_and_unique_constraint(self):
        for field_name, model, nullable in (
            ("recipient", settings.AUTH_USER_MODEL, False), ("lab", "org.Lab", True)
        ):
            field = Notification._meta.get_field(field_name)
            self.assertEqual(field.related_model._meta.label, model)
            self.assertEqual(field.null, nullable)
            self.assertIs(field.remote_field.on_delete, models.PROTECT)
        unique, target_check = Notification._meta.constraints
        self.assertIsInstance(unique, models.UniqueConstraint)
        self.assertEqual(unique.fields, ("recipient", "event_key"))
        self.assertIsInstance(target_check, models.CheckConstraint)

    def test_initial_migration_dependencies(self):
        loader = MigrationLoader(None)
        migration = loader.get_migration("notice", "0001_initial")
        self.assertTrue(migration.initial)
        self.assertEqual(
            set(migration.dependencies),
            {(settings.AUTH_USER_MODEL.split(".")[0], "__first__"), ("org", "0001_initial")},
        )


class NotificationContractTests(SimpleTestCase):
    def setUp(self):
        self.ctx = system_context(
            now=timezone.now(), scope=Scope.LAB, lab_id=1, event_key="maintenance"
        )
        # A valid empty batch exercises input checks without a database or a lock simulation.
        self.params = {
            "recipient_ids": [],
            "event_type": "RESERVATION_EXPIRED",
            "event_key": "reservation:3:1:expired",
            "data": {},
            "ctx": self.ctx,
            "target_type": "RESERVATION",
            "target_id": 3,
        }

    def call_without_database(self, **overrides):
        with patch("notice.services.business_savepoint", nullcontext):
            return create_notifications(**(self.params | overrides))

    def test_all_templates_use_bounded_fixed_plain_text_and_no_data(self):
        self.assertEqual(len(EXPECTED_EVENT_CONTRACTS), 46)
        self.assertEqual(EVENTS.keys(), EXPECTED_EVENT_CONTRACTS.keys())
        for event_type, (recipient_kind, scope, target_type) in EXPECTED_EVENT_CONTRACTS.items():
            with self.subTest(event_type=event_type):
                event = EVENTS[event_type]
                self.assertEqual(
                    (event.recipient_kind, event.scope, event.target_type),
                    (recipient_kind, scope, target_type),
                )
                self.assertLessEqual(len(event_type), 64)
                self.assertLessEqual(len(event.target_type), 32)
                self.assertTrue(0 < len(event.title) <= 100)
                self.assertTrue(0 < len(event.content) <= 2000)
                for content in (event.title, event.content):
                    self.assertNotRegex(content, r"[<>{}]|https?://")

    def test_account_events_reject_empty_batches(self):
        for event_type, key in (
            ("ACCOUNT_DISABLED", "user:3:1:disabled"),
            ("ACCOUNT_RESTORED", "user:3:2:restored"),
        ):
            ctx = replace(self.ctx, scope=Scope.PLATFORM, lab_id=None, actor_id=2,
                          actor_role=ActorRole.PLATFORM_ADMIN, event_key=key)
            for ids, context_key in (([], key), (iter(()), "other")):
                with self.subTest(event=event_type, context_key=context_key), self.assertRaises(
                    NotificationContractError
                ):
                    self.call_without_database(
                        recipient_ids=ids, event_type=event_type, target_type="USER",
                        event_key=key, ctx=replace(ctx, event_key=context_key),
                    )

    def test_governance_events_require_canonical_target_and_recipients(self):
        for kind, target, key in (
            ("LAB_LEADER_APPOINTED", "LAB_MEMBERSHIP", "lab_membership:3:7:appointed"),
            ("LAB_LEADER_REMOVED", "LAB_MEMBERSHIP", "lab_membership:3:8:removed"),
            ("LAB_DISSOLVED", "LAB", "lab:3:1:dissolved"),
            ("LAB_JOIN_INVALIDATED", "LAB_JOIN_REQUEST", "lab_join_request:3:2:invalidated"),
        ):
            ctx = replace(self.ctx, lab_id=3, actor_id=1, actor_role=ActorRole.PLATFORM_ADMIN, event_key=key)
            params = dict(ctx=ctx, event_type=kind, target_type=target, event_key=key, recipient_ids=[5])
            bad = [{"recipient_ids": []}, {"event_key": key.upper()}, {"target_id": 6},
                   {"ctx": replace(ctx, event_key="other")}, {"data": {"title": "untrusted"}}]
            if target == "LAB_MEMBERSHIP":
                bad.append({"recipient_ids": [5, 6]})
            for change in bad:
                with self.subTest(kind=kind, change=change), self.assertRaises(NotificationContractError):
                    self.call_without_database(**(params | change))

    def test_non_account_event_empty_batch_contracts(self):
        for event_type, (_, scope, target_type) in EXPECTED_EVENT_CONTRACTS.items():
            if event_type in {"ACCOUNT_DISABLED", "ACCOUNT_RESTORED", "LAB_LEADER_APPOINTED",
                              "LAB_LEADER_REMOVED", "LAB_DISSOLVED", "LAB_JOIN_INVALIDATED"}:
                continue
            with self.subTest(event=event_type):
                ctx = self.ctx if scope is Scope.LAB else system_context(
                    now=self.ctx.now, scope=Scope.PLATFORM, event_key="platform_event"
                )
                terminal_keys = {
                    "QUALIFICATION_GRANTED": "qualification:3:1:granted",
                    "QUALIFICATION_REQUEST_INVALIDATED": "qualification_request:3:2:invalidated",
                    "QUALIFICATION_INVALIDATED": "qualification:3:2:invalidated",
                    "QUALIFICATION_EXPIRED": "qualification:3:2:expired",
                    "QUALIFICATION_REVOKED": "qualification:3:2:revoked",
                }
                reminder_keys = {
                    "QUALIFICATION_EXPIRING_WEEK": "qualification:3:1:expires_week",
                    "QUALIFICATION_EXPIRING_DAY": "qualification:3:1:expires_day",
                    "RESERVATION_STARTING_SOON": "reservation:3:1:starting_soon",
                    "USAGE_ENDING_SOON": "usage_record:3:1:ending_soon",
                }
                if event_type in reminder_keys:
                    key = reminder_keys[event_type]
                    with self.assertRaisesRegex(NotificationContractError, "exactly one subject"):
                        self.call_without_database(event_type=event_type, ctx=replace(ctx, event_key=key),
                                                   target_type=target_type, event_key=key)
                    continue
                if event_type in {"FAULT_DISMISSED", "RESERVATION_CANCELLED_BY_FAULT", "RESERVATION_CANCELLED"}:
                    continue  # Cancellation uses the persisted reason. See test_m3_effects_mysql.
                if event_type in terminal_keys:
                    if event_type.endswith("INVALIDATED"):
                        ctx = replace(ctx, actor_role=ActorRole.MEMBER, actor_id=1)
                    with self.assertRaisesRegex(NotificationContractError, "exactly one subject"):
                        self.call_without_database(event_type=event_type, ctx=ctx, target_type=target_type,
                                                   event_key=terminal_keys[event_type])
                    continue
                self.assertEqual(self.call_without_database(
                    event_type=event_type, ctx=ctx, target_type=target_type,
                    event_key={
                        "MANUAL_RESERVATION_SUBMITTED": "reservation:3:1:submitted",
                        "MANUAL_RESERVATION_APPROVED": "reservation:3:1:approved",
                        "MANUAL_RESERVATION_REJECTED": "reservation:3:1:rejected",
                        "FAULT_SUSPECTED": "fault_report:3:1:reported",
                        "USAGE_ANOMALY_USER": "usage_anomaly:7:1:overdue",
                        "USAGE_ANOMALY_LEADER": "usage_anomaly:7:1:overdue",
                        "EQUIPMENT_POLICY_SUBMITTED": "equipment_policy_request:3:1:submitted",
                        "EQUIPMENT_POLICY_APPROVED": "equipment_policy_request:3:2:approved",
                        "EQUIPMENT_POLICY_REJECTED": "equipment_policy_request:3:2:rejected",
                        "EQUIPMENT_POLICY_INVALIDATED": "equipment_policy_request:3:2:invalidated",
                        "QUALIFICATION_SUBMITTED": "qualification_request:3:1:submitted",
                        "QUALIFICATION_APPROVED": "qualification_request:3:2:approved",
                        "QUALIFICATION_REJECTED": "qualification_request:3:2:rejected",
                    }.get(event_type, self.params["event_key"]),
                ), [])

    def test_m3_effects_require_recipients_and_matching_keys(self):
        cases = [
            ("FAULT_DISMISSED", "FAULT_REPORT", "fault_report:3:1:dismissed"),
            ("RESERVATION_CANCELLED_BY_FAULT", "RESERVATION", "reservation:3:1:cancelled_by_fault"),
        ]
        for purpose in ("account_disabled", "qualification_lost", "policy_changed"):
            for audience in ("USER", "LEADER"):
                cases.append((f"USAGE_ANOMALY_{audience}", "USAGE_RECORD", f"usage_anomaly:7:1:{purpose}"))
        for event, target, key in cases:
            for ids, actual, context_key in (
                ([], key, key), ([5], key, "other"), ([5], key.replace(":1:", ":2:"), key),
            ):
                with self.subTest(event=event, key=actual, ids=ids), self.assertRaises(NotificationContractError):
                    self.call_without_database(
                        event_type=event, target_type=target, event_key=actual, recipient_ids=ids,
                        ctx=replace(self.ctx, event_key=context_key),
                    )

    def test_account_binding_rejected_before_lookup(self):
        key = "user:3:7:disabled"
        params = dict(recipient_ids=[3], event_type="ACCOUNT_DISABLED", target_type="USER",
                      ctx=system_context(now=self.ctx.now, scope=Scope.PLATFORM, event_key=key),
                      event_key=key)
        for change in (
            {"recipient_ids": [4]}, {"recipient_ids": [3, 4]}, {"ctx": self.ctx},
            {"target_id": 4}, {"target_type": "LAB"}, {"data": {"reason": "private"}},
            {"event_key": "user:3:8:disabled"},
        ):
            with self.subTest(change=change), self.assertRaises(NotificationContractError):
                self.call_without_database(**(params | change))
        for bad in ("user:3:7:restored", "user:3:0:disabled", "user:3:9223372036854775808:disabled",
                    "account:3:7:disabled", "user:4:7:disabled"):
            with self.subTest(key=bad), self.assertRaises(NotificationContractError):
                self.call_without_database(**(params | dict(event_key=bad, ctx=replace(params["ctx"], event_key=bad))))

    def test_fault_cancellation_names_confirmed_fault_as_the_reason(self):
        self.assertEqual(
            EVENTS["RESERVATION_CANCELLED_BY_FAULT"].content,
            "设备已确认故障，你的相关预约已取消。",
        )
        self.assertEqual(
            EVENTS["RESERVATION_CANCELLED"].content,
            "你的一项预约因业务条件变化已取消。",
        )
        self.assertEqual(EVENTS["FAULT_SUSPECTED"].content, "有一项设备疑似故障报告待处理。")

    def test_usage_anomaly_requires_actual_safe_stop_before_authorized_registration(self):
        self.assertEqual(
            EVENTS["USAGE_ANOMALY_USER"].content,
            "你的继续使用授权已终止。请按安全流程停止使用，确认实际安全停止后，由有权人员完成结束登记。",
        )
        self.assertEqual(
            EVENTS["USAGE_ANOMALY_LEADER"].content,
            "有一项设备使用异常，请协调安全停止。确认实际安全停止后，由有权人员完成结束登记。",
        )

    def test_unknown_event_or_wrong_type_is_rejected(self):
        for value in ("CUSTOM", "", [], None):
            with self.subTest(value=value), self.assertRaises(NotificationContractError):
                self.call_without_database(event_type=value)

    def test_extra_fields_sensitive_fields_and_wrong_data_type_are_rejected(self):
        for value in (None, [], (), "", {"unexpected": "x" * 2001}):
            with self.subTest(data_type=type(value)), self.assertRaises(NotificationContractError):
                self.call_without_database(data=value)
        for field in (
            "title", "content", "html", "url", "leave_reason", "reservation_details",
            "password", "password_hash", "session_key", "csrf_token", "credential", "lab_id",
        ):
            with self.subTest(field=field), self.assertRaises(NotificationContractError):
                self.call_without_database(data={field: "synthetic"})

    def test_oversized_internal_template_is_rejected(self):
        event = EVENTS["RESERVATION_EXPIRED"]
        for field, length in (("title", 101), ("content", 2001)):
            with self.subTest(field=field), patch(
                "notice.services.EVENTS",
                {"RESERVATION_EXPIRED": replace(event, **{field: "x" * length})},
            ), self.assertRaises(NotificationContractError):
                self.call_without_database()

    def test_target_type_and_id_are_required_and_restricted(self):
        for target_type, target_id in (
            (None, None), ("", None), (None, 3), ("RESERVATION", None),
            ("RESERVATION", 0), ("RESERVATION", True), ("RESERVATION", 2**63),
            ("RESERVATION", "3"), ("LEAVE_REQUEST", 3), ("https://example.invalid", 3),
        ):
            with self.subTest(target_type=target_type, target_id=target_id):
                with self.assertRaises(NotificationContractError):
                    self.call_without_database(target_type=target_type, target_id=target_id)

    def test_event_context_must_have_the_declared_scope(self):
        platform = system_context(now=self.ctx.now, scope=Scope.PLATFORM, event_key="platform")
        for bad_ctx in (platform, RequestContext(1, "synthetic", "request", None),
                        replace(self.ctx, lab_id=2**63)):
            with self.subTest(context_type=type(bad_ctx)):
                with self.assertRaises(NotificationContractError):
                    self.call_without_database(ctx=bad_ctx)
        with self.assertRaises(NotificationContractError):
            self.call_without_database(event_type="LAB_CREATION_SUBMITTED")

    def test_event_key_has_canonical_components_and_length(self):
        self.params.update(event_type="LEAVE_EXPIRED", target_type="LEAVE_REQUEST")
        for value in (
            None, "", "reservation:1:expired", "Reservation:1:1:expired",
            "reservation:01:1:expired", "reservation:1:0:expired", "reservation:1:1:expired ",
            "reservation:1:1:expired\n", "résérvation:1:1:expired", "foo:1:1:" + "x" * 184,
        ):
            with self.subTest(value=value), self.assertRaises(NotificationContractError):
                self.call_without_database(event_key=value)
        self.assertEqual(self.call_without_database(event_key="foo:1:1:" + "x" * 183), [])

    def test_c_event_keys_are_checked_even_for_empty_batches(self):
        for event, target, key in (
            ("MANUAL_RESERVATION_SUBMITTED", "RESERVATION", "reservation:3:1:approved"),
            ("MANUAL_RESERVATION_APPROVED", "RESERVATION", "reservation:3:2:approved"),
            ("MANUAL_RESERVATION_REJECTED", "RESERVATION", "reservation:4:1:rejected"),
            ("RESERVATION_CANCELLED", "RESERVATION", "reservation:3:1:expired"),
            ("RESERVATION_EXPIRED", "RESERVATION", "reservation:3:2:expired"),
            ("FAULT_SUSPECTED", "FAULT_REPORT", "fault_report:3:1:review"),
            ("USAGE_ANOMALY_LEADER", "USAGE_RECORD", "usage_record:3:1:overdue"),
            ("USAGE_ANOMALY_USER", "USAGE_RECORD", "usage_anomaly:3:1:unknown"),
            ("USAGE_ANOMALY_USER", "USAGE_RECORD", f"usage_anomaly:{2**63}:1:overdue"),
        ):
            with self.subTest(key=key), self.assertRaises(NotificationContractError):
                self.call_without_database(event_type=event, target_type=target, event_key=key)

    def test_invalid_recipient_inputs_raise_internal_errors(self):
        for recipients in (None, 3, "", b"abc", [1, 0], [False], [2**63], ["3"]):
            with self.subTest(recipients=recipients):
                with self.assertRaises(NotificationContractError) as caught:
                    self.call_without_database(recipient_ids=recipients)
                self.assertNotIsInstance(caught.exception, ExpectedBusinessError)

    def test_real_entry_point_requires_the_public_business_transaction(self):
        with self.assertRaises(TransactionManagementError):
            create_notifications(**self.params)

    def test_database_errors_propagate_unchanged(self):
        error = OperationalError("synthetic database failure")
        with patch("notice.services.Notification.objects.filter", side_effect=error):
            with self.assertRaises(OperationalError) as caught:
                self.call_without_database(recipient_ids=[1])
        self.assertIs(caught.exception, error)
