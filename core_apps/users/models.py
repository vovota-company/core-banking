from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.core.validators import RegexValidator
from django.db import models

from core_apps.common.models import TimeStampedModel

from .managers import UserManager

phone_validator = RegexValidator(
    regex=r"^\+?[0-9]{7,15}$",
    message="Enter a valid phone number (7-15 digits, optional leading +).",
)


class Branch(TimeStampedModel):
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=80)
    address = models.CharField(max_length=200, blank=True)
    is_head_office = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "branches"

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class User(AbstractBaseUser, PermissionsMixin, TimeStampedModel):
    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer (mobile banking)"
        TELLER = "teller", "Teller"
        HEAD_TELLER = "head_teller", "Head Teller (vault custodian)"
        CUSTOMER_SERVICE = "customer_service", "Customer Service Officer"
        KYC_ANALYST = "kyc_analyst", "KYC Analyst"
        COMPLIANCE_OFFICER = "compliance_officer", "Compliance Officer"
        MLRO = "mlro", "MLRO"
        BRANCH_MANAGER = "branch_manager", "Branch Manager"
        HEAD_OPERATIONS = "head_operations", "Head of Operations"
        PAYMENTS_OFFICER = "payments_officer", "Payments Officer"
        TREASURY_DEALER = "treasury_dealer", "Treasury Dealer"
        CREDIT_OFFICER = "credit_officer", "Credit Officer"
        CREDIT_MANAGER = "credit_manager", "Credit Manager"
        FINANCE_OFFICER = "finance_officer", "Finance Officer"
        CFO = "cfo", "Chief Financial Officer"
        RISK_OFFICER = "risk_officer", "Risk Officer"
        INTERNAL_AUDITOR = "internal_auditor", "Internal Auditor"
        CEO = "ceo", "Chief Executive Officer"
        SYSTEM_ADMIN = "system_admin", "System Administrator"
        SECURITY_ADMIN = "security_admin", "Security Administrator / CISO"

    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60)
    phone_number = models.CharField(max_length=16, blank=True, validators=[phone_validator])
    country = models.CharField(max_length=2, blank=True, help_text="ISO 3166-1 alpha-2 code")
    date_of_birth = models.DateField(null=True, blank=True)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)
    branch = models.ForeignKey("users.Branch", null=True, blank=True, on_delete=models.PROTECT, related_name="staff")
    must_change_password = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_email_verified = models.BooleanField(default=False)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.email

    @property
    def is_staff_member(self) -> bool:
        return self.role != self.Role.CUSTOMER

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


class OneTimePassword(TimeStampedModel):
    class Purpose(models.TextChoices):
        EMAIL_VERIFICATION = "email_verification", "Email verification"
        PASSWORD_RESET = "password_reset", "Password reset"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="otps")
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "purpose", "is_used"])]

    def __str__(self) -> str:
        return f"OTP({self.user_id}, {self.purpose})"
