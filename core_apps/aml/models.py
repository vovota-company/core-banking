import uuid

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "ALT" + uuid.uuid4().hex[:12].upper()


class AMLAlert(TimeStampedModel):
    """Monitoring alert that is worked as a case. An alert is NOT proof of wrongdoing (FRS 5.3)."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        UNDER_REVIEW = "under_review", "Under review"
        ESCALATED = "escalated", "Escalated to MLRO"
        CLOSED = "closed", "Closed - no further action"
        REPORTED = "reported", "Reported"

    reference = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    source = models.OneToOneField("security.SuspiciousActivity", null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="aml_alert")
    scenario = models.CharField(max_length=40)
    summary = models.CharField(max_length=255)
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="aml_alerts")
    details = models.JSONField(default=dict, blank=True)
    risk_score = models.PositiveSmallIntegerField(default=50)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.NEW, db_index=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="aml_assigned")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="aml_decided")
    decided_at = models.DateTimeField(null=True, blank=True)
    closure_rationale = models.CharField(max_length=1000, blank=True)
    report_reference = models.CharField(max_length=20, blank=True, help_text="Suspicious transaction report ref")

    class Meta:
        ordering = ["-risk_score", "-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.scenario}"


class AMLNote(TimeStampedModel):
    alert = models.ForeignKey(AMLAlert, on_delete=models.PROTECT, related_name="notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    text = models.CharField(max_length=2000)

    class Meta:
        ordering = ["created_at"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Case notes are append-only.")
        super().save(*args, **kwargs)
