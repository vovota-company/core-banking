from decimal import Decimal

from core_apps.accounts.models import BankAccount

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator

from .models import TellerAction

account_number_validator = RegexValidator(r"^\d{10}$", "Account numbers are exactly 10 digits.")


class CounterForm(forms.Form):
    """Shared fields for every over-the-counter operation."""

    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    narration = forms.CharField(max_length=200, required=False, label="Narration / purpose")
    customer_id_ref = forms.CharField(
        max_length=60, required=False, label="Customer ID document no.",
        help_text="National ID / passport number shown by the customer.",
    )
    id_verified = forms.BooleanField(label="I have verified the customer's identity", error_messages={
        "required": "Identity verification must be confirmed."})
    signed_by = forms.CharField(
        max_length=40, required=False, label="Signed by (mandate codes)",
        help_text="For accounts with a signing mandate: the codes of the signatories on the slip, e.g. S1,S3.")
    form_token = forms.CharField(widget=forms.HiddenInput)

    id_ref_always = True  # subclasses may relax this for small deposits

    def clean(self):
        cleaned = super().clean()
        amount = cleaned.get("amount")
        if amount is not None and not cleaned.get("customer_id_ref", "").strip():
            if self.id_ref_always or amount >= settings.SUSPICIOUS_TRANSACTION_AMOUNT:
                self.add_error(
                    "customer_id_ref",
                    "Required for this operation"
                    + ("." if self.id_ref_always else f" at {settings.SUSPICIOUS_TRANSACTION_AMOUNT} or more."),
                )
        return cleaned


class CashForm(CounterForm):
    account_number = forms.CharField(max_length=10, validators=[account_number_validator])
    field_order = ["account_number", "amount", "narration", "customer_id_ref", "signed_by", "id_verified",
                   "form_token"]

    def __init__(self, *args, kind="deposit", **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        # Withdrawals always need an ID; small deposits do not.
        self.id_ref_always = kind == "withdraw"
        if kind != "withdraw":
            del self.fields["signed_by"]


class TransferForm(CounterForm):
    from_account = forms.CharField(max_length=10, validators=[account_number_validator], label="From account")
    to_account = forms.CharField(max_length=10, validators=[account_number_validator], label="To account")
    field_order = ["from_account", "to_account", "amount", "narration", "customer_id_ref", "signed_by",
                   "id_verified", "form_token"]

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("from_account") and cleaned.get("from_account") == cleaned.get("to_account"):
            self.add_error("to_account", "Source and destination must differ.")
        return cleaned


class JournalFilterForm(forms.Form):
    date_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    action = forms.ChoiceField(required=False, choices=[("", "All actions")] + TellerAction.Action.choices)
    outcome = forms.ChoiceField(required=False, choices=[("", "Any outcome"), ("ok", "Successful"), ("failed", "Failed")])
    reference = forms.CharField(required=False, label="TXN / AUD ref", max_length=19)
    account_number = forms.CharField(required=False, max_length=10)
    teller = forms.CharField(required=False, label="Teller email", max_length=254)


class TillOpenForm(forms.Form):
    """Opening float per currency (FRS 8.1)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for cur, label in BankAccount.Currency.choices:
            self.fields[f"float_{cur}"] = forms.DecimalField(
                required=False, min_value=Decimal("0"), max_digits=18, decimal_places=2, label=f"{cur} opening float")

    def clean(self):
        cleaned = super().clean()
        floats = {k[6:]: str(v) for k, v in cleaned.items() if k.startswith("float_") and v is not None}
        if not floats:
            raise ValidationError("Enter the opening float for at least one currency (0 is allowed).")
        cleaned["opening_float"] = floats
        return cleaned


class TillCloseForm(forms.Form):
    """Physical cash count per currency, with a note if it differs from the system."""

    close_note = forms.CharField(max_length=500, required=False, label="Note (required when there is a difference)")

    def __init__(self, *args, currencies=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.currencies = list(currencies)
        for cur in self.currencies:
            self.fields[f"counted_{cur}"] = forms.DecimalField(
                min_value=Decimal("0"), max_digits=18, decimal_places=2, label=f"Counted {cur} cash")
