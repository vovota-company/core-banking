"""Branch cash vault (FRS 8): the vault's cash, cash issued to and returned from tellers' tills, cash received
from or sent to the central bank / cash centre, and dual-control vault counts.

GL: tills are 1010 "Cash in tills", the vault is 1011 "Cash in vaults". Moving cash between a till and the vault
posts Dr/Cr 1010 / 1011, so the ledger always shows where the cash is.
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_movement_ref() -> str:
    return "VMV" + uuid.uuid4().hex[:12].upper()


def new_count_ref() -> str:
    return "VCT" + uuid.uuid4().hex[:12].upper()


class Vault(TimeStampedModel):
    branch = models.OneToOneField("users.Branch", on_delete=models.PROTECT, related_name="vault")
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["branch__code"]

    def __str__(self) -> str:
        return f"{self.name} ({self.branch.code})"


class VaultMovement(TimeStampedModel):
    class Kind(models.TextChoices):
        ISSUE = "issue", "Cash issued to a till"
        RETURN = "return", "Cash returned from a till"
        CASH_IN = "cash_in", "Cash received into the vault"
        CASH_OUT = "cash_out", "Cash sent out of the vault"

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for confirmation"
        PENDING_APPROVAL = "pending_approval", "Waiting for approval"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"

    reference = models.CharField(max_length=15, unique=True, default=new_movement_ref, editable=False)
    vault = models.ForeignKey(Vault, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    currency = models.CharField(max_length=3)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    denominations = models.JSONField(default=dict, blank=True, help_text='{"100": 20, "50": 10}')
    till_session = models.ForeignKey("teller.TillSession", null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="vault_movements")
    teller = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                               related_name="+")
    counterparty = models.CharField(max_length=120, blank=True, help_text="e.g. Central bank cash centre, CIT company")
    counter_gl = models.CharField(max_length=10, blank=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    approval_reference = models.CharField(max_length=15, blank=True)
    journal_reference = models.CharField(max_length=15, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.kind} {self.amount} {self.currency}"

    @property
    def inflow(self) -> bool:
        return self.kind in (self.Kind.RETURN, self.Kind.CASH_IN)


class VaultCount(TimeStampedModel):
    """A physical count of the vault by the custodian, verified by a second person (dual control)."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for second count"
        VERIFIED = "verified", "Verified"
        DISPUTED = "disputed", "Second person disagrees"

    reference = models.CharField(max_length=15, unique=True, default=new_count_ref, editable=False)
    vault = models.ForeignKey(Vault, on_delete=models.PROTECT, related_name="counts")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    counted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    verified_at = models.DateTimeField(null=True, blank=True)
    expected = models.JSONField(default=dict)
    counted = models.JSONField(default=dict)
    variance = models.JSONField(default=dict)
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def has_variance(self) -> bool:
        return any(Decimal(v) != 0 for v in self.variance.values())
