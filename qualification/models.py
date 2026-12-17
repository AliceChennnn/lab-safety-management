from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from equipment.models import EquipmentCategory
from org.models import LabMembership


def _validate_membership_lab(membership, category):
    if membership.lab_id != category.lab_id:
        raise ValidationError({"category": "成员与设备类别必须属于同一实验室。"})


class Qualification(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        EXPIRED = "EXPIRED", "Expired"
        REVOKED = "REVOKED", "Revoked"
        INVALIDATED = "INVALIDATED", "Invalidated"
        SUPERSEDED = "SUPERSEDED", "Superseded"

    membership = models.ForeignKey("org.LabMembership", on_delete=models.PROTECT, related_name="qualifications")
    category = models.ForeignKey(
        "equipment.EquipmentCategory", on_delete=models.PROTECT, related_name="qualifications",
    )
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE, db_collation="utf8mb4_0900_bin")
    active_marker = models.PositiveSmallIntegerField(null=True, blank=True, default=1)
    valid_from = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="qualifications_granted")
    granted_at = models.DateTimeField(default=timezone.now)
    trainer = models.CharField(max_length=100)
    training_date = models.DateField()
    training_evidence = models.TextField(max_length=500, validators=[MaxLengthValidator(500)])
    training_version = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    invalidated_at = models.DateTimeField(null=True, blank=True)
    invalidated_reason = models.CharField(max_length=64, blank=True, default="")
    category_name_snapshot = models.CharField(max_length=100)
    lab_name_snapshot = models.CharField(max_length=100)

    class Meta:
        indexes = [
            models.Index(fields=("membership", "category", "status", "expires_at"), name="qual_member_category_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=("membership", "category", "active_marker"), name="qual_active_unique"),
            models.CheckConstraint(
                condition=(
                    Q(status="ACTIVE", active_marker__isnull=False, active_marker=1)
                    | Q(status__in=("EXPIRED", "REVOKED", "INVALIDATED", "SUPERSEDED"), active_marker__isnull=True)
                ),
                name="qual_status_marker_valid",
            ),
            models.CheckConstraint(
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=F("valid_from")),
                name="qual_valid_interval",
            ),
            models.CheckConstraint(condition=Q(training_version__gte=1), name="qual_training_version_positive"),
        ]

    def clean(self):
        super().clean()
        if self.membership_id is None or self.category_id is None:
            return
        try:
            _validate_membership_lab(self.membership, self.category)
        except (LabMembership.DoesNotExist, EquipmentCategory.DoesNotExist):
            # Field validation reports missing foreign keys.
            pass


class QualificationRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        INVALIDATED = "INVALIDATED", "Invalidated"

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="qualification_requests_submitted",
    )
    beneficiary_membership = models.ForeignKey(
        "org.LabMembership", on_delete=models.PROTECT, related_name="qualification_requests",
    )
    category = models.ForeignKey(
        "equipment.EquipmentCategory", on_delete=models.PROTECT, related_name="qualification_requests",
    )
    requested_expires_at = models.DateTimeField(null=True, blank=True)
    trainer = models.CharField(max_length=100)
    training_date = models.DateField()
    training_evidence = models.TextField(max_length=500, validators=[MaxLengthValidator(500)])
    expected_training_version = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING, db_collation="utf8mb4_0900_bin")
    invalidated_reason = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="qualification_requests_reviewed",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)])
    granted_qualification = models.OneToOneField(
        Qualification, on_delete=models.PROTECT, null=True, blank=True, related_name="grant_request",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=("PENDING", "APPROVED", "REJECTED", "INVALIDATED")), name="qual_request_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(expected_training_version__gte=1), name="qual_request_training_positive",
            ),
        ]

    def clean(self):
        super().clean()
        try:
            if self.beneficiary_membership_id is not None and self.category_id is not None:
                _validate_membership_lab(self.beneficiary_membership, self.category)
            if self.granted_qualification_id is not None and (
                self.granted_qualification.membership_id != self.beneficiary_membership_id
                or self.granted_qualification.category_id != self.category_id
            ):
                raise ValidationError({"granted_qualification": "授予结果必须对应申请的受益成员和类别。"})
        except (LabMembership.DoesNotExist, EquipmentCategory.DoesNotExist, Qualification.DoesNotExist):
            # Field validation reports missing foreign keys.
            pass
