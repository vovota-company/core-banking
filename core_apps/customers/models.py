import uuid
from datetime import date

from django.conf import settings
from django.db import models

from core_apps.common.models import TimeStampedModel


def new_ref() -> str:
    return "KYC" + uuid.uuid4().hex[:12].upper()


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
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="kyc_cases")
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
    captured_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    duplicate_of = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")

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
    def needs_edd(self) -> bool:
        return self.risk_rating == self.Risk.HIGH or self.is_pep
