from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone

# Compare identifiers and protocol values exactly, including case and trailing spaces.
_EXACT_COLLATION = "utf8mb4_0900_bin"


class EquipmentCategory(models.Model):
    class ApprovalMode(models.TextChoices):
        AUTO = "AUTO", "Automatic"
        MANUAL = "MANUAL", "Manual"

    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, related_name="equipment_categories")
    name = models.CharField(max_length=100)
    description = models.TextField(max_length=2000, blank=True, default="", validators=[MaxLengthValidator(2000)])
    requires_qualification = models.BooleanField(default=True)
    approval_mode = models.CharField(
        max_length=16, choices=ApprovalMode.choices, default=ApprovalMode.AUTO, db_collation=_EXACT_COLLATION,
    )
    training_requirement = models.TextField(
        max_length=2000, blank=True, default="", validators=[MaxLengthValidator(2000)],
    )
    policy_version = models.PositiveBigIntegerField(default=1)
    training_version = models.PositiveBigIntegerField(default=1)
    last_policy_change_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(approval_mode__in=("AUTO", "MANUAL")),
                name="equip_category_approval_valid",
            ),
        ]


class Equipment(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "AVAILABLE", "Available"
        SUSPECTED_FAULT = "SUSPECTED_FAULT", "Suspected fault"
        FAULTED = "FAULTED", "Faulted"
        ARCHIVED = "ARCHIVED", "Archived"

    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, related_name="equipment")
    category = models.ForeignKey(EquipmentCategory, on_delete=models.PROTECT, related_name="equipment")
    asset_code = models.CharField(max_length=64, db_collation=_EXACT_COLLATION)
    name = models.CharField(max_length=100)
    model = models.CharField(max_length=100, blank=True, default="")
    location = models.CharField(max_length=100, blank=True, default="")
    description = models.TextField(max_length=2000, blank=True, default="", validators=[MaxLengthValidator(2000)])
    status = models.CharField(
        max_length=24, choices=Status.choices, default=Status.AVAILABLE, db_collation=_EXACT_COLLATION,
    )
    booking_open = models.BooleanField(default=True)
    policy_version = models.PositiveBigIntegerField(default=1)
    last_policy_change_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("lab", "asset_code"), name="equip_lab_asset_code_uniq"),
            models.CheckConstraint(
                condition=models.Q(status__in=("AVAILABLE", "SUSPECTED_FAULT", "FAULTED", "ARCHIVED")),
                name="equip_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(booking_open=False) | models.Q(status="AVAILABLE"),
                name="equip_open_only_when_available",
            ),
        ]

    def clean(self):
        super().clean()
        if self.lab_id is None or self.category_id is None:
            return
        # Writes must validate the category and its lab inside the workflow transaction.
        try:
            category_lab_id = self.category.lab_id
        except EquipmentCategory.DoesNotExist:
            return  # The foreign key field reports the missing category during full_clean().
        if category_lab_id != self.lab_id:
            raise ValidationError({"category": "设备与设备类别必须属于同一实验室。"})


class EquipmentPolicyRequest(models.Model):
    """M2 supports creation only. A new target gets its ID at approval."""

    class Kind(models.TextChoices):
        CREATE_CATEGORY = "CREATE_NO_QUALIFICATION_CATEGORY", "Create exempt category"
        ADD_EQUIPMENT = "ADD_EQUIPMENT_TO_EXEMPT_CATEGORY", "Add equipment to exempt category"
        CHANGE_APPROVAL_MODE = "CHANGE_CATEGORY_APPROVAL_MODE", "Change category approval mode"
        CHANGE_QUALIFICATION = "CHANGE_CATEGORY_QUALIFICATION", "Change category qualification requirement"
        CHANGE_TRAINING = "CHANGE_CATEGORY_TRAINING", "Change category training requirement"
        CHANGE_EQUIPMENT_CATEGORY = "CHANGE_EQUIPMENT_CATEGORY", "Change equipment category"
        CHANGE_EQUIPMENT_MODEL = "CHANGE_EQUIPMENT_MODEL", "Change equipment model"

    class Target(models.TextChoices):
        CATEGORY = "CATEGORY", "Category"
        EQUIPMENT = "EQUIPMENT", "Equipment"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        INVALIDATED = "INVALIDATED", "Invalidated"

    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, related_name="equipment_policy_requests")
    request_type = models.CharField(max_length=40, choices=Kind, db_collation=_EXACT_COLLATION)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="equipment_policy_requests",
    )
    target_type = models.CharField(max_length=24, choices=Target, db_collation=_EXACT_COLLATION)
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    expected_policy_version = models.PositiveBigIntegerField(null=True, blank=True)
    expected_category_version = models.PositiveBigIntegerField(null=True, blank=True)
    expected_target_category_version = models.PositiveBigIntegerField(null=True, blank=True)
    expected_training_version = models.PositiveBigIntegerField(null=True, blank=True)
    proposed_changes = models.JSONField()
    comparison_snapshot = models.JSONField(null=True, blank=True)
    reason = models.TextField(max_length=500, validators=[MaxLengthValidator(500)])
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING, db_collation=_EXACT_COLLATION)
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="reviewed_equipment_policy_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)])

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="equip_policy_type_version",
                condition=(
                    models.Q(
                        expected_policy_version__isnull=True,
                        expected_target_category_version__isnull=True,
                        expected_training_version__isnull=True,
                    )
                    & (
                        models.Q(request_type="CREATE_NO_QUALIFICATION_CATEGORY", target_type="CATEGORY",
                                 expected_category_version__isnull=True)
                        | models.Q(request_type="ADD_EQUIPMENT_TO_EXEMPT_CATEGORY", target_type="EQUIPMENT",
                                   expected_category_version__isnull=False)
                    )
                ) | (
                    models.Q(
                        request_type__in=(
                            "CHANGE_CATEGORY_APPROVAL_MODE", "CHANGE_CATEGORY_QUALIFICATION",
                            "CHANGE_CATEGORY_TRAINING", "CHANGE_EQUIPMENT_CATEGORY",
                            "CHANGE_EQUIPMENT_MODEL",
                        ),
                        target_id__isnull=False, expected_policy_version__isnull=False,
                        expected_category_version__isnull=True,
                    )
                ),
            ),
            models.CheckConstraint(
                name="equip_policy_review_state",
                condition=(
                    models.Q(status__in=["PENDING", "INVALIDATED"], reviewed_by__isnull=True,
                             reviewed_at__isnull=True, review_reason="")
                    | (
                        models.Q(reviewed_by__isnull=False, reviewed_at__isnull=False)
                        & ~models.Q(reviewed_by=models.F("requested_by"))
                        & (
                            models.Q(status="APPROVED", target_id__isnull=False, review_reason="")
                            | (models.Q(status="REJECTED", review_reason__gt=""))
                        )
                    )
                ),
            ),
        ]
