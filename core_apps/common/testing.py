from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from core_apps.users.models import User

TEST_PASSWORD = "Str0ng!Passw0rd#42"


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class BankingTestCase(APITestCase):
    """Base class: clears the cache (throttles, lockouts) between tests."""

    def setUp(self):
        super().setUp()
        cache.clear()

    @staticmethod
    def make_user(email="alice@example.com", **extra) -> User:
        extra.setdefault("first_name", "Alice")
        extra.setdefault("last_name", "Doe")
        extra.setdefault("is_email_verified", True)
        return User.objects.create_user(email=email, password=TEST_PASSWORD, **extra)

    def login_as(self, user: User) -> None:
        self.client.force_authenticate(user=user)
