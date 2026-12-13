from django.conf import settings
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone

_ENUM_COLLATION = "utf8mb4_0900_bin"


class UsageRecord(models.Model):
    class EndMethod(models.TextChoices):
        OWNER = "OWNER", "Owner"
        LEADER = "LEADER", "Leader"

    reservation = models.OneToOneField("reservation.Reservation", on_delete=models.PROTECT)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    start_condition = models.CharField(max_length=32)
    end_condition = models.CharField(max_length=32, blank=True, default="")
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True
    )
    end_method = models.CharField(
        max_length=16, choices=EndMethod.choices, blank=True, default="", db_collation=_ENUM_COLLATION
    )
    end_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )
    remark = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )
    authorization_ended_at = models.DateTimeField(null=True, blank=True)
    authorization_end_reason = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["ended_at"], name="usage_record_ended_at_idx")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ended_at__isnull=True) | models.Q(ended_at__gte=models.F("started_at")),
                name="usage_record_end_not_before_start",
            ),
            models.CheckConstraint(
                condition=models.Q(authorization_ended_at__isnull=True)
                | models.Q(authorization_ended_at__gte=models.F("started_at")),
                name="usage_auth_end_not_before_start",
            ),
            models.CheckConstraint(
                condition=models.Q(end_method__in=("", "OWNER", "LEADER")),
                name="usage_record_end_method_valid",
            ),
        ]


class ActiveUsage(models.Model):
    """Actual occupation, held until the workflow confirms a safe stop."""

    equipment = models.OneToOneField("equipment.Equipment", on_delete=models.PROTECT)
    usage = models.OneToOneField(UsageRecord, on_delete=models.PROTECT)


class UsageAnomaly(models.Model):
    class Type(models.TextChoices):
        OVERDUE = "OVERDUE", "Overdue"
        QUALIFICATION_LOST = "QUALIFICATION_LOST", "Qualification lost"
        ACCOUNT_DISABLED = "ACCOUNT_DISABLED", "Account disabled"
        EQUIPMENT_FAULT = "EQUIPMENT_FAULT", "Equipment fault"
        POLICY_CHANGED = "POLICY_CHANGED", "Policy changed"
        MEMBERSHIP_LOST = "MEMBERSHIP_LOST", "Membership lost"

    usage = models.ForeignKey(UsageRecord, on_delete=models.PROTECT)
    anomaly_type = models.CharField(max_length=32, choices=Type.choices, db_collation=_ENUM_COLLATION)
    detected_at = models.DateTimeField(default=timezone.now)
    occurred_at = models.DateTimeField()
    detail = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["usage", "anomaly_type"], name="usage_anomaly_usage_type_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(anomaly_type__in=(
                    "OVERDUE", "QUALIFICATION_LOST", "ACCOUNT_DISABLED",
                    "EQUIPMENT_FAULT", "POLICY_CHANGED", "MEMBERSHIP_LOST",
                )),
                name="usage_anomaly_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(occurred_at__lte=models.F("detected_at")),
                name="usage_anomaly_detected_not_before_event",
            ),
        ]
