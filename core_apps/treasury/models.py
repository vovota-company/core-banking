"""Exchange rates, customer currency conversions, interbank FX deals and the bank's open currency positions.

Rates are quoted as units of the base currency (BANK_BASE_CURRENCY, e.g. BIF) for one unit of the currency.
Ledger: 1600 currency position (in each currency), 1601 position equivalent (in the base currency),
4030 FX trading income, 4031 FX revaluation result.
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_deal_ref() -> str:
    return "FX" + uuid.uuid4().hex[:12].upper()


class FxRate(TimeStampedModel):
    """One published rate. The latest row per currency is the rate in force."""

    currency = models.CharField(max_length=3, db_index=True)
    mid = models.DecimalField(max_digits=18, decimal_places=6)
    buy = models.DecimalField(max_digits=18, decimal_places=6, help_text="The bank buys the currency at this rate")
    sell = models.DecimalField(max_digits=18, decimal_places=6, help_text="The bank sells the currency at this rate")
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    in_force = models.BooleanField(default=True, help_text="False while a large move waits for approval")

    class Meta:
        ordering = ["currency", "-created_at"]

    def __str__(self) -> str:
        return f"{self.currency} mid {self.mid} buy {self.buy} sell {self.sell}"


class FxDeal(TimeStampedModel):
    class Kind(models.TextChoices):
        CUSTOMER = "customer", "Customer conversion"
        INTERBANK = "interbank", "Interbank deal"

    class Status(models.TextChoices):
        PENDING_APPROVAL = "pending", "Waiting for approval"
        DONE = "done", "Done"
        REJECTED = "rejected", "Rejected"

    reference = models.CharField(max_length=15, unique=True, default=new_deal_ref, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=8, choices=Status.choices)
    sell_currency = models.CharField(max_length=3, help_text="What the bank receives (customer / counterparty sells)")
    sell_amount = models.DecimalField(max_digits=18, decimal_places=2)
    buy_currency = models.CharField(max_length=3, help_text="What the bank pays out")
    buy_amount = models.DecimalField(max_digits=18, decimal_places=2)
    rate_text = models.CharField(max_length=120, help_text="Rates applied, for the record")
    base_value_in = models.DecimalField(max_digits=20, decimal_places=2)
    base_value_out = models.DecimalField(max_digits=20, decimal_places=2)
    from_account = models.ForeignKey("accounts.BankAccount", null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+")
    to_account = models.ForeignKey("accounts.BankAccount", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    counterparty_bic = models.CharField(max_length=11, blank=True)
    receive_nostro = models.ForeignKey("payments.CorrespondentAccount", null=True, blank=True,
                                       on_delete=models.PROTECT, related_name="+")
    pay_nostro = models.ForeignKey("payments.CorrespondentAccount", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    value_date = models.DateField(null=True, blank=True)
    channel = models.CharField(max_length=10, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approval_reference = models.CharField(max_length=15, blank=True)
    transactions = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.sell_amount} {self.sell_currency} -> {self.buy_amount} {self.buy_currency}"

    @property
    def margin(self) -> Decimal:
        return self.base_value_in - self.base_value_out


class FxPosition(models.Model):
    """The bank's open position in one currency (positive = long) and its cost in the base currency."""

    currency = models.CharField(max_length=3, unique=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    base_cost = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.currency} {self.amount}"
