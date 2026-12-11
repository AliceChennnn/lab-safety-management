from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class AccountType(models.TextChoices):
        BUSINESS = "BUSINESS", "Business"
        ADMIN = "ADMIN", "Administrator"

    account_type = models.CharField(
        max_length=16,
        choices=AccountType.choices,
        default=AccountType.BUSINESS,
    )
    failed_login_count = models.PositiveIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    session_version = models.PositiveBigIntegerField(default=1)
