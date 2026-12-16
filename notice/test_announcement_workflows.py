from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase
from django.utils import timezone

from audit.announcement_contract import validate_fields, validate_payload
from audit.models import Result
from audit.services import Action
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ServiceUnavailable
from workflows import announcements

from .announcement_actions import apply_manual_form
from .services import NotificationContractError, _governance_key


class AnnouncementWorkflowRules(SimpleTestCase):
    def test_manual_audit_six_combinations_use_persisted_version_and_no_text(self):
        first = dict(source="MANUAL", status="PUBLISHED", revision_no=1)
        second = first | {"revision_no": 2}
        for role, scope, lab in ((ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None),
                                 (ActorRole.LEADER, Scope.LAB, 3)):
            ctx = OperationContext(2, role, scope, lab, timezone.now(), "r", "manual", None)
            for action, before, after in (
                (Action.ANNOUNCEMENT_PUBLISHED, None, first),
                (Action.ANNOUNCEMENT_EDITED, first, second),
                (Action.ANNOUNCEMENT_WITHDRAWN, second, second | {"status": "WITHDRAWN"}),
            ):
                row = Mock(pk=7, lab_id=lab, title="private", content="private", **after)
                row.revisions.order_by.return_value.first.return_value = row
                with self.subTest(role=role, action=action), patch.object(announcements.audit, "record_event") as write:
                    announcements._record(ctx, action, row, before)
                    write.assert_called_once_with(ctx=ctx, action=action, target_type="ANNOUNCEMENT",
                                                  target_id=7, result=Result.SUCCESS, reason_code=None,
                                                  before_data=before, after_data=after)
                    validate_fields(ctx, action, Result.SUCCESS, None, 7)
                    validate_payload(action, before, after)
                    row.refresh_from_db.assert_called_once()

    def test_audit_failure_cannot_be_treated_as_success(self):
        ctx = OperationContext(2, ActorRole.LEADER, Scope.LAB, 3, timezone.now(), "r", "manual", None)
        row = Mock(pk=1, lab_id=3, source="MANUAL", status="PUBLISHED", revision_no=1)
        row.revisions.order_by.return_value.first.return_value = row
        with patch.object(announcements.audit, "record_event", return_value=None), self.assertRaises(ServiceUnavailable):
            announcements._record(ctx, Action.ANNOUNCEMENT_PUBLISHED, row, None)

    def test_adapter_rejects_untrusted_fields_and_target_before_workflow(self):
        for changes in ({"operation": "delete"}, {"announcement_id": 1},
                        {"data": {"title": "t", "content": "c", "lab_id": 1}}):
            with self.assertRaises(InvalidInput):
                apply_manual_form(**(dict(request_ctx=None, lab_id=None, operation="publish",
                                          data={}, files={}) | changes))

    def test_governance_keys_require_audit_id_purpose_and_actual_scope(self):
        for event, key in (
            ("LAB_LEADER_APPOINTED", "lab_membership:7:99:appointed"),
            ("LAB_LEADER_REMOVED", "lab_membership:7:100:removed"),
            ("LAB_DISSOLVED", "lab:7:1:dissolved"),
        ):
            ctx = OperationContext(1, ActorRole.PLATFORM_ADMIN, Scope.LAB, 7, timezone.now(), "r", key, None)
            _governance_key(event, key, ctx, 7)
            for bad in (key + "x", key.replace(":7:", ":8:"), f"lab_membership:7:{2**63}:appointed"):
                with self.assertRaises(NotificationContractError):
                    _governance_key(event, bad, replace(ctx, event_key=bad), 7)
            for change in ({"event_key": "other"}, {"actor_role": ActorRole.LEADER}):
                with self.assertRaises(NotificationContractError):
                    _governance_key(event, key, replace(ctx, **change), 7)
