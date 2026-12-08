import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.common.models import TimeStampedModel
from core_apps.transactions.models import Transaction


def generate_audit_ref() -> str:
    return "AUD" + uuid.uuid4().hex[:12].upper()


class TellerAction(TimeStampedModel):
    """Append-only audit trail of everything done in the teller portal.

    Every row has its own `audit_ref`. Money movements also carry the
    `transaction_reference` (TXN...), so a single reference traces
    teller -> customer account -> ledger entry.
    """

    class Action(models.TextChoices):
        LOGIN = "login", "Login"
        LOGOUT = "logout", "Logout"
        LOGIN_FAILED = "login_failed", "Failed login"
        SEARCH = "search", "Account search"
        VIEW_ACCOUNT = "view_account", "View account"
        STATEMENT = "statement", "Statement printed"
        CASH_DEPOSIT = "cash_deposit", "Cash deposit"
        CASH_WITHDRAWAL = "cash_withdrawal", "Cash withdrawal"
        TRANSFER = "transfer", "Transfer"
        APPROVAL_REQUESTED = "approval_requested", "Approval requested"
        TILL_OPEN = "till_open", "Till opened"
        TILL_CLOSE = "till_close", "Till closed"

    audit_ref = models.CharField(max_length=15, unique=True, default=generate_audit_ref, editable=False)
    teller = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="teller_actions"
    )
    teller_email = models.CharField(max_length=254, blank=True, help_text="Snapshot at the time of the action")
    action = models.CharField(max_length=20, choices=Action.choices, db_index=True)
    success = models.BooleanField(default=True)
    failure_reason = models.CharField(max_length=255, blank=True)

    account = models.ForeignKey(BankAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="teller_actions")
    account_number = models.CharField(max_length=10, blank=True, db_index=True)
    counterparty_account_number = models.CharField(max_length=10, blank=True)
    transaction = models.ForeignKey(Transaction, null=True, blank=True, on_delete=models.PROTECT, related_name="teller_actions")
    transaction_reference = models.CharField(max_length=19, blank=True, db_index=True)

    amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    customer_id_ref = models.CharField(max_length=60, blank=True, help_text="ID document number shown by the customer")
    narration = models.CharField(max_length=255, blank=True)
    detail = models.CharField(max_length=255, blank=True)

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["teller", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.audit_ref} {self.action} by {self.teller_email}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Audit records are append-only and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Audit records cannot be deleted.")


def generate_till_ref() -> str:
    return "TIL" + uuid.uuid4().hex[:12].upper()


class TillSession(TimeStampedModel):
    """A teller's cash session (FRS 8.1): opening float, cash count at close, variance per currency."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    reference = models.CharField(max_length=15, unique=True, default=generate_till_ref, editable=False)
    teller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="till_sessions")
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.OPEN, db_index=True)
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    opening_float = models.JSONField(default=dict)   # {"USD": "1000.00"}
    expected_cash = models.JSONField(default=dict, blank=True)
    counted_cash = models.JSONField(default=dict, blank=True)
    variance = models.JSONField(default=dict, blank=True)   # counted - expected, per currency
    close_note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        constraints = [
            models.UniqueConstraint(fields=["teller"], condition=Q(status="open"), name="one_open_till_per_teller"),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.teller_id} {self.status}"

    @property
    def has_variance(self) -> bool:
        return any(Decimal(v) != 0 for v in self.variance.values())
