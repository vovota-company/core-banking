from decimal import Decimal

from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.cards.models import Card
from core_apps.cards.services import generate_card_number, is_luhn_valid
from core_apps.common.testing import BankingTestCase


class CardTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.make_user("alice@example.com")
        self.bob = self.make_user("bob@example.com")
        self.account = BankAccount.objects.create(owner=self.alice, balance=Decimal("100"))
        self.login_as(self.alice)

    def test_luhn_numbers(self):
        for _ in range(20):
            self.assertTrue(is_luhn_valid(generate_card_number()))

    def test_virtual_card_is_active_and_secrets_shown_once(self):
        res = self.client.post(
            reverse("card-list"), {"account": str(self.account.pk), "card_type": "virtual"}, format="json"
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["status"], "active")
        self.assertEqual(len(res.data["card_number"]), 16)
        self.assertEqual(len(res.data["cvv"]), 3)

        detail = self.client.get(reverse("card-detail", args=[res.data["id"]]))
        self.assertNotIn("card_number", detail.data)
        self.assertNotIn("cvv", detail.data)
        self.assertTrue(detail.data["masked_number"].startswith("****"))

    def test_physical_card_lifecycle(self):
        res = self.client.post(
            reverse("card-list"),
            {"account": str(self.account.pk), "card_type": "physical", "daily_limit": "250.00"},
            format="json",
        )
        card_id = res.data["id"]
        self.assertEqual(res.data["status"], "inactive")

        self.assertEqual(self.client.post(reverse("card-activate", args=[card_id])).data["status"], "active")
        limit = self.client.patch(reverse("card-set-limit", args=[card_id]), {"daily_limit": "500"}, format="json")
        self.assertEqual(Decimal(limit.data["daily_limit"]), Decimal("500.00"))
        self.assertEqual(self.client.post(reverse("card-block", args=[card_id])).data["status"], "blocked")
        self.assertEqual(self.client.post(reverse("card-activate", args=[card_id])).status_code, 400)

    def test_cannot_issue_card_on_other_users_account(self):
        other = BankAccount.objects.create(owner=self.bob)
        res = self.client.post(
            reverse("card-list"), {"account": str(other.pk), "card_type": "virtual"}, format="json"
        )
        self.assertEqual(res.status_code, 400)

    def test_cannot_see_other_users_cards(self):
        other = BankAccount.objects.create(owner=self.bob)
        self.login_as(self.bob)
        res = self.client.post(
            reverse("card-list"), {"account": str(other.pk), "card_type": "virtual"}, format="json"
        )
        card_id = res.data["id"]
        self.login_as(self.alice)
        self.assertEqual(self.client.get(reverse("card-detail", args=[card_id])).status_code, 404)
        self.assertEqual(Card.objects.count(), 1)
