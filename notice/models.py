from django.conf import settings
from django.db import models
from django.utils import timezone


class Notification(models.Model):
    id = models.BigAutoField(primary_key=True)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, null=True, blank=True)
    event_type = models.CharField(max_length=64)
    event_key = models.CharField(max_length=191)
    title = models.CharField(max_length=100)
    content = models.TextField(max_length=2000)
    target_type = models.CharField(max_length=32, blank=True, default="")
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("recipient", "event_key"), name="notice_recipient_event_key_uniq"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(target_type="", target_id__isnull=True)
                    | (
                        ~models.Q(target_type="")
                        & models.Q(target_id__isnull=False, target_id__gt=0)
                    )
                ),
                name="notice_target_pair_valid",
            ),
        ]
