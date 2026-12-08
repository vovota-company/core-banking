from decimal import Decimal

from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.common.testing import BankingTestCase
from core_apps.security.models import SuspiciousActivity
from core_apps.transactions.models import Transaction


class TransactionTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.make_user("alice@example.com")
        self.bob = self.make_user("bob@example.com", first_name="Bob")
        self.a_acc = BankAccount.objects.create(owner=self.alice, balance=Decimal("500.00"))
        self.b_acc = BankAccount.objects.create(owner=self.bob, balance=Decimal("10.00"))
        self.login_as(self.alice)

    def _post(self, name, payload):
        return self.client.post(reverse(f"transaction-{name}"), payload, format="json")

    def test_deposit_and_withdraw(self):
        res = self._post("deposit", {"account_number": self.a_acc.account_number, "amount": "50.25"})
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(Decimal(res.data["balance_after"]), Decimal("550.25"))

        res = self._post("withdraw", {"account_number": self.a_acc.account_number, "amount": "100"})
        self.assertEqual(res.status_code, 201, res.data)
        self.a_acc.refresh_from_db()
        self.assertEqual(self.a_acc.balance, Decimal("450.25"))

    def test_insufficient_funds(self):
        res = self._post("withdraw", {"account_number": self.a_acc.account_number, "amount": "9999"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["detail"].code, "insufficient_funds")
        self.a_acc.refresh_from_db()
        self.assertEqual(self.a_acc.balance, Decimal("500.00"))
        self.assertEqual(Transaction.objects.count(), 0)

    def test_transfer_moves_money_atomically(self):
        res = self._post("transfer", {
            "from_account": self.a_acc.account_number,
            "to_account": self.b_acc.account_number,
            "amount": "120.00",
            "description": "rent",
        })
        self.assertEqual(res.status_code, 201, res.data)
        self.a_acc.refresh_from_db()
        self.b_acc.refresh_from_db()
        self.assertEqual(self.a_acc.balance, Decimal("380.00"))
        self.assertEqual(self.b_acc.balance, Decimal("130.00"))

    def test_recipient_sees_transfer_without_sender_balance(self):
        self._post("transfer", {
            "from_account": self.a_acc.account_number,
            "to_account": self.b_acc.account_number,
            "amount": "20",
        })
        self.login_as(self.bob)
        res = self.client.get(reverse("transaction-list"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["count"], 1)
        self.assertNotIn("balance_after", res.data["results"][0])

    def test_cannot_use_someone_elses_account(self):
        res = self._post("withdraw", {"account_number": self.b_acc.account_number, "amount": "1"})
        self.assertEqual(res.status_code, 404)
        res = self._post("transfer", {
            "from_account": self.b_acc.account_number,
            "to_account": self.a_acc.account_number,
            "amount": "1",
        })
        self.assertEqual(res.status_code, 404)

    def test_transfer_validation(self):
        same = self._post("transfer", {
            "from_account": self.a_acc.account_number, "to_account": self.a_acc.account_number, "amount": "1"})
        self.assertEqual(same.status_code, 400)
        negative = self._post("deposit", {"account_number": self.a_acc.account_number, "amount": "-5"})
        self.assertEqual(negative.status_code, 400)
        missing = self._post("transfer", {
            "from_account": self.a_acc.account_number, "to_account": "0000000000", "amount": "1"})
        self.assertEqual(missing.status_code, 404)

    def test_currency_mismatch_and_frozen_account(self):
        eur = BankAccount.objects.create(owner=self.bob, currency="EUR", balance=Decimal("0"))
        res = self._post("transfer", {
            "from_account": self.a_acc.account_number, "to_account": eur.account_number, "amount": "1"})
        self.assertEqual(res.status_code, 400)

        self.a_acc.status = BankAccount.Status.FROZEN
        self.a_acc.save()
        res = self._post("deposit", {"account_number": self.a_acc.account_number, "amount": "1"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["detail"].code, "account_not_active")

    def test_daily_outgoing_limit(self):
        self.a_acc.balance = Decimal("50000.00")
        self.a_acc.save()
        ok = self._post("withdraw", {"account_number": self.a_acc.account_number, "amount": "9000"})
        self.assertEqual(ok.status_code, 201, ok.data)
        too_much = self._post("withdraw", {"account_number": self.a_acc.account_number, "amount": "2000"})
        self.assertEqual(too_much.status_code, 400)
        self.assertEqual(too_much.data["detail"].code, "limit_exceeded")

    def test_large_transaction_is_flagged(self):
        self._post("deposit", {"account_number": self.a_acc.account_number, "amount": "6000"})
        self.assertTrue(
            SuspiciousActivity.objects.filter(
                activity_type=SuspiciousActivity.ActivityType.LARGE_TRANSACTION
            ).exists()
        )

    def test_history_filter_and_statement_pdf(self):
        self._post("deposit", {"account_number": self.a_acc.account_number, "amount": "10"})
        self._post("withdraw", {"account_number": self.a_acc.account_number, "amount": "5"})
        res = self.client.get(reverse("transaction-list"), {"transaction_type": "deposit"})
        self.assertEqual(res.data["count"], 1)

        res = self.client.get(reverse("account-transactions", args=[self.a_acc.pk]))
        self.assertEqual(res.data["count"], 2)

        res = self.client.get(reverse("account-statement", args=[self.a_acc.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertTrue(res.content.startswith(b"%PDF"))
        bad = self.client.get(reverse("account-statement", args=[self.a_acc.pk]), {"date_from": "nope"})
        self.assertEqual(bad.status_code, 400)
