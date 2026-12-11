from django.conf import settings
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone


class Lab(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        ARCHIVED = "ARCHIVED", "Archived"

    name = models.CharField(max_length=100)
    description = models.TextField(
        max_length=2000, blank=True, default="", validators=[MaxLengthValidator(2000)]
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_labs"
    )
    created_at = models.DateTimeField(default=timezone.now)
    archived_at = models.DateTimeField(null=True, blank=True)


class LabMembership(models.Model):
    class Role(models.TextChoices):
        MEMBER = "MEMBER", "Member"
        LEADER = "LEADER", "Leader"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        ENDED = "ENDED", "Ended"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lab_memberships"
    )
    lab = models.ForeignKey(Lab, on_delete=models.PROTECT, related_name="memberships")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    active_marker = models.PositiveSmallIntegerField(null=True, blank=True, default=1)
    joined_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    end_reason = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user", "lab", "active_marker"),
                name="org_membership_user_lab_marker_uniq",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="ACTIVE", active_marker__isnull=False, active_marker=1)
                    | models.Q(status="ENDED", active_marker__isnull=True)
                ),
                name="org_membership_status_marker_valid",
            ),
        ]


class LabRequestStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Rejected"
    INVALIDATED = "INVALIDATED", "Invalidated"


class LabCreationRequest(models.Model):
    Status = LabRequestStatus

    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lab_creation_requests"
    )
    proposed_name = models.CharField(max_length=100)
    proposed_description = models.TextField(
        max_length=2000, blank=True, default="", validators=[MaxLengthValidator(2000)]
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reviewed_lab_creation_requests",
        null=True,
        blank=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )
    created_lab = models.OneToOneField(
        Lab, on_delete=models.PROTECT, related_name="creation_request", null=True, blank=True
    )


class LabJoinRequest(models.Model):
    Status = LabRequestStatus

    applicant = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="lab_join_requests"
    )
    lab = models.ForeignKey(Lab, on_delete=models.PROTECT, related_name="join_requests")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reviewed_lab_join_requests",
        null=True,
        blank=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )
    created_membership = models.OneToOneField(
        LabMembership,
        on_delete=models.PROTECT,
        related_name="join_request",
        null=True,
        blank=True,
    )
