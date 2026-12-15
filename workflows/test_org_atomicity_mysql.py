"""M2.A9.2: failure after durable writes have been attempted inside the workflow."""

from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, OperationalError
from django.utils import timezone

from audit.models import AuditLog, Result
from audit.services import Action
from common.enums import ActorRole, Scope
from notice.models import Notification
from notice.services import NotificationContractError, create_notifications
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from workflows import org
from workflows.test_org_mysql import OrgWorkflowFixture


class OrgAtomicityTests(OrgWorkflowFixture):
    def assert_failed(self, ctx, baseline, action, *, creation=None):
        self.assert_protected_state(baseline)
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.actor_id, log.result, log.reason_code),
                         (ctx.actor_id, Result.FAILED, "SERVICE_UNAVAILABLE"))
        self.assertEqual((log.scope, log.lab_id), (Scope.PLATFORM, None))
        self.assertEqual((log.before_data, log.after_data, log.detail), (None, None, ""))
        if creation:
            expected = (action, ActorRole.PLATFORM_ADMIN,
                        "LAB_CREATION_REQUEST", creation.pk)
        else:
            expected = (action, ActorRole.BUSINESS_USER, "", None)
        self.assertEqual((log.action, log.actor_role, log.target_type, log.target_id), expected)

    def test_r01_creation_approval_fails_after_real_notification(self):
        request = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="New lab")
        ctx = self.login(self.admin)
        baseline = self.protected_snapshot()
        original = OperationalError("late failure")

        def fail_after_write(**kwargs):
            create_notifications(**kwargs)
            lab = Lab.objects.get(creation_request=request)
            leader = LabMembership.objects.get(lab=lab, user=self.applicant)
            self.assertEqual(leader.role, LabMembership.Role.LEADER)
            self.assert_event(
                ctx, request, Action.LAB_CREATION_APPROVED, ActorRole.PLATFORM_ADMIN,
                [self.applicant.pk], "approved", approval={"created_lab_id": lab.pk},
            )
            self.assertEqual((request.created_lab_id, request.reviewed_by_id), (lab.pk, ctx.actor_id))
            raise original

        with (
            patch("notice.services.create_notifications", side_effect=fail_after_write) as notify,
            self.assertRaises(OperationalError) as caught,
        ):
            org.approve_lab_creation_request(request_ctx=ctx, request_id=request.pk)
        notify.assert_called_once()
        self.assertIs(caught.exception, original)
        self.assert_failed(ctx, baseline, Action.LAB_CREATION_APPROVED, creation=request)

    def prepare_batch(self):
        self.leaders = [self.leader.pk, self.second_leader().pk]
        prior = Notification.objects.create(
            recipient=self.leader, event_key="prior", event_type="LAB_JOIN_SUBMITTED",
            title="Existing", content="Existing", read_at=timezone.now(),
        )
        self.notice_ids.add(prior.pk)
        self.ctx = self.login(self.applicant)
        self.baseline = self.protected_snapshot()

    def test_r02_second_insert_hits_real_target_constraint(self):
        self.prepare_batch()
        write = Notification.objects.get_or_create
        recipients = []

        def break_second(**kwargs):
            recipients.append(kwargs["recipient_id"])
            if len(recipients) == 2:
                request = LabJoinRequest.objects.get(applicant=self.applicant, lab=self.lab)
                self.assert_event(
                    self.ctx, request, Action.LAB_JOIN_SUBMITTED, ActorRole.BUSINESS_USER,
                    recipients[:1], "submitted",
                )
                kwargs["defaults"]["target_id"] = 0
            return write(**kwargs)

        with (
            patch.object(Notification.objects, "get_or_create", side_effect=break_second),
            self.assertRaises(IntegrityError) as caught,
        ):
            org.submit_lab_join_request(request_ctx=self.ctx, lab_id=self.lab.pk)
        self.assertCountEqual(recipients, self.leaders)
        self.assertEqual(caught.exception.args[0], 3819)
        self.assertIn("notice_target_pair_valid", str(caught.exception))
        self.assert_failed(self.ctx, self.baseline, Action.LAB_JOIN_SUBMITTED)

    def test_r03_incomplete_receipt_aborts_batch_without_retry(self):
        self.prepare_batch()

        def truncate(**kwargs):
            rows = create_notifications(**kwargs)
            self.assertEqual(len(rows), 2)
            request = LabJoinRequest.objects.get(applicant=self.applicant, lab=self.lab)
            self.assert_event(
                self.ctx, request, Action.LAB_JOIN_SUBMITTED, ActorRole.BUSINESS_USER,
                self.leaders, "submitted",
            )
            return rows[:1]

        with (
            patch("notice.services.create_notifications", side_effect=truncate) as notify,
            self.assertRaisesRegex(NotificationContractError, "Incomplete ORG notification delivery"),
        ):
            org.submit_lab_join_request(request_ctx=self.ctx, lab_id=self.lab.pk)
        notify.assert_called_once()
        self.assert_failed(self.ctx, self.baseline, Action.LAB_JOIN_SUBMITTED)

    def test_r04_submission_failure_omits_private_text_and_transient_target(self):
        ctx = self.login(self.applicant)
        baseline = self.protected_snapshot()
        marker = uuid4().hex
        original = OperationalError("internal-" + marker)

        def fail(**kwargs):
            create_notifications(**kwargs)
            request = LabCreationRequest.objects.get(pk=kwargs["target_id"])
            self.assertEqual(request.proposed_description, marker)
            self.assert_event(ctx, request, Action.LAB_CREATION_SUBMITTED, ActorRole.BUSINESS_USER,
                              [self.admin.pk], "submitted")
            raise original

        with (
            patch("notice.services.create_notifications", side_effect=fail) as notify,
            self.assertRaises(OperationalError) as caught,
        ):
            org.submit_lab_creation_request(request_ctx=ctx, proposed_name=marker, proposed_description=marker)
        self.assertIs(caught.exception, original)
        notify.assert_called_once()
        self.assert_failed(ctx, baseline, Action.LAB_CREATION_SUBMITTED)
        self.assert_private(ctx, marker)
