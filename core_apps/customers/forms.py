from django import forms
from django.conf import settings

from core_apps.accounts.models import BankAccount

from .models import KYCCase

TEXT = {"maxlength": 255}
ID_TYPES = [(KYCCase.IdType.NATIONAL_ID, "National ID card"), (KYCCase.IdType.PASSPORT, "Passport")]
IMAGE_ACCEPT = {"accept": "image/jpeg,image/png,image/webp"}


def validate_kyc_image(f):
    if f is None:
        return f
    if f.size > settings.KYC_UPLOAD_MAX_BYTES:
        raise forms.ValidationError(f"The file is larger than {settings.KYC_UPLOAD_MAX_BYTES // (1024 * 1024)} MB.")
    fmt = getattr(getattr(f, "image", None), "format", None)
    if fmt and fmt.upper() not in {"JPEG", "PNG", "WEBP"}:
        raise forms.ValidationError("Upload a JPEG, PNG or WebP picture.")
    return f


class KYCDocumentsMixin:
    def clean_id_document_image(self):
        return validate_kyc_image(self.cleaned_data.get("id_document_image"))

    def clean_signature_image(self):
        return validate_kyc_image(self.cleaned_data.get("signature_image"))


class CaptureForm(KYCDocumentsMixin, forms.Form):
    kind = forms.ChoiceField(choices=[("individual", "Individual"), ("company", "Company / organisation")],
                             initial="individual", required=False, label="Customer type")
    company_name = forms.CharField(max_length=140, required=False, label="Company registered name")
    registration_number = forms.CharField(max_length=60, required=False, label="Trade register number")
    tax_id = forms.CharField(max_length=40, required=False, label="Tax ID (NIF)")
    first_name = forms.CharField(max_length=60, help_text="For a company: the legal representative")
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField()
    phone_number = forms.RegexField(r"^\+?[0-9]{7,15}$", required=False, error_messages={
        "invalid": "Use 7-15 digits with an optional leading +."})
    country = forms.CharField(max_length=2, min_length=2, label="Country (ISO 2-letter code)")
    date_of_birth = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    id_type = forms.ChoiceField(choices=ID_TYPES, label="ID document type")
    id_number = forms.CharField(max_length=60, label="ID document number")
    id_issuer = forms.CharField(max_length=80, required=False, label="Issuing authority")
    id_expiry = forms.DateField(required=False, label="ID expiry date", widget=forms.DateInput(attrs={"type": "date"}))
    address = forms.CharField(max_length=255)
    occupation = forms.CharField(max_length=100)
    source_of_funds = forms.CharField(max_length=200)
    source_of_wealth = forms.CharField(max_length=200, required=False)
    expected_activity = forms.CharField(max_length=255, label="Expected account activity / purpose")
    id_document_image = forms.ImageField(label="Picture of the national ID card or passport",
                                         widget=forms.ClearableFileInput(attrs=IMAGE_ACCEPT))
    signature_image = forms.ImageField(label="Customer's specimen signature (picture)",
                                       widget=forms.ClearableFileInput(attrs=IMAGE_ACCEPT))

    def clean_email(self):
        from core_apps.users.models import User

        from .models import Customer

        email = self.cleaned_data["email"].strip().lower()
        if Customer.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("A customer with this email already exists.")
        if User.objects.filter(email__iexact=email).exclude(role=User.Role.CUSTOMER).exists():
            raise forms.ValidationError("This email belongs to a staff member.")
        return email

    def clean_country(self):
        return self.cleaned_data["country"].upper()

    def clean_id_expiry(self):
        from datetime import date

        value = self.cleaned_data.get("id_expiry")
        if value and value < date.today():
            raise forms.ValidationError("The ID document has expired.")
        return value

    def clean(self):
        cleaned = super().clean()
        cleaned["kind"] = cleaned.get("kind") or "individual"
        if cleaned["kind"] == "company":
            for f in ("company_name", "registration_number"):
                if not (cleaned.get(f) or "").strip():
                    self.add_error(f, "Required for a company.")
        return cleaned

    USER_FIELDS = ("kind", "company_name", "registration_number", "tax_id", "first_name", "last_name", "email",
                   "phone_number", "country", "date_of_birth")

    def split(self):
        d = self.cleaned_data
        user_data = {k: d[k] for k in self.USER_FIELDS}
        case_data = {k: v for k, v in d.items() if k not in self.USER_FIELDS}
        return user_data, case_data


class DocumentsForm(KYCDocumentsMixin, forms.Form):
    """Replace KYC pictures when the analyst asked for more information."""

    id_document_image = forms.ImageField(required=False, label="New ID / passport picture",
                                         widget=forms.ClearableFileInput(attrs=IMAGE_ACCEPT))
    signature_image = forms.ImageField(required=False, label="New signature picture",
                                       widget=forms.ClearableFileInput(attrs=IMAGE_ACCEPT))


class MobileLinkForm(forms.Form):
    email = forms.EmailField(label="Email of the customer's mobile banking login",
                             help_text="Must be exactly the email captured when the account was opened.")


class MobileUnlinkForm(forms.Form):
    reason = forms.CharField(max_length=200, label="Reason (e.g. lost phone, customer request)")


class ReviewForm(forms.Form):
    documents_verified = forms.BooleanField(required=False, label="Identity and address documents verified")
    screening_result = forms.ChoiceField(choices=KYCCase.Screening.choices[1:], label="Sanctions / PEP / adverse-media screening")
    screening_notes = forms.CharField(max_length=500, required=False, label="Screening source, list version, match details")
    is_pep = forms.BooleanField(required=False, label="Politically exposed person (PEP)")
    risk_rating = forms.ChoiceField(choices=KYCCase.Risk.choices)
    edd_completed = forms.BooleanField(required=False, label="Enhanced due diligence completed (source of funds / wealth evidence)")
    duplicate_reviewed = forms.BooleanField(required=False, label="I reviewed the possible duplicate customer")
    review_notes = forms.CharField(max_length=500, label="Findings and rationale")

    def __init__(self, *args, case=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.case = case

    def clean(self):
        d = super().clean()
        if self.case is not None and self.case.duplicate_of_id and not d.get("duplicate_reviewed"):
            self.add_error("duplicate_reviewed", "A possible duplicate was detected; confirm you reviewed it.")
        if d.get("documents_verified") and (d.get("risk_rating") == "high" or d.get("is_pep")) \
                and not d.get("edd_completed"):
            self.add_error("edd_completed", "High-risk and PEP customers need enhanced due diligence.")
        return d


class DecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Approve"), ("reject", "Reject")], widget=forms.RadioSelect)
    note = forms.CharField(max_length=500, label="Rationale (required)", widget=forms.Textarea(attrs={"rows": 3}))


class AccountOpenForm(forms.Form):
    account_type = forms.ChoiceField(choices=BankAccount.AccountType.choices)
    currency = forms.ChoiceField(choices=BankAccount.Currency.choices)
    name = forms.CharField(max_length=80, required=False, label="Account nickname (optional)")


class AccountStatusForm(forms.Form):
    to = forms.ChoiceField(choices=[("frozen", "Freeze"), ("active", "Unfreeze / reactivate"), ("closed", "Close")],
                           label="Change status to")
    reason = forms.CharField(max_length=300, label="Reason and authority (e.g. court order, customer request)",
                             widget=forms.Textarea(attrs={"rows": 3}))
