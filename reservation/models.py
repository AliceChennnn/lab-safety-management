from django.conf import settings
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone


class ReservationStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    APPROVED = "APPROVED", "Approved"
    IN_USE = "IN_USE", "In use"
    COMPLETED = "COMPLETED", "Completed"
    REJECTED = "REJECTED", "Rejected"
    CANCELLED = "CANCELLED", "Cancelled"
    EXPIRED = "EXPIRED", "Expired"


class ReservationApprovalMethod(models.TextChoices):
    AUTO = "AUTO", "Automatic"
    MANUAL = "MANUAL", "Manual"
    SOLE_LEADER = "SOLE_LEADER", "Sole leader"


class Reservation(models.Model):
    Status = ReservationStatus
    ApprovalMethod = ReservationApprovalMethod

    membership = models.ForeignKey("org.LabMembership", on_delete=models.PROTECT)
    equipment = models.ForeignKey("equipment.Equipment", on_delete=models.PROTECT)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    # Creation sets this to end_at; early completion may only shorten it.
    effective_end_at = models.DateTimeField()
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING,
        db_collation="utf8mb4_0900_bin",
    )
    approval_method = models.CharField(
        max_length=16, choices=ApprovalMethod.choices, db_collation="utf8mb4_0900_bin",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="reviewed_reservations",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)],
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="cancelled_reservations",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=64, blank=True, default="")
    cancellation_note = models.TextField(max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)])
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    lab_name_snapshot = models.CharField(max_length=100)
    equipment_name_snapshot = models.CharField(max_length=100)

    class Meta:
        indexes = [
            models.Index(fields=["equipment", "status", "start_at"], name="res_equipment_state_start_idx"),
            models.Index(fields=["membership", "status", "start_at"], name="res_member_state_start_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_at__gt=models.F("start_at")), name="res_interval_nonempty",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    effective_end_at__gte=models.F("start_at"),
                    effective_end_at__lte=models.F("end_at"),
                ),
                name="res_effective_end_in_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=ReservationStatus.values), name="res_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(approval_method__in=ReservationApprovalMethod.values),
                name="res_approval_method_valid",
            ),
        ]


class ReservationSlot(models.Model):
    reservation = models.ForeignKey(Reservation, on_delete=models.PROTECT, related_name="slots")
    equipment = models.ForeignKey("equipment.Equipment", on_delete=models.PROTECT)
    slot_start = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["equipment", "slot_start"], name="res_equipment_slot_uniq"),
        ]
