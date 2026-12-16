from contextlib import suppress

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone


class FaultReport(models.Model):
    class OccurrenceStage(models.TextChoices):
        BEFORE = "BEFORE", "Before use"
        DURING = "DURING", "During use"
        AFTER = "AFTER", "After use"
        OTHER = "OTHER", "Other"

    class Status(models.TextChoices):
        REPORTED = "REPORTED", "Reported"
        CONFIRMED = "CONFIRMED", "Confirmed"
        DISMISSED = "DISMISSED", "Dismissed"
        RESOLVED = "RESOLVED", "Resolved"
        SCRAPPED = "SCRAPPED", "Scrapped"
        LAB_CLOSED = "LAB_CLOSED", "Laboratory closed"

    OPEN_STATUSES = (Status.REPORTED, Status.CONFIRMED)

    equipment = models.ForeignKey(
        "equipment.Equipment", on_delete=models.PROTECT, related_name="fault_reports",
    )
    reporter = models.ForeignKey(
        "org.LabMembership", on_delete=models.PROTECT, related_name="fault_reports",
    )
    usage = models.ForeignKey(
        "usage.UsageRecord", on_delete=models.PROTECT, null=True, blank=True, related_name="fault_reports",
    )
    description = models.TextField(max_length=2000, validators=[MaxLengthValidator(2000)])
    occurrence_stage = models.CharField(
        max_length=24, choices=OccurrenceStage.choices, db_collation="utf8mb4_0900_bin",
    )
    reported_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.REPORTED, db_collation="utf8mb4_0900_bin",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="confirmed_fault_reports",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmation_note = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)],
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="closed_fault_reports",
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closure_note = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)],
    )

    class Meta:
        indexes = [
            models.Index(fields=("equipment", "status"), name="fault_equipment_status_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(occurrence_stage__in=("BEFORE", "DURING", "AFTER", "OTHER")),
                name="fault_occurrence_stage_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=("REPORTED", "CONFIRMED", "DISMISSED", "RESOLVED", "SCRAPPED", "LAB_CLOSED"),
                ),
                name="fault_report_status_valid",
            ),
        ]

    def clean(self):
        super().clean()
        if self.equipment_id is None:
            return
        try:
            lab_id = self.equipment.lab_id
        except ObjectDoesNotExist:
            return  # The foreign key field reports a missing equipment record.

        # These checks aid model validation. The workflow rechecks all bindings within its transaction.
        errors = {}
        if self.reporter_id is not None:
            with suppress(ObjectDoesNotExist):
                if self.reporter.lab_id != lab_id:
                    errors["reporter"] = "故障报告人必须属于设备所在实验室。"
        if self.usage_id is not None:
            with suppress(ObjectDoesNotExist):
                if self.usage.reservation.equipment_id != self.equipment_id:
                    errors["usage"] = "故障报告必须关联同一设备的使用记录。"
        if errors:
            raise ValidationError(errors)


class ActiveFault(models.Model):
    """Current marker for an open fault. Removing it preserves the historical report."""

    equipment = models.OneToOneField(
        "equipment.Equipment", on_delete=models.PROTECT, related_name="active_fault",
    )
    fault = models.OneToOneField(FaultReport, on_delete=models.PROTECT, related_name="active_marker")

    def clean(self):
        super().clean()
        if self.fault_id is None:
            return
        try:
            fault = self.fault
        except ObjectDoesNotExist:
            return  # The foreign key field reports a missing fault report.
        if self.equipment_id is not None and fault.equipment_id != self.equipment_id:
            raise ValidationError({"fault": "开放故障与报告必须属于同一设备。"})
        if fault.status not in FaultReport.OPEN_STATUSES:
            raise ValidationError({"fault": "开放故障必须关联尚未关闭的故障报告。"})


class FaultBookingRecovery(models.Model):
    """Historical fact of one actual booking reopening for a fault."""

    fault = models.OneToOneField(FaultReport, on_delete=models.PROTECT, related_name="booking_recovery")
    reopened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="fault_booking_recoveries",
    )
    reopened_at = models.DateTimeField()
    with_repair = models.BooleanField()
