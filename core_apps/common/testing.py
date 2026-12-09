import tempfile

from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from core_apps.users.models import User

TEST_PASSWORD = "Str0ng!Passw0rd#42"


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    MEDIA_ROOT=tempfile.mkdtemp(prefix="marov-test-media-"),
)
class BankingTestCase(APITestCase):
    """Base class: clears the cache (throttles, lockouts) between tests."""

    staff_mfa = False  # MFA tests switch the second sign-in step on

    def setUp(self):
        super().setUp()
        cache.clear()
        mfa_setting = override_settings(STAFF_MFA_REQUIRED=self.staff_mfa)
        mfa_setting.enable()
        self.addCleanup(mfa_setting.disable)

    @staticmethod
    def make_user(email="alice@example.com", **extra) -> User:
        extra.setdefault("first_name", "Alice")
        extra.setdefault("last_name", "Doe")
        extra.setdefault("is_email_verified", True)
        return User.objects.create_user(email=email, password=TEST_PASSWORD, **extra)

    def login_as(self, user: User) -> None:
        self.client.force_authenticate(user=user)


def png_bytes(size=(40, 30)) -> bytes:
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


def kyc_upload(name="doc.png"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(name, png_bytes(), content_type="image/png")


def make_customer(email="alice@example.com", **extra):
    """A bank customer record (CIF), as a banker creates it at onboarding. Not a login."""
    from core_apps.customers.models import Customer

    extra.setdefault("first_name", "Alice")
    extra.setdefault("last_name", "Doe")
    return Customer.objects.create(email=email, **extra)


def open_account(holder, **fields):
    """Open an account for `holder`: a Customer, or a mobile User (then a Customer with the same email is
    created if needed, and the account is linked to that login, as a banker would do)."""
    from django.utils import timezone

    from core_apps.accounts.models import BankAccount
    from core_apps.customers.models import Customer

    if isinstance(holder, User):
        customer = Customer.objects.filter(email__iexact=holder.email).first() or make_customer(
            holder.email, first_name=holder.first_name or "X", last_name=holder.last_name or "Y")
        fields.setdefault("mobile_user", holder)
        fields.setdefault("mobile_linked_at", timezone.now())
    else:
        customer = holder
    return BankAccount.objects.create(customer=customer, **fields)


def staff_user(role, email=None, **extra):
    extra.setdefault("first_name", role.title())
    extra.setdefault("last_name", "Staff")
    extra.setdefault("is_email_verified", True)
    return User.objects.create_user(email=email or f"{role}@bank.test", password=TEST_PASSWORD, role=role, **extra)
