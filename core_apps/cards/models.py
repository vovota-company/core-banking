from django.conf import settings
from django.db import models

from core_apps.accounts.models import BankAccount
from core_apps.common.models import TimeStampedModel


class Card(TimeStampedModel):
    class CardType(models.TextChoices):
        VIRTUAL = "virtual", "Virtual"
        PHYSICAL = "physical", "Physical"

    class Status(models.TextChoices):
        INACTIVE = "inactive", "Inactive"
        ACTIVE = "active", "Active"
        BLOCKED = "blocked", "Blocked"

    account = models.ForeignKey(BankAccount, on_delete=models.CASCADE, related_name="cards")
    card_type = models.CharField(max_length=10, choices=CardType.choices)
    card_number = models.CharField(max_length=16, unique=True, editable=False)
    cvv_hash = models.CharField(max_length=128, editable=False)
    cardholder_name = models.CharField(max_length=120)
    expiry_month = models.PositiveSmallIntegerField()
    expiry_year = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.INACTIVE)
    daily_limit = models.DecimalField(
        max_digits=18, decimal_places=2, default=settings.DEFAULT_CARD_DAILY_LIMIT
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.masked_number} ({self.card_type})"

    @property
    def last4(self) -> str:
        return self.card_number[-4:]

    @property
    def masked_number(self) -> str:
        return f"**** **** **** {self.last4}"
