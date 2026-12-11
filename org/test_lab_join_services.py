from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound
from org.models import LabJoinRequest, LabMembership
from org.services import (
    approve_lab_join_request,
    reject_lab_join_request,
    submit_lab_join_request,
)


class LabJoinServiceTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.submit_ctx = OperationContext(
            actor_id=1, actor_role=ActorRole.BUSINESS_USER, scope=Scope.PLATFORM,
            lab_id=None, now=timezone.now(), request_id="org-join", event_key="org-join",
            source_ip=None,
        )
        self.review_ctx = replace(
            self.submit_ctx, actor_id=2, actor_role=ActorRole.LEADER, scope=Scope.LAB, lab_id=3
        )
        self.enterContext(patch("org.services.business_savepoint", side_effect=nullcontext))

    def test_submit_uses_only_platform_context_and_explicit_lab_id(self):
        lab_contexts = (self.review_ctx, replace(self.review_ctx, actor_role=ActorRole.BUSINESS_USER))
        with patch("org.services.require_active_lab") as get_lab:
            for ctx in lab_contexts:
                for lab_id in (ctx.lab_id, ctx.lab_id + 1):
                    with self.subTest(ctx=ctx, lab_id=lab_id), self.assertRaises(AccessDenied):
                        submit_lab_join_request(ctx=ctx, lab_id=lab_id)
            with self.assertRaises(InvalidInput):
                submit_lab_join_request(ctx={"actor_id": 1}, lab_id=3)
        get_lab.assert_not_called()

    def test_target_ids_must_be_positive_signed_bigints(self):
        with (
            patch("org.services._require_platform_actor", return_value=1),
            patch("org.services.require_active_lab") as get_lab,
            patch("org.services.require_lab_leader") as require_leader,
            patch.object(LabJoinRequest.objects, "get") as get_request,
        ):
            for invalid in (None, False, "3", 3.0, -1, 0, 2**63):
                with self.subTest(value=invalid):
                    with self.assertRaises(InvalidInput):
                        submit_lab_join_request(ctx=self.submit_ctx, lab_id=invalid)
                    with self.assertRaises(InvalidInput):
                        approve_lab_join_request(ctx=self.review_ctx, request_id=invalid)
                    with self.assertRaises(InvalidInput):
                        reject_lab_join_request(ctx=self.review_ctx, request_id=invalid, review_reason="Reason")
            with self.assertRaises(InvalidInput):
                approve_lab_join_request(ctx=replace(self.review_ctx, lab_id=2**63), request_id=5)
        get_lab.assert_not_called()
        require_leader.assert_not_called()
        get_request.assert_not_called()

    def test_review_checks_scope_and_current_leader_before_loading_request(self):
        with (
            patch("org.services.require_lab_leader", side_effect=ResourceNotFound) as require_leader,
            patch.object(LabJoinRequest.objects, "get") as get_request,
        ):
            with self.assertRaises(AccessDenied):
                approve_lab_join_request(ctx=self.submit_ctx, request_id=5)
            with self.assertRaises(InvalidInput):
                approve_lab_join_request(ctx=None, request_id=5)
            require_leader.assert_not_called()
            with self.assertRaises(ResourceNotFound):
                reject_lab_join_request(ctx=self.review_ctx, request_id=5, review_reason="Reason")
        require_leader.assert_called_once_with(2, 3)
        get_request.assert_not_called()

    def test_rejection_reason_limit_and_normalization(self):
        request = LabJoinRequest(pk=5, applicant_id=1, lab_id=3)
        with (
            patch("org.services.require_lab_leader"),
            patch.object(LabJoinRequest.objects, "get", return_value=request) as get_request,
            patch.object(request, "save") as save,
            patch.object(LabMembership.objects, "create") as create_membership,
        ):
            for invalid in (None, False, [], "", " \t", "原" * 501, " " + "原" * 500):
                with self.subTest(reason=invalid), self.assertRaises(InvalidInput):
                    reject_lab_join_request(ctx=self.review_ctx, request_id=5, review_reason=invalid)
            save.assert_not_called()
            self.assertEqual(request.status, LabJoinRequest.Status.PENDING)
            result = reject_lab_join_request(ctx=self.review_ctx, request_id=5, review_reason=" 原因 ")
        self.assertIs(result, request)
        self.assertEqual(result.status, LabJoinRequest.Status.REJECTED)
        self.assertEqual(result.review_reason, "原因")
        self.assertEqual(result.reviewed_by_id, 2)
        self.assertEqual(result.reviewed_at, self.review_ctx.now)
        get_request.assert_called_with(pk=5, lab_id=3)
        save.assert_called_once_with(update_fields=("status", "reviewed_by", "reviewed_at", "review_reason"))
        create_membership.assert_not_called()

    def test_approval_propagates_read_database_error(self):
        failure = OperationalError("database unavailable")
        with (
            patch("org.services.require_lab_leader"),
            patch.object(LabJoinRequest.objects, "get", side_effect=failure),
            self.assertRaises(OperationalError) as caught,
        ):
            approve_lab_join_request(ctx=self.review_ctx, request_id=5)
        self.assertIs(caught.exception, failure)

    def test_signatures_exclude_workflow_controlled_fields(self):
        calls = (
            (submit_lab_join_request, {"ctx": self.submit_ctx, "lab_id": 3}, ("request_id",)),
            (approve_lab_join_request, {"ctx": self.review_ctx, "request_id": 5}, ("lab_id", "review_reason")),
            (reject_lab_join_request, {"ctx": self.review_ctx, "request_id": 5, "review_reason": "Reason"}, ("lab_id",)),
        )
        for service, arguments, extra_fields in calls:
            for field in (*extra_fields, "applicant_id", "status", "reviewed_by_id", "role", "created_membership_id", "created_at"):
                with self.subTest(service=service.__name__, field=field), self.assertRaises(TypeError):
                    service(**arguments, **{field: 7})
