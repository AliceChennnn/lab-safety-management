from django.db import models


class SystemWriteLock(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1),
                name="common_system_write_lock_id_eq_1",
            ),
        ]
