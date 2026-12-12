from uuid import uuid4

from django.conf import settings
from django.db import models
from django.utils import timezone

from common.enums import ActorRole, Scope


class Result(models.TextChoices):
    SUCCESS = "SUCCESS", "成功"
    DENIED = "DENIED", "拒绝"
    FAILED = "FAILED", "失败"


class AuditLog(models.Model):
    event_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    occurred_at = models.DateTimeField(default=timezone.now)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    actor_role = models.CharField(max_length=24, choices=[(role.value, role.value) for role in ActorRole])
    scope = models.CharField(max_length=16, choices=[(scope.value, scope.value) for scope in Scope])
    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, null=True, blank=True)
    action = models.CharField(max_length=64)
    target_type = models.CharField(max_length=32, blank=True, default="")
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    result = models.CharField(max_length=16, choices=Result.choices)
    reason_code = models.CharField(max_length=64, blank=True, default="")
    detail = models.TextField(max_length=500, blank=True, default="")
    before_data = models.JSONField(null=True, blank=True)
    after_data = models.JSONField(null=True, blank=True)
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(scope="PLATFORM", lab__isnull=True) |
                           models.Q(scope="LAB", lab__isnull=False)),
                name="audit_scope_lab_valid",
            ),
            models.CheckConstraint(
                condition=(models.Q(target_type="", target_id__isnull=True) |
                           (~models.Q(target_type="") &
                            models.Q(target_id__isnull=False, target_id__gt=0))),
                name="audit_target_pair_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["scope", "lab", "occurred_at"], name="audit_scope_time_idx"),
            models.Index(fields=["actor", "occurred_at"], name="audit_actor_time_idx"),
            models.Index(fields=["action", "result", "occurred_at"], name="audit_action_time_idx"),
        ]
