"""Frozen announcement audit contract checks without a database."""
from datetime import UTC, datetime

from django.test import SimpleTestCase

from audit.announcement_contract import ANNOUNCEMENT_ACTIONS, TARGET_TYPE, target_for, validate_fields, validate_payload
from audit.models import Result
from common.context import OperationContext
from common.enums import ActorRole, Scope

_NOW = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


def _ctx(role=ActorRole.LEADER, scope=Scope.LAB, lab_id=7, actor_id=11):
    if role is ActorRole.SYSTEM:
        actor_id = None
    return OperationContext(actor_id, role, scope, lab_id, _NOW, "request-id", "event-key", None)


class AnnouncementAuditContractTests(SimpleTestCase):
    def test_registers_exactly_the_four_frozen_actions(self):
        self.assertEqual(ANNOUNCEMENT_ACTIONS, {
            "ANNOUNCEMENT_PUBLISHED",
            "ANNOUNCEMENT_EDITED",
            "ANNOUNCEMENT_WITHDRAWN",
            "SYSTEM_ANNOUNCEMENT_CREATED",
        })
        for action in ANNOUNCEMENT_ACTIONS:
            self.assertEqual(target_for(action), TARGET_TYPE)
        with self.assertRaises(ValueError):
            target_for("ANNOUNCEMENT_DELETED")

    def test_roles_and_scopes_are_frozen(self):
        manual_contexts = (
            _ctx(ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None),
            _ctx(ActorRole.LEADER, Scope.LAB, 7),
        )
        for action in ("ANNOUNCEMENT_PUBLISHED", "ANNOUNCEMENT_EDITED", "ANNOUNCEMENT_WITHDRAWN"):
            for ctx in manual_contexts:
                with self.subTest(action=action, ctx=ctx):
                    self.assertIsNone(validate_fields(ctx, action, Result.SUCCESS, None, 31))

        self.assertIsNone(
            validate_fields(
                _ctx(ActorRole.SYSTEM, Scope.LAB, 7), "SYSTEM_ANNOUNCEMENT_CREATED", Result.SUCCESS, None, 31,
            )
        )

        invalid = (
            ("ANNOUNCEMENT_PUBLISHED", _ctx(ActorRole.PLATFORM_ADMIN, Scope.LAB, 7)),
            ("ANNOUNCEMENT_PUBLISHED", _ctx(ActorRole.LEADER, Scope.PLATFORM, None)),
            ("ANNOUNCEMENT_PUBLISHED", _ctx(ActorRole.MEMBER, Scope.LAB, 7)),
            ("ANNOUNCEMENT_PUBLISHED", _ctx(ActorRole.BUSINESS_USER, Scope.PLATFORM, None)),
            ("ANNOUNCEMENT_PUBLISHED", _ctx(ActorRole.SYSTEM, Scope.LAB, 7)),
            ("ANNOUNCEMENT_EDITED", _ctx(ActorRole.PLATFORM_ADMIN, Scope.LAB, 7)),
            ("ANNOUNCEMENT_EDITED", _ctx(ActorRole.LEADER, Scope.PLATFORM, None)),
            ("ANNOUNCEMENT_EDITED", _ctx(ActorRole.MEMBER, Scope.LAB, 7)),
            ("ANNOUNCEMENT_EDITED", _ctx(ActorRole.BUSINESS_USER, Scope.LAB, 7)),
            ("ANNOUNCEMENT_EDITED", _ctx(ActorRole.SYSTEM, Scope.LAB, 7)),
            ("ANNOUNCEMENT_WITHDRAWN", _ctx(ActorRole.PLATFORM_ADMIN, Scope.LAB, 7)),
            ("ANNOUNCEMENT_WITHDRAWN", _ctx(ActorRole.LEADER, Scope.PLATFORM, None)),
            ("ANNOUNCEMENT_WITHDRAWN", _ctx(ActorRole.MEMBER, Scope.LAB, 7)),
            ("ANNOUNCEMENT_WITHDRAWN", _ctx(ActorRole.BUSINESS_USER, Scope.PLATFORM, None)),
            ("ANNOUNCEMENT_WITHDRAWN", _ctx(ActorRole.SYSTEM, Scope.LAB, 7)),
            ("SYSTEM_ANNOUNCEMENT_CREATED", _ctx(ActorRole.SYSTEM, Scope.PLATFORM, None)),
            ("SYSTEM_ANNOUNCEMENT_CREATED", _ctx(ActorRole.LEADER, Scope.LAB, 7)),
            ("SYSTEM_ANNOUNCEMENT_CREATED", _ctx(ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None)),
        )
        for action, ctx in invalid:
            with self.subTest(action=action, ctx=ctx), self.assertRaises(ValueError):
                validate_fields(ctx, action, Result.SUCCESS, None, 31)

        with self.assertRaises(ValueError):
            validate_fields(_ctx(), "ANNOUNCEMENT_EDITED", Result.DENIED, "PERMISSION_DENIED", 31)
        with self.assertRaises(ValueError):
            validate_fields(_ctx(), "ANNOUNCEMENT_EDITED", Result.SUCCESS, "STATE_CONFLICT", 31)
        with self.assertRaises(ValueError):
            validate_fields(_ctx(), "ANNOUNCEMENT_EDITED", Result.SUCCESS, None, 0)

    def test_system_announcement_cannot_be_manually_edited_or_withdrawn(self):
        system_published = {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}
        manual_published = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        with self.assertRaises(ValueError):
            validate_payload(
                "ANNOUNCEMENT_EDITED",
                system_published,
                {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 2},
            )
        with self.assertRaises(ValueError):
            validate_payload(
                "ANNOUNCEMENT_WITHDRAWN",
                system_published,
                {"source": "SYSTEM", "status": "WITHDRAWN", "revision_no": 1},
            )
        with self.assertRaises(ValueError):
            validate_payload(
                "ANNOUNCEMENT_EDITED",
                system_published,
                {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 2},
            )
        with self.assertRaises(ValueError):
            validate_payload(
                "ANNOUNCEMENT_WITHDRAWN",
                manual_published,
                {"source": "SYSTEM", "status": "WITHDRAWN", "revision_no": 1},
            )

    def test_payloads_accept_only_frozen_status_source_and_revision(self):
        published = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        edited_before = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        edited_after = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 2}
        withdrawn_after = {"source": "MANUAL", "status": "WITHDRAWN", "revision_no": 2}
        system_created = {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1}

        validate_payload("ANNOUNCEMENT_PUBLISHED", None, published)
        validate_payload("ANNOUNCEMENT_EDITED", edited_before, edited_after)
        validate_payload("ANNOUNCEMENT_WITHDRAWN", edited_after, withdrawn_after)
        validate_payload("SYSTEM_ANNOUNCEMENT_CREATED", None, system_created)

    def test_rejects_private_text_and_unexpected_fields(self):
        valid = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        private_cases = (
            ("ANNOUNCEMENT_PUBLISHED", None, {**valid, "title": "标题"}),
            ("ANNOUNCEMENT_PUBLISHED", None, {**valid, "content": "正文"}),
            ("ANNOUNCEMENT_PUBLISHED", None, {**valid, "body": "正文"}),
            ("ANNOUNCEMENT_EDITED", valid, {**valid, "revision_no": 2, "change_reason": "修改原因"}),
            ("ANNOUNCEMENT_WITHDRAWN", valid, {**valid, "revision_no": 1, "withdraw_reason": "原因"}),
            ("SYSTEM_ANNOUNCEMENT_CREATED", None,
             {"source": "SYSTEM", "status": "PUBLISHED", "revision_no": 1, "event_key": "fault:1"}),
        )
        for action, before, after in private_cases:
            with self.subTest(action=action, after=after), self.assertRaises(ValueError):
                validate_payload(action, before, after)

    def test_rejects_invalid_revision_transitions(self):
        manual = lambda revision, status="PUBLISHED": {  # noqa: E731
            "source": "MANUAL", "status": status, "revision_no": revision,
        }
        cases = (
            ("ANNOUNCEMENT_PUBLISHED", None, manual(2)),
            ("ANNOUNCEMENT_PUBLISHED", manual(1), manual(1)),
            ("ANNOUNCEMENT_EDITED", None, manual(1)),
            ("ANNOUNCEMENT_EDITED", manual(1), manual(1)),
            ("ANNOUNCEMENT_EDITED", manual(2), manual(4)),
            ("ANNOUNCEMENT_EDITED", manual(1), manual(2, "WITHDRAWN")),
            ("ANNOUNCEMENT_WITHDRAWN", manual(1), manual(2, "WITHDRAWN")),
            ("ANNOUNCEMENT_WITHDRAWN", manual(1, "WITHDRAWN"), manual(1, "WITHDRAWN")),
            ("SYSTEM_ANNOUNCEMENT_CREATED", None, manual(1)),
        )
        for action, before, after in cases:
            with self.subTest(action=action, before=before, after=after), self.assertRaises(ValueError):
                validate_payload(action, before, after)

    def test_rejects_non_integer_and_noncanonical_enum_values(self):
        base = {"source": "MANUAL", "status": "PUBLISHED", "revision_no": 1}
        for field, value in (
            ("source", "manual"),
            ("source", "LEADER"),
            ("status", "DRAFT"),
            ("revision_no", "1"),
            ("revision_no", True),
            ("revision_no", 0),
            ("revision_no", -1),
        ):
            after = {**base, field: value}
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                validate_payload("ANNOUNCEMENT_PUBLISHED", None, after)
