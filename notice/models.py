from django.conf import settings
from django.core.validators import MaxLengthValidator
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


class Announcement(models.Model):
    class Source(models.TextChoices):
        MANUAL = "MANUAL", "Manual"
        SYSTEM = "SYSTEM", "System"

    class Status(models.TextChoices):
        PUBLISHED = "PUBLISHED", "Published"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"

    lab = models.ForeignKey("org.Lab", on_delete=models.PROTECT, null=True, blank=True)
    source = models.CharField(
        max_length=16, choices=Source.choices, default=Source.MANUAL, db_collation="utf8mb4_0900_bin",
    )
    title = models.CharField(max_length=100)
    content = models.TextField(max_length=4000, validators=[MaxLengthValidator(4000)])
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PUBLISHED, db_collation="utf8mb4_0900_bin",
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="published_announcements",
    )
    published_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="updated_announcements",
    )
    updated_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="withdrawn_announcements",
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    event_key = models.CharField(
        max_length=191, unique=True, null=True, blank=True, db_collation="utf8mb4_0900_bin",
    )

    class Meta:
        indexes = [
            models.Index(fields=["lab", "status", "published_at"], name="notice_lab_status_time_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(source="MANUAL", event_key__isnull=True, published_by__isnull=False)
                    | (
                        models.Q(source="SYSTEM", lab__isnull=False, event_key__isnull=False,
                                 status="PUBLISHED", updated_by__isnull=True, updated_at__isnull=True)
                        & ~models.Q(event_key="")
                    )
                ),
                name="notice_announcement_source",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="PUBLISHED", withdrawn_by__isnull=True, withdrawn_at__isnull=True)
                    | models.Q(status="WITHDRAWN", withdrawn_by__isnull=False, withdrawn_at__isnull=False)
                ),
                name="notice_announcement_status",
            ),
        ]


class _RevisionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise TypeError("Announcement history is immutable.")

    def delete(self):
        raise TypeError("Announcement history is immutable.")

    def bulk_create(self, objs, **kwargs):
        if kwargs.get("update_conflicts"):
            raise TypeError("Announcement history is immutable.")
        return super().bulk_create(objs, **kwargs)


class AnnouncementRevision(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="revisions")
    revision_no = models.PositiveIntegerField()
    title = models.CharField(max_length=100)
    content = models.TextField(max_length=4000, validators=[MaxLengthValidator(4000)])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    objects = _RevisionQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["announcement", "revision_no"], name="notice_revision_uniq"),
            models.CheckConstraint(condition=models.Q(revision_no__gte=1), name="notice_revision_positive"),
        ]

    def save(self, **kwargs):
        if not self._state.adding:
            raise TypeError("Announcement history is immutable.")
        # Even a new Python object with an existing primary key must never update it.
        kwargs["force_insert"] = True
        return super().save(**kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError("Announcement history is immutable.")
