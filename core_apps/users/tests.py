import re

from django.core import mail
from django.urls import reverse

from core_apps.common.testing import TEST_PASSWORD, BankingTestCase
from core_apps.security.models import SuspiciousActivity
from core_apps.users.models import User


class AuthFlowTests(BankingTestCase):
    payload = {
        "email": "Bob@Example.com",
        "first_name": "Bob",
        "last_name": "Builder",
        "phone_number": "+8801700000000",
        "country": "bd",
        "password": TEST_PASSWORD,
        "password_confirm": TEST_PASSWORD,
    }

    def _otp_from_mail(self) -> str:
        return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)

    def test_register_verify_login(self):
        res = self.client.post(reverse("register"), self.payload, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        user = User.objects.get(email="bob@example.com")
        self.assertFalse(user.is_email_verified)
        self.assertEqual(user.country, "BD")

        # cannot log in before verification
        res = self.client.post(reverse("login"), {"email": "bob@example.com", "password": TEST_PASSWORD})
        self.assertEqual(res.status_code, 401)

        res = self.client.post(reverse("verify-email"), {"email": "bob@example.com", "code": "000000"})
        self.assertEqual(res.status_code, 400)

        res = self.client.post(reverse("verify-email"), {"email": "bob@example.com", "code": self._otp_from_mail()})
        self.assertEqual(res.status_code, 200, res.data)

        res = self.client.post(reverse("login"), {"email": "BOB@example.com", "password": TEST_PASSWORD})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIn("access", res.data)
        self.assertIn("refresh", res.data)

    def test_register_rejects_weak_password_and_mismatch(self):
        bad = {**self.payload, "password": "12345678", "password_confirm": "12345678"}
        self.assertEqual(self.client.post(reverse("register"), bad, format="json").status_code, 400)
        bad = {**self.payload, "password_confirm": "different"}
        self.assertEqual(self.client.post(reverse("register"), bad, format="json").status_code, 400)

    def test_lockout_after_repeated_failures(self):
        self.make_user("carol@example.com")
        for _ in range(5):
            res = self.client.post(reverse("login"), {"email": "carol@example.com", "password": "wrong"})
            self.assertEqual(res.status_code, 401)
        # even the right password is refused while locked
        res = self.client.post(reverse("login"), {"email": "carol@example.com", "password": TEST_PASSWORD})
        self.assertEqual(res.status_code, 401)
        self.assertTrue(
            SuspiciousActivity.objects.filter(
                activity_type=SuspiciousActivity.ActivityType.REPEATED_FAILED_LOGIN
            ).exists()
        )

    def test_logout_blacklists_refresh_token(self):
        self.make_user("dave@example.com")
        res = self.client.post(reverse("login"), {"email": "dave@example.com", "password": TEST_PASSWORD})
        access, refresh = res.data["access"], res.data["refresh"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(self.client.post(reverse("logout"), {"refresh": refresh}).status_code, 204)
        self.client.credentials()
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": refresh}).status_code, 401)

    def test_password_reset(self):
        self.make_user("erin@example.com")
        self.client.post(reverse("password-reset"), {"email": "erin@example.com"})
        new_password = "An0ther!Strong#Pass99"
        res = self.client.post(
            reverse("password-reset-confirm"),
            {"email": "erin@example.com", "code": self._otp_from_mail(), "new_password": new_password},
        )
        self.assertEqual(res.status_code, 200, res.data)
        res = self.client.post(reverse("login"), {"email": "erin@example.com", "password": new_password})
        self.assertEqual(res.status_code, 200)

    def test_me_endpoint(self):
        user = self.make_user()
        self.login_as(user)
        self.assertEqual(self.client.get(reverse("me")).data["email"], "alice@example.com")
        res = self.client.patch(reverse("me"), {"first_name": "Alicia", "role": "admin"})
        self.assertEqual(res.status_code, 200)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Alicia")
        self.assertEqual(user.role, "customer")  # role is read-only
