import secrets
import uuid
from datetime import date

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Lower

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "KYC" + uuid.uuid4().hex[:12].upper()


def new_cif() -> str:
    return "CIF" + "".join(secrets.choice("0123456789") for _ in range(9))


def kyc_upload_path(instance, filename: str) -> str:
    """Random, non-guessable name; the original filename (which may hold personal data) is dropped."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "bin").lower()[:5]
    return f"kyc/{uuid.uuid4().hex}.{ext}"


class Customer(TimeStampedModel):
    """The bank's customer record (CIF), created by a banker at the branch.

    It is *not* a login. Mobile banking logins are `users.User` rows with role=customer; a banker links a
    mobile login to a bank account, and only when the login's email equals `Customer.email` captured here.
    """

    class Kind(models.TextChoices):
        INDIVIDUAL = "individual", "Individual"
        COMPANY = "company", "Company / organisation"

    cif_number = models.CharField(max_length=12, unique=True, default=new_cif, editable=False)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.INDIVIDUAL)
    company_name = models.CharField(max_length=140, blank=True, help_text="Registered name (companies)")
    registration_number = models.CharField(max_length=60, blank=True, help_text="Trade register number (companies)")
    tax_id = models.CharField(max_length=40, blank=True, help_text="Tax identification number (NIF)")
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    email = models.EmailField(help_text="Captured at onboarding; a mobile login must use exactly this address.")
    phone_number = models.CharField(max_length=16, blank=True, validators=[
        RegexValidator(r"^\+?[0-9]{7,15}$", "Enter a valid phone number (7-15 digits, optional leading +).")])
    country = models.CharField(max_length=2, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")

    class Meta:
        ordering = ["last_name", "first_name"]
        constraints = [models.UniqueConstraint(Lower("email"), name="customer_email_unique_ci")]

    def __str__(self) -> str:
        return f"{self.cif_number} {self.full_name}"

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    @property
    def full_name(self) -> str:
        if self.kind == self.Kind.COMPANY and self.company_name:
            return self.company_name
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def is_company(self) -> bool:
        return self.kind == self.Kind.COMPANY

    @property
    def latest_kyc(self):
        return self.kyc_cases.order_by("-created_at").first()


class KYCCase(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING_REVIEW = "pending_review", "Pending analyst review"
        INFO_REQUESTED = "info_requested", "More information requested"
        PENDING_APPROVAL = "pending_approval", "Pending compliance approval"
        VERIFIED = "verified", "Verified"
        REJECTED = "rejected", "Rejected"

    class IdType(models.TextChoices):
        NATIONAL_ID = "national_id", "National ID card"
        PASSPORT = "passport", "Passport"
        DRIVING = "driving_licence", "Driving licence"
        OTHER = "other", "Other approved document"

    class Screening(models.TextChoices):
        NOT_SCREENED = "not_screened", "Not screened"
        CLEAR = "clear", "No match"
        POTENTIAL = "potential_match", "Potential match"
        CONFIRMED = "confirmed_match", "Confirmed match"

    class Risk(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    reference = models.CharField(max_length=15, unique=True, default=new_ref, editable=False)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="kyc_cases")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_REVIEW, db_index=True)

    # captured by Customer Service (maker)
    id_type = models.CharField(max_length=20, choices=IdType.choices)
    id_number = models.CharField(max_length=60, db_index=True)
    id_issuer = models.CharField(max_length=80, blank=True)
    id_expiry = models.DateField(null=True, blank=True)
    address = models.CharField(max_length=255)
    occupation = models.CharField(max_length=100)
    source_of_funds = models.CharField(max_length=200)
    source_of_wealth = models.CharField(max_length=200, blank=True)
    expected_activity = models.CharField(max_length=255, help_text="Expected account activity / purpose")
    # KYC evidence uploaded by the banker. Stored outside any public URL; served only through an
    # audited, permission-checked staff view (customers:kyc_document).
    id_document_image = models.ImageField(upload_to=kyc_upload_path, blank=True,
                                          help_text="Photo or scan of the national ID card or passport")
    signature_image = models.ImageField(upload_to=kyc_upload_path, blank=True,
                                        help_text="Specimen signature, used by tellers to verify withdrawals")
    captured_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    duplicate_of = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    # analyst review
    documents_verified = models.BooleanField(default=False)
    screening_result = models.CharField(max_length=20, choices=Screening.choices, default=Screening.NOT_SCREENED)
    screening_notes = models.CharField(max_length=500, blank=True)
    is_pep = models.BooleanField(default=False)
    risk_rating = models.CharField(max_length=10, choices=Risk.choices, blank=True)
    edd_completed = models.BooleanField(default=False)
    duplicate_reviewed = models.BooleanField(default=False)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.CharField(max_length=500, blank=True)

    # final decision
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=500, blank=True)
    next_review_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.reference} {self.status}"

    @property
    def is_valid(self) -> bool:
        return (self.status == self.Status.VERIFIED and self.next_review_date is not None
                and self.next_review_date >= date.today())

    @property
    def has_documents(self) -> bool:
        return bool(self.id_document_image) and bool(self.signature_image)

    @property
    def needs_edd(self) -> bool:
        return self.risk_rating == self.Risk.HIGH or self.is_pep
