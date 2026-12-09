"""Who may sign for an account (mostly company accounts) and how many signatures each amount needs.

A mandate is versioned: a change is a new mandate that replaces the active one once a manager approves it.
Signing rules are bands, checked in order, e.g.
    up to 5,000          any 1 signatory
    up to 50,000         1 of group A and 1 of group B
    above                2 of group A
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.common.models import TimeStampedModel
from core_apps.customers.models import kyc_upload_path


def new_mandate_ref() -> str:
    return "MDT" + uuid.uuid4().hex[:10].upper()


class Mandate(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        ACTIVE = "active", "Active"
        REJECTED = "rejected", "Rejected"
        SUPERSEDED = "superseded", "Replaced by a newer mandate"

    reference = models.CharField(max_length=14, unique=True, default=new_mandate_ref, editable=False)
    account = models.ForeignKey("accounts.BankAccount", on_delete=models.PROTECT, related_name="mandates")
    status = models.CharField(max_length=10, choices=Status.choices, db_index=True)
    rules = models.JSONField(help_text='[{"up_to": "5000" | null, "any": 1} or {"up_to": ..., "groups": {"A": 1}}]')
    rules_text = models.TextField(help_text="The rules as typed")
    board_resolution = models.CharField(max_length=120, help_text="Board resolution / power of attorney reference")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_reference = models.CharField(max_length=15, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["account"], condition=Q(status="active"),
                                               name="one_active_mandate_per_account")]

    def __str__(self) -> str:
        return f"{self.reference} {self.account.account_number} {self.status}"


class Signatory(models.Model):
    mandate = models.ForeignKey(Mandate, on_delete=models.CASCADE, related_name="signatories")
    code = models.CharField(max_length=4, help_text="Short code used on slips, e.g. S1")
    name = models.CharField(max_length=120)
    title = models.CharField(max_length=80, blank=True, help_text="e.g. Managing Director")
    group = models.CharField(max_length=1, default="A")
    id_number = models.CharField(max_length=60)
    email = models.EmailField(blank=True, help_text="Lets this person use mobile banking within single-signature limits")
    signature_image = models.ImageField(upload_to=kyc_upload_path)

    class Meta:
        ordering = ["mandate", "code"]
        constraints = [models.UniqueConstraint(fields=["mandate", "code"], name="signatory_code_unique")]

    def __str__(self) -> str:
        return f"{self.code} {self.name} ({self.group})"
