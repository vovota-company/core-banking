from decimal import Decimal, InvalidOperation

from django import forms

from core_apps.accounts.models import BankAccount

from .models import ChartAccount

LINES = 6


class ManualJournalForm(forms.Form):
    description = forms.CharField(max_length=200)
    currency = forms.ChoiceField(choices=BankAccount.Currency.choices)
    document_ref = forms.CharField(max_length=100, label="Supporting document reference",
                                   help_text="Required: voucher, memo or approval document number.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        accounts = [("", "—")] + [(a.code, f"{a.code} {a.name}") for a in ChartAccount.objects.filter(is_active=True)]
        for i in range(LINES):
            self.fields[f"account_{i}"] = forms.ChoiceField(choices=accounts, required=False, label=f"Account {i + 1}")
            self.fields[f"debit_{i}"] = forms.CharField(required=False, label="Debit")
            self.fields[f"credit_{i}"] = forms.CharField(required=False, label="Credit")
            self.fields[f"memo_{i}"] = forms.CharField(required=False, max_length=120, label="Memo")

    def line_rows(self):
        return [{"account": self[f"account_{i}"], "debit": self[f"debit_{i}"], "credit": self[f"credit_{i}"],
                 "memo": self[f"memo_{i}"]} for i in range(LINES)]

    def clean(self):
        cleaned = super().clean()
        lines, total_d, total_c = [], Decimal("0"), Decimal("0")
        for i in range(LINES):
            code = cleaned.get(f"account_{i}")
            raw_d, raw_c = (cleaned.get(f"debit_{i}") or "").strip(), (cleaned.get(f"credit_{i}") or "").strip()
            if not code and not raw_d and not raw_c:
                continue
            try:
                d, c = Decimal(raw_d or "0"), Decimal(raw_c or "0")
            except InvalidOperation:
                raise forms.ValidationError(f"Line {i + 1}: amounts must be numbers.")
            if not code:
                raise forms.ValidationError(f"Line {i + 1}: choose an account.")
            if d < 0 or c < 0 or (d > 0) == (c > 0) or d.as_tuple().exponent < -2 or c.as_tuple().exponent < -2:
                raise forms.ValidationError(
                    f"Line {i + 1}: enter a positive amount (max 2 decimals) on either debit or credit, not both.")
            lines.append({"account": code, "debit": str(d), "credit": str(c), "memo": cleaned.get(f"memo_{i}", "")})
            total_d += d
            total_c += c
        if len(lines) < 2:
            raise forms.ValidationError("A journal needs at least two lines.")
        if total_d != total_c:
            raise forms.ValidationError(f"Journal does not balance: debits {total_d} ≠ credits {total_c}.")
        cleaned["lines"], cleaned["total"] = lines, total_d
        return cleaned


class AsOfForm(forms.Form):
    as_of = forms.DateField(required=False, label="As of date", widget=forms.DateInput(attrs={"type": "date"}))
