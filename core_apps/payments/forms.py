from decimal import Decimal

from django import forms
from django.conf import settings

from core_apps.accounts.models import BankAccount

from . import iso20022 as iso


def _swift_text(value: str, label: str) -> str:
    value = " ".join((value or "").split())
    if not iso.SWIFT_TEXT_RE.match(value):
        raise forms.ValidationError(f"{label} may only use letters, digits, spaces and / - ? : ( ) . , ' + "
                                    "(the SWIFT character set).")
    return value


def _bic(value: str) -> str:
    value = (value or "").strip().upper()
    if value and not iso.is_bic(value):
        raise forms.ValidationError("Enter a valid BIC (8 or 11 characters, e.g. DEUTDEFF or DEUTDEFF500).")
    return value


class OutgoingPaymentForm(forms.Form):
    account_number = forms.CharField(max_length=10, label="Debit account (customer)",
                                     help_text="10-digit account number of the paying customer.")
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"),
                                help_text="In the currency of the debit account.")
    creditor_name = forms.CharField(max_length=140, label="Beneficiary name")
    creditor_account = forms.CharField(max_length=34, label="Beneficiary account or IBAN")
    creditor_bic = forms.CharField(max_length=11, label="Beneficiary bank BIC")
    creditor_country = forms.CharField(max_length=2, label="Beneficiary country (ISO code, e.g. KE)")
    creditor_address = forms.CharField(max_length=210, required=False, label="Beneficiary address",
                                       widget=forms.Textarea(attrs={"rows": 3}), help_text="Up to 3 lines.")
    correspondent_bic = forms.CharField(max_length=11, required=False, label="Send through correspondent (BIC)",
                                        help_text="Optional: the bank holding our nostro account, if the beneficiary "
                                                  "bank is not reached directly.")
    charge_bearer = forms.ChoiceField(choices=[(k, v) for k, v in iso.CHARGE_BEARERS.items() if k != "SLEV"],
                                      label="Charges")
    remittance_info = forms.CharField(max_length=140, required=False, label="Message to beneficiary")
    end_to_end_id = forms.CharField(max_length=35, required=False, label="Customer reference (end-to-end ID)")
    purpose = forms.CharField(max_length=4, required=False, label="Purpose code (optional, e.g. SALA, SUPP)")
    customer_instruction_ref = forms.CharField(
        max_length=60, label="Signed payment order reference",
        help_text="Reference of the customer's signed instruction kept on file.")
    confirm_identity = forms.BooleanField(label="I checked the customer's signed instruction and signature")

    def clean_account_number(self):
        number = self.cleaned_data["account_number"].strip()
        account = BankAccount.objects.select_related("customer").filter(account_number=number).first()
        if account is None:
            raise forms.ValidationError("No account with this number.")
        self.account = account
        return number

    def clean_creditor_name(self):
        return _swift_text(self.cleaned_data["creditor_name"], "Beneficiary name")

    def clean_creditor_address(self):
        lines = [_swift_text(l, "Address") for l in self.cleaned_data["creditor_address"].splitlines() if l.strip()]
        if len(lines) > 3 or any(len(l) > 70 for l in lines):
            raise forms.ValidationError("Use at most 3 lines of at most 70 characters.")
        return "\n".join(lines)

    def clean_remittance_info(self):
        return _swift_text(self.cleaned_data["remittance_info"], "Message to beneficiary")

    def clean_end_to_end_id(self):
        return _swift_text(self.cleaned_data["end_to_end_id"], "Customer reference").replace(" ", "")

    def clean_creditor_account(self):
        value = self.cleaned_data["creditor_account"].strip().replace(" ", "").upper()
        if iso.IBAN_RE.match(value) and not iso.is_iban(value):
            raise forms.ValidationError("This IBAN's check digits are wrong.")
        return _swift_text(value, "Beneficiary account")

    def clean_creditor_bic(self):
        bic = _bic(self.cleaned_data["creditor_bic"])
        if bic[:8] == settings.BANK_BIC[:8]:
            raise forms.ValidationError("This is our own BIC: use an internal transfer instead.")
        return bic

    def clean_correspondent_bic(self):
        return _bic(self.cleaned_data["correspondent_bic"])

    def clean_creditor_country(self):
        value = self.cleaned_data["creditor_country"].strip().upper()
        if not (len(value) == 2 and value.isalpha()):
            raise forms.ValidationError("Use the two-letter ISO country code.")
        return value

    def clean_purpose(self):
        value = self.cleaned_data["purpose"].strip().upper()
        if value and not (len(value) == 4 and value.isalpha()):
            raise forms.ValidationError("A purpose code has 4 letters.")
        return value


class XmlUploadForm(forms.Form):
    file = forms.FileField(label="pacs.008 XML file")

    def clean_file(self):
        f = self.cleaned_data["file"]
        if f.size > settings.PACS008_UPLOAD_MAX_BYTES:
            raise forms.ValidationError("The file is larger than 1 MB.")
        self.data_bytes = f.read()
        return f


class CreditForm(forms.Form):
    account_number = forms.CharField(max_length=10, label="Credit account")
    confirm_name = forms.BooleanField(label="I checked that the beneficiary name matches the account holder")

    def clean_account_number(self):
        number = self.cleaned_data["account_number"].strip()
        account = BankAccount.objects.select_related("customer").filter(account_number=number).first()
        if account is None:
            raise forms.ValidationError("No account with this number.")
        self.account = account
        return number


class TransmittedForm(forms.Form):
    swift_ack_ref = forms.CharField(max_length=60, label="SWIFT interface reference / ACK")


class DeclineForm(forms.Form):
    reason_code = forms.ChoiceField(label="Reason (ISO code)")
    reason_text = forms.CharField(max_length=105, required=False, label="Details for the sending bank")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .iso20022 import pacs002

        codes = ["AC01", "AC03", "AC04", "AC06", "AG01", "AM09", "BE01", "CURR", "DUPL", "FRAD", "LEGL", "RR04", "NARR"]
        self.fields["reason_code"].choices = [(c, f"{c} – {pacs002.REASONS[c]}") for c in codes]

    def clean_reason_text(self):
        return _swift_text(self.cleaned_data["reason_text"], "Details")


class _ReasonForm(forms.Form):
    """Reason code + free text, both checked against what SWIFT accepts."""

    CODES: dict = {}
    reason_code = forms.ChoiceField(label="Reason (ISO code)")
    reason_text = forms.CharField(max_length=105, required=False, label="Details for the other bank")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason_code"].choices = [(c, f"{c} – {label}") for c, label in self.codes().items()]

    def codes(self):
        return self.CODES

    def clean_reason_text(self):
        return _swift_text(self.cleaned_data["reason_text"], "Details")


class ReturnForm(_ReasonForm):
    def codes(self):
        from .iso20022 import pacs002

        return {c: pacs002.REASONS[c] for c in ["AC01", "AC03", "AC04", "AC06", "BE01", "AM09", "CURR", "DUPL",
                                                 "FOCR", "FRAD", "CUST", "LEGL", "RR04", "UPAY", "NARR"]}


class RecallForm(_ReasonForm):
    def codes(self):
        from .iso20022 import cancellation

        return cancellation.CANCELLATION_REASONS


class RefuseRecallForm(_ReasonForm):
    def codes(self):
        from .iso20022 import cancellation

        return cancellation.REFUSAL_REASONS
