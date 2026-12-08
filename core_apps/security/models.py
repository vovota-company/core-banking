from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


class SuspiciousActivity(TimeStampedModel):
    class ActivityType(models.TextChoices):
        REPEATED_FAILED_LOGIN = "repeated_failed_login", "Repeated failed logins"
        LARGE_TRANSACTION = "large_transaction", "Large transaction"
        RAPID_TRANSACTIONS = "rapid_transactions", "Rapid transactions"

    activity_type = models.CharField(max_length=30, choices=ActivityType.choices)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="suspicious_activities",
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    reviewed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "suspicious activities"

    def __str__(self) -> str:
        return f"{self.activity_type} @ {self.created_at:%Y-%m-%d %H:%M}"
