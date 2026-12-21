from django.conf import settings
from django.core.validators import MaxLengthValidator
from django.db import models
from django.utils import timezone


class LeaveRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"
        CANCELLED = "CANCELLED", "Cancelled"
        EXPIRED = "EXPIRED", "Expired"
        COMPLETED = "COMPLETED", "Completed"
        TERMINATED = "TERMINATED", "Terminated"

    class ApprovalMethod(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        SOLE_LEADER = "SOLE_LEADER", "Sole leader"

    id = models.BigAutoField(primary_key=True)
    membership = models.ForeignKey("org.LabMembership", on_delete=models.PROTECT)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    effective_end_at = models.DateTimeField()
    reason = models.TextField(max_length=500, validators=[MaxLengthValidator(500)])
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    approval_method = models.CharField(max_length=16, choices=ApprovalMethod.choices)
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_reason = models.TextField(
        max_length=500, blank=True, default="", validators=[MaxLengthValidator(500)]
    )
    terminated_at = models.DateTimeField(null=True, blank=True)
    termination_reason = models.CharField(max_length=64, blank=True, default="")
    lab_name_snapshot = models.CharField(max_length=100)
    # NULL distinguishes older approvals without verified impact from a real zero.
    cancelled_reservation_count = models.PositiveIntegerField(null=True, editable=False)

    class Meta:
        indexes = [
            models.Index(
                fields=["membership", "status", "start_at"], name="leave_member_status_start_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_at__gt=models.F("start_at")),
                name="leave_original_interval_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(effective_end_at__lte=models.F("end_at")),
                name="leave_effective_end_in_bounds",
            ),
            # A pre-start cancellation or termination can have no effective interval.
            models.CheckConstraint(
                condition=(
                    ~models.Q(status__in=("PENDING", "APPROVED"))
                    | models.Q(effective_end_at__gt=models.F("start_at"))
                ),
                name="leave_open_interval_nonempty",
            ),
        ]


class LeaveReservationCancellation(models.Model):
    leave = models.ForeignKey(LeaveRequest, on_delete=models.PROTECT, related_name="reservation_cancellations")
    reservation = models.OneToOneField("reservation.Reservation", on_delete=models.PROTECT, primary_key=True)
