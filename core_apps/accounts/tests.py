from decimal import Decimal

from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.common.testing import BankingTestCase


class AccountTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.make_user("alice@example.com")
        self.bob = self.make_user("bob@example.com")
        self.login_as(self.alice)

    def test_create_and_list_only_own_accounts(self):
        res = self.client.post(reverse("account-list"), {"currency": "EUR", "account_type": "current"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(len(res.data["account_number"]), 10)
        self.assertEqual(Decimal(res.data["balance"]), Decimal("0"))

        BankAccount.objects.create(owner=self.bob)
        res = self.client.get(reverse("account-list"))
        self.assertEqual(res.data["count"], 1)

    def test_open_account_limit(self):
        for _ in range(5):
            self.client.post(reverse("account-list"), {}, format="json")
        res = self.client.post(reverse("account-list"), {}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_close_requires_zero_balance(self):
        account = BankAccount.objects.create(owner=self.alice, balance=Decimal("5"))
        self.assertEqual(self.client.post(reverse("account-close", args=[account.pk])).status_code, 400)
        account.balance = Decimal("0")
        account.save()
        res = self.client.post(reverse("account-close", args=[account.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["status"], "closed")

    def test_only_staff_can_freeze(self):
        account = BankAccount.objects.create(owner=self.alice)
        self.assertEqual(self.client.post(reverse("account-freeze", args=[account.pk])).status_code, 403)
        staff = self.make_user("staff@example.com", is_staff=True)
        self.login_as(staff)
        self.assertEqual(self.client.post(reverse("account-freeze", args=[account.pk])).data["status"], "frozen")
        self.assertEqual(self.client.post(reverse("account-unfreeze", args=[account.pk])).data["status"], "active")

    def test_cannot_view_other_users_account(self):
        other = BankAccount.objects.create(owner=self.bob)
        self.assertEqual(self.client.get(reverse("account-detail", args=[other.pk])).status_code, 404)
