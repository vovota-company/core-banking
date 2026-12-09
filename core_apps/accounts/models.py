import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q

from core_apps.common.models import TimeStampedModel


def generate_account_number() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(10))


class BankAccount(TimeStampedModel):
    class AccountType(models.TextChoices):
        SAVINGS = "savings", "Savings"
        CURRENT = "current", "Current"

    class Currency(models.TextChoices):
        BIF = "BIF", "Burundian Franc"
        USD = "USD", "US Dollar"
        EUR = "EUR", "Euro"
        GBP = "GBP", "British Pound"
        BDT = "BDT", "Bangladeshi Taka"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        FROZEN = "frozen", "Frozen"
        CLOSED = "closed", "Closed"

    customer = models.ForeignKey("customers.Customer", on_delete=models.PROTECT, related_name="accounts",
                                 help_text="The legal account holder (CIF)")
    # Mobile banking: at most ONE login per account (a FK on the account makes a second owner impossible).
    # Set only by a banker, and only to a login whose email equals customer.email. See accounts/services.py.
    mobile_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="mobile_accounts")
    mobile_linked_at = models.DateTimeField(null=True, blank=True)
    mobile_linked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                         related_name="+")
    name = models.CharField(max_length=80, blank=True)
    account_number = models.CharField(max_length=10, unique=True, editable=False)
    account_type = models.CharField(max_length=10, choices=AccountType.choices, default=AccountType.SAVINGS)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.USD)
    balance = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(balance__gte=0), name="account_balance_non_negative"),
        ]

    def __str__(self) -> str:
        return f"{self.account_number} ({self.currency})"

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE

    def save(self, *args, **kwargs):
        if not self.account_number:
            number = generate_account_number()
            while BankAccount.objects.filter(account_number=number).exists():
                number = generate_account_number()
            self.account_number = number
        super().save(*args, **kwargs)
