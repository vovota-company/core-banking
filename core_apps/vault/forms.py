from decimal import Decimal

from django import forms

from core_apps.accounts.models import BankAccount

CURRENCIES = BankAccount.Currency.choices


def _notes(value: str) -> dict:
    """'100x20, 50x10' -> {'100': 20, '50': 10}"""
    out = {}
    for part in (value or "").replace(";", ",").split(","):
        part = part.strip().lower().replace(" ", "")
        if not part:
            continue
        if "x" not in part:
            raise forms.ValidationError("Write notes as value x quantity, e.g. 100x20, 50x10.")
        note, qty = part.split("x", 1)
        try:
            if Decimal(note) <= 0 or int(qty) < 0:
                raise ValueError
        except (ValueError, ArithmeticError):
            raise forms.ValidationError(f"'{part}' is not value x quantity.")
        out[note] = out.get(note, 0) + int(qty)
    return out


class _MoneyForm(forms.Form):
    currency = forms.ChoiceField(choices=CURRENCIES)
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    denominations = forms.CharField(required=False, label="Notes (optional)",
                                    help_text="e.g. 100x20, 50x10 – must add up to the amount")
    note = forms.CharField(max_length=200, required=False)

    def clean_denominations(self):
        return _notes(self.cleaned_data["denominations"])


class IssueForm(_MoneyForm):
    session = forms.ModelChoiceField(queryset=None, label="Teller's open till")

    def __init__(self, *args, branch=None, **kwargs):
        super().__init__(*args, **kwargs)
        from core_apps.teller.models import TillSession

        self.fields["session"].queryset = TillSession.objects.filter(
            status=TillSession.Status.OPEN, branch=branch).select_related("teller")
        self.fields["session"].label_from_instance = lambda s: f"{s.teller.full_name or s.teller.email} – {s.reference}"
        self.order_fields(["session", "currency", "amount", "denominations", "note"])


class ExternalForm(_MoneyForm):
    direction = forms.ChoiceField(choices=[("cash_in", "Cash coming into the vault"),
                                           ("cash_out", "Cash leaving the vault")])
    counterparty = forms.CharField(max_length=120, label="From / to",
                                   help_text="e.g. Central bank cash centre, Head office vault, cash-in-transit company")
    counter_gl = forms.ChoiceField(label="Other side in the ledger")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core_apps.ledger.models import ChartAccount

        self.fields["counter_gl"].choices = [(a.code, f"{a.code} {a.name}") for a in ChartAccount.objects.filter(
            is_active=True).exclude(code__in=["1010", "1011", "2010"]).order_by("code")]
        self.fields["counter_gl"].initial = "1020"
        self.order_fields(["direction", "counterparty", "currency", "amount", "counter_gl", "denominations", "note"])


class CountForm(forms.Form):
    note = forms.CharField(max_length=300, required=False)

    def __init__(self, *args, currencies=(), **kwargs):
        super().__init__(*args, **kwargs)
        for c in currencies:
            self.fields[f"counted_{c}"] = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0,
                                                             label=f"Counted {c}")
        self.order_fields([f"counted_{c}" for c in currencies] + ["note"])


class ReturnForm(_MoneyForm):
    pass
