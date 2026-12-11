from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from unittest import TestCase

from common.context import (
    AnonymousAuditContext,
    DeniedAuditContext,
    OperationContext,
    RequestContext,
    system_context,
)
from common.enums import ActorRole, Scope


class NoOffset(tzinfo):
    def utcoffset(self, dt: datetime | None) -> None:
        return None


class ContextTests(TestCase):
    now = datetime(2026, 12, 9, 10, tzinfo=UTC)

    def setUp(self):
        self.operation = OperationContext(
            actor_id=1,
            actor_role=ActorRole.MEMBER,
            scope=Scope.LAB,
            lab_id=2,
            now=self.now,
            request_id="request-1",
            event_key="event-1",
            source_ip="192.0.2.1",
        )
        self.anonymous = AnonymousAuditContext(self.now, "login-1", None)
        self.denial = DeniedAuditContext(
            actor_id=1,
            actor_role=ActorRole.BUSINESS_USER,
            scope=Scope.PLATFORM,
            lab_id=None,
            now=self.now,
            request_id="request-2",
            source_ip="192.0.2.1",
        )

    def test_request_context_hides_session_key_in_repr(self):
        session_key = "example-" + "credential"
        context = RequestContext(1, session_key, "request-1", "192.0.2.1")

        self.assertEqual(context.session_key, session_key)
        self.assertNotIn(session_key, repr(context))
        self.assertNotIn("session_key", repr(context))

    def test_account_operation_contexts(self):
        account_roles = (
            ActorRole.BUSINESS_USER,
            ActorRole.MEMBER,
            ActorRole.LEADER,
            ActorRole.PLATFORM_ADMIN,
        )
        for role in account_roles:
            with self.subTest(role=role):
                context = replace(self.operation, actor_role=role)
                self.assertEqual(context.actor_id, 1)
                self.assertIs(context.actor_role, role)

    def test_account_id_must_be_a_positive_integer(self):
        for actor_id in (None, 0, -1, True, "1"):
            with self.subTest(actor_id=actor_id):
                with self.assertRaises(ValueError):
                    RequestContext(actor_id, "key", "request-1", None)
                with self.assertRaises(ValueError):
                    replace(self.operation, actor_id=actor_id)
                with self.assertRaises(ValueError):
                    replace(self.denial, actor_id=actor_id)

    def test_rejects_invalid_operation_roles_and_subjects(self):
        for actor_id, actor_role in (
            (None, ActorRole.ANONYMOUS),
            (1, ActorRole.ANONYMOUS),
            (1, ActorRole.SYSTEM),
            (1, "MEMBER"),
        ):
            with self.subTest(actor_id=actor_id, actor_role=actor_role):
                with self.assertRaises(ValueError):
                    replace(self.operation, actor_id=actor_id, actor_role=actor_role)

    def test_rejects_invalid_denial_roles_and_subjects(self):
        for actor_id, actor_role in (
            (1, ActorRole.ANONYMOUS),
            (None, ActorRole.SYSTEM),
            (1, ActorRole.SYSTEM),
            (1, "BUSINESS_USER"),
        ):
            with self.subTest(actor_id=actor_id, actor_role=actor_role):
                with self.assertRaises(ValueError):
                    replace(self.denial, actor_id=actor_id, actor_role=actor_role)

    def test_scope_requires_the_matching_lab_id(self):
        for scope, lab_id in (
            (Scope.LAB, None),
            (Scope.LAB, 0),
            (Scope.LAB, -1),
            (Scope.LAB, True),
            (Scope.LAB, "2"),
            (Scope.PLATFORM, 2),
            ("PLATFORM", None),
        ):
            with self.subTest(scope=scope, lab_id=lab_id):
                with self.assertRaises(ValueError):
                    replace(self.operation, scope=scope, lab_id=lab_id)
                with self.assertRaises(ValueError):
                    replace(self.denial, scope=scope, lab_id=lab_id)
                with self.assertRaises(ValueError):
                    system_context(now=self.now, scope=scope, lab_id=lab_id, event_key="event-1")

    def test_all_event_contexts_require_an_aware_datetime(self):
        for now in (self.now.replace(tzinfo=None), self.now.replace(tzinfo=NoOffset())):
            with self.subTest(now=now):
                for context in (self.operation, self.anonymous, self.denial):
                    with self.assertRaises(ValueError):
                        replace(context, now=now)
                with self.assertRaises(ValueError):
                    system_context(now=now, scope=Scope.PLATFORM, event_key="event-1")

    def test_aware_non_utc_time_is_preserved(self):
        now = self.now.astimezone(timezone(timedelta(hours=8)))

        self.assertIs(replace(self.operation, now=now).now, now)

    def test_request_id_fits_the_audit_field(self):
        for request_id in ("", "r" * 65):
            for context in (self.operation, self.anonymous, self.denial):
                with self.subTest(request_id=request_id, context=type(context)):
                    with self.assertRaises(ValueError):
                        replace(context, request_id=request_id)

    def test_system_context_only_constructs_system_in_either_scope(self):
        for scope, lab_id in ((Scope.PLATFORM, None), (Scope.LAB, 2)):
            with self.subTest(scope=scope):
                context = system_context(
                    now=self.now, scope=scope, lab_id=lab_id, event_key="expiry-1"
                )

                self.assertIsInstance(context, OperationContext)
                self.assertIs(context.actor_role, ActorRole.SYSTEM)
                self.assertIsNone(context.actor_id)
                self.assertIsNone(context.source_ip)
                self.assertIs(context.scope, scope)
                self.assertEqual(context.lab_id, lab_id)
                self.assertIs(context.now, self.now)
                self.assertEqual(context.event_key, "expiry-1")
                self.assertTrue(1 <= len(context.request_id) <= 64)

    def test_system_context_rejects_caller_supplied_role(self):
        with self.assertRaises(TypeError):
            system_context(
                now=self.now,
                scope=Scope.PLATFORM,
                event_key="expiry-1",
                actor_role=ActorRole.PLATFORM_ADMIN,
            )

    def test_system_identity_cannot_carry_a_source_ip(self):
        context = system_context(now=self.now, scope=Scope.PLATFORM, event_key="expiry-1")

        with self.assertRaises(ValueError):
            replace(context, source_ip="192.0.2.1")

    def test_operation_context_requires_an_event_key(self):
        for event_key in (None, "", " "):
            with self.subTest(event_key=event_key):
                with self.assertRaises(ValueError):
                    replace(self.operation, event_key=event_key)
                with self.assertRaises(ValueError):
                    system_context(now=self.now, scope=Scope.PLATFORM, event_key=event_key)

    def test_anonymous_audit_context_has_fixed_actor_and_scope(self):
        self.assertIsNone(self.anonymous.actor_id)
        self.assertIs(self.anonymous.actor_role, ActorRole.ANONYMOUS)
        self.assertIs(self.anonymous.scope, Scope.PLATFORM)
        self.assertIsNone(self.anonymous.lab_id)
        with self.assertRaises(TypeError):
            AnonymousAuditContext(self.now, "login-1", None, actor_id=1)

    def test_denial_scope_can_use_independently_verified_lab_for_an_account(self):
        context = replace(self.denial, scope=Scope.LAB, lab_id=2)

        self.assertIs(context.scope, Scope.LAB)
        self.assertEqual(context.lab_id, 2)

    def test_anonymous_denial_is_platform_scoped(self):
        context = replace(self.denial, actor_id=None, actor_role=ActorRole.ANONYMOUS)

        self.assertIsNone(context.actor_id)
        self.assertIs(context.scope, Scope.PLATFORM)
        with self.assertRaises(ValueError):
            replace(context, scope=Scope.LAB, lab_id=2)

    def test_audit_contexts_are_distinct_from_operation_context(self):
        self.assertNotIsInstance(self.anonymous, DeniedAuditContext)
        for context in (self.anonymous, self.denial):
            with self.subTest(context=type(context)):
                self.assertNotIsInstance(context, OperationContext)
                self.assertFalse(hasattr(context, "event_key"))
                self.assertFalse(hasattr(context, "session_key"))

    def test_contexts_are_immutable(self):
        request = RequestContext(1, "key", "request-1", None)
        for context in (request, self.operation, self.anonymous, self.denial):
            with self.subTest(context=type(context)):
                with self.assertRaises(FrozenInstanceError):
                    context.request_id = "another-request"
