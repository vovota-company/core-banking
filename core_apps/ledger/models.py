import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "JNL" + uuid.uuid4().hex[:12].upper()


class ChartAccount(TimeStampedModel):
    class Category(models.TextChoices):
        ASSET = "asset", "Asset"
        LIABILITY = "liability", "Liability"
        EQUITY = "equity", "Equity"
        INCOME = "income", "Income"
        EXPENSE = "expense", "Expense"

    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)
    category = models.CharField(max_length=10, choices=Category.choices)
    is_active = models.BooleanField(default=True)
    is_system = models.BooleanField(default=False, help_text="Used by automatic posting rules")

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"

    @property
    def normal_side(self) -> str:
        return "D" if self.category in {"asset", "expense"} else "C"


class Journal(TimeStampedModel):
    """A balanced double-entry journal. Immutable once written; corrected only by reversal."""

    class Source(models.TextChoices):
        DEPOSIT = "deposit", "Cash deposit"
        WITHDRAWAL = "withdrawal", "Cash withdrawal"
        TRANSFER = "transfer", "Customer transfer"
        PAYMENT_OUT = "payment_out", "Outgoing SWIFT payment"
        PAYMENT_IN = "payment_in", "Incoming SWIFT payment"
        VAULT = "vault", "Vault cash movement"
        LOAN_DISBURSEMENT = "loan_disb", "Loan disbursement"
        LOAN_REPAYMENT = "loan_repay", "Loan repayment"
        FEE = "fee", "Bank charge"
        INTEREST = "interest", "Interest"
        LOAN = "loan", "Loan accounting (accrual, write-off)"
        FX = "fx", "Foreign exchange"
        MANUAL = "manual", "Manual journal"
        REVERSAL = "reversal", "Reversal"

    reference = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    source = models.CharField(max_length=12, choices=Source.choices)
    source_ref = models.CharField(max_length=40, blank=True, db_index=True, help_text="TXN / APR reference")
    description = models.CharField(max_length=255)
    currency = models.CharField(max_length=3)
    transaction_date = models.DateField()
    value_date = models.DateField()
    posting_date = models.DateField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    reverses = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="reversed_by")
    document_ref = models.CharField(max_length=100, blank=True, help_text="Supporting documentation reference")

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["posting_date"])]

    def __str__(self) -> str:
        return f"{self.reference} {self.currency}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Posted journals cannot be edited. Use a reversal.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Posted journals cannot be deleted. Use a reversal.")


class JournalLine(models.Model):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="lines")
    account = models.ForeignKey(ChartAccount, on_delete=models.PROTECT, related_name="lines")
    debit = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    memo = models.CharField(max_length=120, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0)),
                name="journalline_one_side_positive"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Journal lines are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Journal lines are immutable.")
