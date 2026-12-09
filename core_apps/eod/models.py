from decimal import Decimal

from django.conf import settings
from django.db import models


class BusinessDay(models.Model):
    """One run of the end-of-day batch for a date. Days are closed in order and never twice."""

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        CLOSED = "closed", "Closed"
        FAILED = "failed", "Failed (nothing kept; fix and run again)"

    date = models.DateField(unique=True)
    status = models.CharField(max_length=8, choices=Status.choices)
    run_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    steps = models.JSONField(default=list, help_text="[{step, result}] in order")
    warnings = models.JSONField(default=list)
    trial_balance = models.JSONField(default=dict, help_text="Totals per currency at close")
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-date"]

    def __str__(self) -> str:
        return f"{self.date} {self.status}"


class InterestAccrual(models.Model):
    """Deposit interest accrued on an account and not yet paid (6 decimals, paid at month end)."""

    account = models.OneToOneField("accounts.BankAccount", on_delete=models.CASCADE, related_name="interest_accrual")
    accrued = models.DecimalField(max_digits=20, decimal_places=6, default=Decimal("0"))
    last_date = models.DateField(null=True, blank=True)


class AccrualBooking(models.Model):
    """How much deposit-interest accrual is already booked in the GL (2020) per currency, in cents."""

    currency = models.CharField(max_length=3, unique=True)
    booked = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal("0"))
