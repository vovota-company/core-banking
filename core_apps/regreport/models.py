"""Regulatory returns: generated from the ledger and the sub-ledgers, approved by a second person, then frozen and
marked as submitted with the regulator's acknowledgement."""

import uuid

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_report_ref() -> str:
    return "REG" + uuid.uuid4().hex[:10].upper()


class RegulatoryReport(TimeStampedModel):
    class Kind(models.TextChoices):
        BALANCE_SHEET = "balance_sheet", "Statement of financial position"
        INCOME_STATEMENT = "income_statement", "Income statement"
        PRUDENTIAL = "prudential", "Prudential ratios (capital, liquidity, large exposures, FX position)"
        LOAN_CLASSIFICATION = "loan_classification", "Loan classification and provisioning"
        DEPOSITS = "deposits", "Deposit structure and concentration"
        CASH_TRANSACTIONS = "cash_transactions", "Large cash transactions (FIU)"
        SUSPICIOUS = "suspicious", "Suspicious transaction reports filed (FIU)"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved, to submit"
        SUBMITTED = "submitted", "Submitted"
        REJECTED = "rejected", "Rejected"

    reference = models.CharField(max_length=14, unique=True, default=new_report_ref, editable=False)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    period_start = models.DateField()
    period_end = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    data = models.JSONField(default=dict)
    base_currency = models.CharField(max_length=3)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_reference = models.CharField(max_length=15, blank=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+")
    submitted_at = models.DateTimeField(null=True, blank=True)
    submission_reference = models.CharField(max_length=60, blank=True, help_text="Regulator's acknowledgement")
    rejection_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-period_end", "kind", "-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.get_kind_display()} {self.period_start}..{self.period_end}"

    @property
    def is_fiu(self) -> bool:
        return self.kind in FIU_KINDS

    @property
    def frozen(self) -> bool:
        return self.status in (self.Status.PENDING, self.Status.APPROVED, self.Status.SUBMITTED)


FIU_KINDS = (RegulatoryReport.Kind.CASH_TRANSACTIONS, RegulatoryReport.Kind.SUSPICIOUS)
