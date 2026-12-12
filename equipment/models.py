from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models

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
