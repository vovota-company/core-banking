import hashlib
import hmac

from django.conf import settings
from django.db import models

from core_apps.accounts.models import BankAccount
from core_apps.common.models import TimeStampedModel


def pan_fingerprint(number: str) -> str:
    """Keyed hash of a card number. The full number (PAN) is never stored (PCI DSS 3.4)."""
    key = (getattr(settings, "CARD_PAN_HASH_KEY", "") or settings.SECRET_KEY).encode()
    return hmac.new(key, number.encode(), hashlib.sha256).hexdigest()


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
    pan_hash = models.CharField(max_length=64, unique=True, editable=False)
    last4 = models.CharField(max_length=4, editable=False)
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
    def masked_number(self) -> str:
        return f"**** **** **** {self.last4}"
