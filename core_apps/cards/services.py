import secrets
from datetime import date

from django.conf import settings
from django.contrib.auth.hashers import make_password
from rest_framework.exceptions import ValidationError

from core_apps.accounts.models import BankAccount

from .models import Card, pan_fingerprint

DIGITS = "0123456789"
CARD_VALIDITY_YEARS = 4


def luhn_check_digit(partial: str) -> str:
    total = 0
    for index, char in enumerate(reversed(partial)):
        digit = int(char)
        if index % 2 == 0:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return str((10 - total % 10) % 10)


def is_luhn_valid(number: str) -> bool:
    return luhn_check_digit(number[:-1]) == number[-1]


def generate_card_number() -> str:
    while True:
        partial = "4" + "".join(secrets.choice(DIGITS) for _ in range(14))
        number = partial + luhn_check_digit(partial)
        if not Card.objects.filter(pan_hash=pan_fingerprint(number)).exists():
            return number


def issue_card(*, account: BankAccount, card_type: str, daily_limit=None) -> tuple[Card, str, str]:
    """Create a card. Returns (card, full number, CVV): both are shown to the customer once and never stored."""
    if not account.is_active:
        raise ValidationError({"account": "Cards can only be issued for active accounts."})
    existing = Card.objects.filter(account=account).exclude(status=Card.Status.BLOCKED).count()
    if existing >= settings.MAX_CARDS_PER_ACCOUNT:
        raise ValidationError({"account": f"Maximum of {settings.MAX_CARDS_PER_ACCOUNT} cards per account."})

    cvv = "".join(secrets.choice(DIGITS) for _ in range(3))
    number = generate_card_number()
    today = date.today()
    card = Card.objects.create(
        account=account,
        card_type=card_type,
        pan_hash=pan_fingerprint(number),
        last4=number[-4:],
        cvv_hash=make_password(cvv),
        cardholder_name=(account.customer.full_name or account.customer.email).upper()[:120],
        expiry_month=today.month,
        expiry_year=today.year + CARD_VALIDITY_YEARS,
        # virtual cards are usable immediately; physical cards must be activated on receipt
        status=Card.Status.ACTIVE if card_type == Card.CardType.VIRTUAL else Card.Status.INACTIVE,
        daily_limit=daily_limit if daily_limit is not None else settings.DEFAULT_CARD_DAILY_LIMIT,
    )
    return card, number, cvv
