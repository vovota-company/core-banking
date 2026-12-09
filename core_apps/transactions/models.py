import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.accounts.models import BankAccount
from core_apps.common.models import TimeStampedModel


def generate_reference() -> str:
    return "TXN" + uuid.uuid4().hex[:16].upper()


class Transaction(TimeStampedModel):
    class Type(models.TextChoices):
        DEPOSIT = "deposit", "Deposit"
        WITHDRAWAL = "withdrawal", "Withdrawal"
        TRANSFER = "transfer", "Transfer"
        PAYMENT_OUT = "payment_out", "Outgoing payment (SWIFT)"
        PAYMENT_IN = "payment_in", "Incoming payment (SWIFT)"
        LOAN_DISBURSEMENT = "loan_disb", "Loan disbursement"
        LOAN_REPAYMENT = "loan_repay", "Loan repayment"
        FEE = "fee", "Bank charge"
        INTEREST = "interest", "Interest paid to you"
        FX_OUT = "fx_out", "Currency exchange (sold)"
        FX_IN = "fx_in", "Currency exchange (bought)"

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    class Channel(models.TextChoices):
        ONLINE = "online", "Mobile banking"
        TELLER = "teller", "Teller counter"
        SWIFT = "swift", "SWIFT (ISO 20022)"
        BANK = "bank", "Bank (loans, charges, interest)"

    reference = models.CharField(max_length=19, unique=True, default=generate_reference, editable=False)
    transaction_type = models.CharField(max_length=12, choices=Type.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.COMPLETED)
    channel = models.CharField(max_length=10, choices=Channel.choices, default=Channel.ONLINE)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=3)
    # The account that was credited (deposit), debited (withdrawal) or debited (transfer source).
    account = models.ForeignKey(BankAccount, on_delete=models.PROTECT, related_name="transactions")
    # Transfer destination (credited).
    counterparty_account = models.ForeignKey(
        BankAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="incoming_transfers"
    )
    balance_after = models.DecimalField(max_digits=18, decimal_places=2, help_text="Balance of `account` afterwards")
    description = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="transactions_created"
    )
    # Where a counter transaction happened (the teller's branch at posting time), so the customer's
    # mobile history and the audit trail can show it even if the teller later moves branch.
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["account", "-created_at"]),
            models.Index(fields=["transaction_type", "status"]),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="transaction_amount_positive"),
        ]

    CREDIT_TYPES = ("deposit", "payment_in", "loan_disb", "interest", "fx_in")   # money into `account`
    DEBIT_TYPES = ("withdrawal", "payment_out", "loan_repay", "fee", "fx_out")   # money out of `account`

    def __str__(self) -> str:
        return f"{self.reference} {self.transaction_type} {self.amount} {self.currency}"
