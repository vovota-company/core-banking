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
    settlement = forms.ChoiceField(label="How it settles", initial="INDA", choices=[
        ("INDA", "Serial: the message goes through our correspondent (or straight to the beneficiary bank)"),
        ("COVE", "Cover: pacs.008 straight to the beneficiary bank, pacs.009 cover to our correspondent")])
    nostro = forms.ModelChoiceField(queryset=None, required=False, label="Our nostro account (correspondent)",
                                    help_text="Required for a cover payment. Leave empty to pay the beneficiary bank "
                                              "directly.")
    signed_by = forms.CharField(max_length=40, required=False, label="Signed by (mandate codes)",
                                help_text="For accounts with a signing mandate: codes of the signatories on the "
                                          "order, e.g. S1,S3.")
    confirm_identity = forms.BooleanField(label="I checked the customer's signed instruction and signature")
    confirm_not_duplicate = forms.BooleanField(required=False, label="I confirm this is not a duplicate",
                                               help_text="Only needed when the system warns of a possible duplicate.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import CorrespondentAccount

        self.fields["nostro"].queryset = CorrespondentAccount.objects.filter(
            kind=CorrespondentAccount.Kind.NOSTRO, is_active=True)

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

    def clean(self):
        cleaned = super().clean()
        nostro, account = cleaned.get("nostro"), getattr(self, "account", None)
        if cleaned.get("settlement") == "COVE" and not nostro:
            self.add_error("nostro", "A cover payment needs the nostro account that sends the cover.")
        if nostro and account and nostro.currency != account.currency:
            self.add_error("nostro", f"This nostro is in {nostro.currency}; the account is in {account.currency}.")
        if nostro and cleaned.get("correspondent_bic") and cleaned["correspondent_bic"][:8] != nostro.bic[:8]:
            self.add_error("correspondent_bic", "Leave this empty when you choose a nostro account.")
        return cleaned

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



def _gl_choices():
    from core_apps.ledger.models import ChartAccount
    from core_apps.ledger.services import DEPOSITS, ensure_default_chart

    ensure_default_chart()
    return [(a.code, f"{a.code} {a.name}") for a in ChartAccount.objects.filter(is_active=True).exclude(code=DEPOSITS)]


class BankTransferForm(forms.Form):
    nostro = forms.ModelChoiceField(queryset=None, label="Pay from our nostro account")
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"),
                                help_text="In the currency of the nostro account.")
    creditor_bic = forms.CharField(max_length=11, label="Bank to pay (BIC)")
    creditor_account = forms.CharField(max_length=34, required=False, label="Their account to credit (optional)")
    gl_account = forms.ChoiceField(label="GL account to debit", help_text="What this payment is for in our books, "
                                                                          "e.g. 1020 settlement or another nostro.")
    remittance_info = forms.CharField(max_length=140, required=False, label="Details for the receiving bank")
    document_ref = forms.CharField(max_length=60, label="Supporting document (deal ticket, memo)")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import CorrespondentAccount

        self.fields["nostro"].queryset = CorrespondentAccount.objects.filter(
            kind=CorrespondentAccount.Kind.NOSTRO, is_active=True)
        self.fields["gl_account"].choices = _gl_choices()

    def clean_creditor_bic(self):
        bic = _bic(self.cleaned_data["creditor_bic"])
        if not bic:
            raise forms.ValidationError("Enter the BIC of the bank to pay.")
        return bic

    def clean_remittance_info(self):
        return _swift_text(self.cleaned_data["remittance_info"], "Details")


class BookingForm(forms.Form):
    gl_account = forms.ChoiceField(label="GL account to credit")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["gl_account"].choices = _gl_choices()


class CorrespondentForm(forms.ModelForm):
    class Meta:
        from .models import CorrespondentAccount

        model = CorrespondentAccount
        fields = ["kind", "bic", "bank_name", "currency", "account_number", "gl_code"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from core_apps.accounts.models import BankAccount

        self.fields["currency"] = forms.ChoiceField(choices=BankAccount.Currency.choices)
        self.fields["gl_code"] = forms.ChoiceField(choices=_gl_choices(), label="Mirrored by GL account")

    def clean_bic(self):
        bic = _bic(self.cleaned_data["bic"])
        if not bic:
            raise forms.ValidationError("Enter the bank's BIC.")
        return bic



class SanctionsEntryForm(forms.Form):
    name = forms.CharField(max_length=200)
    aliases = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), help_text="Separate with ;")
    country = forms.CharField(max_length=2, required=False)
    source = forms.CharField(max_length=60, initial="UN Security Council")
    list_ref = forms.CharField(max_length=60, required=False, label="Reference on the list")


class SanctionsImportForm(forms.Form):
    file = forms.FileField(label="CSV file", help_text="Columns: name, aliases (separated by ;), country, source, "
                                                         "reference. First row is the header.")
    replace_source = forms.BooleanField(required=False, label="Deactivate the existing entries of the sources in "
                                                              "this file first (full list refresh)")


class NoticeToReceiveForm(forms.Form):
    nostro = forms.ModelChoiceField(queryset=None, label="Money will arrive on our nostro")
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    value_date = forms.DateField(label="Expected value date", widget=forms.DateInput(attrs={"type": "date"}))
    debtor_agent_bic = forms.CharField(max_length=11, label="Bank sending the money (BIC)")
    uetr = forms.CharField(max_length=36, required=False, label="UETR of the payment, if known")
    info = forms.CharField(max_length=140, required=False, label="Details (e.g. deal reference)")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import CorrespondentAccount

        self.fields["nostro"].queryset = CorrespondentAccount.objects.filter(
            kind=CorrespondentAccount.Kind.NOSTRO, is_active=True)

    def clean_info(self):
        return _swift_text(self.cleaned_data["info"], "Details")


class VostroStatementForm(forms.Form):
    vostro = forms.ModelChoiceField(queryset=None, label="Vostro account")
    from_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    to_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import CorrespondentAccount

        self.fields["vostro"].queryset = CorrespondentAccount.objects.filter(kind=CorrespondentAccount.Kind.VOSTRO)

    def clean(self):
        data = super().clean()
        if data.get("from_date") and data.get("to_date") and data["from_date"] > data["to_date"]:
            raise forms.ValidationError("The period starts after it ends.")
        return data
