import uuid

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "APR" + uuid.uuid4().hex[:12].upper()


class ApprovalRequest(TimeStampedModel):
    """Generic maker/checker request (FRS 15). The maker can never decide it."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending approval"
        APPROVED = "approved", "Approved & executed"
        REJECTED = "rejected", "Rejected"
        FAILED = "failed", "Approved but could not execute"

    reference = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    kind = models.CharField(max_length=30, db_index=True)
    summary = models.CharField(max_length=255)
    payload = models.JSONField(default=dict)
    amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    maker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="approvals_made")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    checker = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="approvals_decided")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_comment = models.CharField(max_length=500, blank=True)
    result_reference = models.CharField(max_length=40, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "kind"])]

    def __str__(self) -> str:
        return f"{self.reference} {self.kind}"
