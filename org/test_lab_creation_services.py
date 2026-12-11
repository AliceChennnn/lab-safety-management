from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

from django.db import OperationalError
from django.test import SimpleTestCase
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from org.models import Lab, LabCreationRequest, LabMembership
from org.services import (
    approve_lab_creation_request,
    reject_lab_creation_request,
    submit_lab_creation_request,
)


class LabCreationServiceTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.business_ctx = OperationContext(
            actor_id=1, actor_role=ActorRole.BUSINESS_USER, scope=Scope.PLATFORM,
            lab_id=None, now=timezone.now(), request_id="org-submit",
            event_key="org-submit", source_ip=None,
        )
        self.admin_ctx = replace(self.business_ctx, actor_id=2, actor_role=ActorRole.PLATFORM_ADMIN)
        self.enterContext(patch("org.services.business_savepoint", side_effect=nullcontext))

    def test_submit_rejects_invalid_text(self):
        cases = (
            {"proposed_name": None}, {"proposed_name": 10}, {"proposed_name": ""},
            {"proposed_name": " \n\t"}, {"proposed_name": "科" * 101},
            {"proposed_description": None}, {"proposed_description": []},
            {"proposed_description": "文" * 2001},
        )
        with patch("org.services._require_platform_actor", return_value=1):
            for invalid in cases:
                with self.subTest(invalid=invalid), self.assertRaises(InvalidInput):
                    submit_lab_creation_request(
                        ctx=self.business_ctx, **({"proposed_name": "Valid"} | invalid)
                    )

    def test_submit_binds_fields_and_accepts_model_limits(self):
        name, description = "科" * 100, " 文" * 1000
        with (
            patch("org.services._require_platform_actor", return_value=1),
            patch.object(LabCreationRequest.objects, "create") as create,
        ):
            result = submit_lab_creation_request(
                ctx=self.business_ctx, proposed_name=name, proposed_description=description
            )
        self.assertIs(result, create.return_value)
        create.assert_called_once_with(
            applicant_id=1, proposed_name=name, proposed_description=description,
            status=LabCreationRequest.Status.PENDING, created_at=self.business_ctx.now,
        )

    def test_reject_requires_nonblank_reason_and_enforces_model_limit(self):
        request = LabCreationRequest(pk=3, applicant_id=1)
        with (
            patch("org.services._require_platform_actor", return_value=2),
            patch.object(LabCreationRequest.objects, "get", return_value=request),
            patch.object(request, "save") as save,
        ):
            for invalid in (None, False, [], "", " \t", "原" * 501):
                with self.subTest(invalid=invalid), self.assertRaises(InvalidInput):
                    reject_lab_creation_request(ctx=self.admin_ctx, request_id=3, review_reason=invalid)
            save.assert_not_called()
            result = reject_lab_creation_request(ctx=self.admin_ctx, request_id=3, review_reason="原" * 500)
        self.assertIs(result, request)
        self.assertEqual(request.review_reason, "原" * 500)
        save.assert_called_once_with(update_fields=("status", "reviewed_by", "reviewed_at", "review_reason"))

    def test_review_rejects_invalid_ids_before_lookup(self):
        with (
            patch("org.services._require_platform_actor", return_value=2),
            patch.object(LabCreationRequest.objects, "get") as read,
        ):
            for invalid in (None, False, "3", 3.0, -1, 0, 2**63):
                for review, fields in (
                    (approve_lab_creation_request, {}),
                    (reject_lab_creation_request, {"review_reason": "Reason"}),
                ):
                    with self.subTest(review=review.__name__, invalid=invalid), self.assertRaises(InvalidInput):
                        review(ctx=self.admin_ctx, request_id=invalid, **fields)
            read.assert_not_called()

    def test_operation_context_role_and_scope_are_required(self):
        lab_admin = replace(self.admin_ctx, scope=Scope.LAB, lab_id=3)
        system = replace(self.admin_ctx, actor_id=None, actor_role=ActorRole.SYSTEM)
        with patch.object(LabCreationRequest.objects, "get") as read:
            for ctx in (self.business_ctx, lab_admin, system):
                with self.subTest(ctx=ctx), self.assertRaises(AccessDenied):
                    approve_lab_creation_request(ctx=ctx, request_id=3)
            with self.assertRaises(InvalidInput):
                approve_lab_creation_request(ctx={"actor_id": 2}, request_id=3)
            with self.assertRaises(AccessDenied):
                submit_lab_creation_request(ctx=self.admin_ctx, proposed_name="Lab")
            read.assert_not_called()

    def test_missing_terminal_and_corrupt_target_are_classified_as_business_errors(self):
        cases = (
            (LabCreationRequest.DoesNotExist(), ResourceNotFound),
            (LabCreationRequest(status=LabCreationRequest.Status.INVALIDATED), StateConflict),
            (LabCreationRequest(created_lab_id=7), StateConflict),
            (LabCreationRequest(reviewed_by_id=2), StateConflict),
        )
        with patch("org.services._require_platform_actor", return_value=2):
            for result, error in cases:
                with (
                    self.subTest(error=error.__name__),
                    patch("django.db.models.QuerySet.get", side_effect=[result]),
                    self.assertRaises(error),
                ):
                    approve_lab_creation_request(ctx=self.admin_ctx, request_id=3)

    def test_approve_rejects_invalid_stored_text_before_any_write(self):
        cases = (
            ("blank name", " \t\n", "Description"),
            ("name too long", "科" * 101, "Description"),
            ("description too long", "Materials", "文" * 2001),
        )
        for case, name, description in cases:
            request = LabCreationRequest(
                pk=3, applicant_id=1, proposed_name=name, proposed_description=description
            )
            with (
                self.subTest(case=case),
                patch("org.services._require_platform_actor", return_value=2),
                patch.object(LabCreationRequest.objects, "get", return_value=request),
                patch.object(User.objects, "filter") as applicant,
                patch.object(Lab.objects, "create", return_value=Lab(pk=4)) as create_lab,
                patch.object(LabMembership.objects, "create") as create_membership,
                patch.object(request, "save") as save,
            ):
                applicant.return_value.exists.return_value = True
                with self.assertRaises(StateConflict):
                    approve_lab_creation_request(ctx=self.admin_ctx, request_id=request.pk)
                create_lab.assert_not_called()
                create_membership.assert_not_called()
                save.assert_not_called()

    def test_approve_preserves_valid_stored_text_at_model_limits(self):
        name, description = " " + "科" * 98 + "\t", " " + "文" * 1998 + "\n"
        request = LabCreationRequest(
            pk=3, applicant_id=1, proposed_name=name, proposed_description=description
        )
        lab = Lab(pk=4)
        with (
            patch("org.services._require_platform_actor", return_value=2),
            patch.object(LabCreationRequest.objects, "get", return_value=request),
            patch.object(User.objects, "filter") as applicant,
            patch.object(Lab.objects, "create", return_value=lab) as create_lab,
            patch.object(LabMembership.objects, "create"),
            patch.object(request, "save"),
        ):
            applicant.return_value.exists.return_value = True
            result = approve_lab_creation_request(ctx=self.admin_ctx, request_id=request.pk)
        self.assertEqual(create_lab.call_args.kwargs["name"], name)
        self.assertEqual(create_lab.call_args.kwargs["description"], description)
        self.assertEqual(result.proposed_name, name)
        self.assertEqual(result.proposed_description, description)
        self.assertEqual(result.status, LabCreationRequest.Status.APPROVED)
        self.assertIs(result.created_lab, lab)

    def test_either_review_rejects_pending_request_with_partial_review_history(self):
        for reviewed in ({"reviewed_at": self.admin_ctx.now}, {"review_reason": "Existing reason"}):
            request = LabCreationRequest(pk=3, applicant_id=1, proposed_name="Materials", **reviewed)
            before = {field.attname: getattr(request, field.attname) for field in request._meta.concrete_fields}
            with (
                self.subTest(fields=reviewed),
                patch("org.services._require_platform_actor", return_value=2),
                patch.object(LabCreationRequest.objects, "get", return_value=request),
                patch.object(request, "save") as save,
            ):
                with self.assertRaises(StateConflict):
                    approve_lab_creation_request(ctx=self.admin_ctx, request_id=request.pk)
                self.assertEqual({field: getattr(request, field) for field in before}, before)
                with self.assertRaises(StateConflict):
                    reject_lab_creation_request(ctx=self.admin_ctx, request_id=request.pk, review_reason="New reason")
                self.assertEqual({field: getattr(request, field) for field in before}, before)
                save.assert_not_called()

    def test_infrastructure_failure_propagates(self):
        failure = OperationalError("database unavailable")
        with (
            patch("django.db.models.QuerySet.get", side_effect=failure),
            self.assertRaises(OperationalError) as caught,
        ):
            approve_lab_creation_request(ctx=self.admin_ctx, request_id=3)
        self.assertIs(caught.exception, failure)

    def test_approve_propagates_database_error_from_lab_write(self):
        request = LabCreationRequest(pk=3, applicant_id=1, proposed_name="Materials")
        failure = OperationalError("database unavailable")
        with (
            patch("org.services._require_platform_actor", return_value=2),
            patch.object(LabCreationRequest.objects, "get", return_value=request),
            patch.object(User.objects, "filter") as applicant,
            patch.object(Lab.objects, "create", side_effect=failure),
            self.assertRaises(OperationalError) as caught,
        ):
            applicant.return_value.exists.return_value = True
            approve_lab_creation_request(ctx=self.admin_ctx, request_id=request.pk)
        self.assertIs(caught.exception, failure)

    def test_signatures_exclude_workflow_controlled_fields(self):
        for service, arguments in (
            (submit_lab_creation_request, {"ctx": self.business_ctx, "proposed_name": "Lab"}),
            (approve_lab_creation_request, {"ctx": self.admin_ctx, "request_id": 3}),
            (reject_lab_creation_request,
             {"ctx": self.admin_ctx, "request_id": 3, "review_reason": "Reason"}),
        ):
            for field in ("applicant_id", "status", "reviewed_by_id", "created_lab_id", "role", "created_at"):
                with self.subTest(service=service.__name__, field=field), self.assertRaises(TypeError):
                    service(**arguments, **{field: 7})
