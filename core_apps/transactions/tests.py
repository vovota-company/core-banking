from decimal import Decimal

from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.common.exceptions import BankingError
from core_apps.common.testing import BankingTestCase, make_customer, open_account, staff_user
from core_apps.security.models import SuspiciousActivity
from core_apps.transactions import services
from core_apps.transactions.models import Transaction


class MobileTransactionTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.make_user("alice@example.com")
        self.bob = self.make_user("bob@example.com", first_name="Bob", last_name="Kaze")
        self.a_acc = open_account(self.alice, balance=Decimal("500.00"))
        self.b_acc = open_account(self.bob, balance=Decimal("10.00"))
        self.teller = staff_user("teller")
        self.login_as(self.alice)

    def _transfer(self, src, dst, amount, **extra):
        return self.client.post(reverse("transaction-transfer"), {
            "from_account": src.account_number if hasattr(src, "account_number") else src,
            "to_account": dst.account_number if hasattr(dst, "account_number") else dst,
            "amount": amount, **extra}, format="json")

    def test_customers_cannot_deposit_or_withdraw(self):
        for path in ("deposit", "withdraw"):
            res = self.client.post(f"/api/v1/transactions/{path}/",
                                   {"account_number": self.a_acc.account_number, "amount": "50"}, format="json")
            self.assertIn(res.status_code, (404, 405), path)
        self.a_acc.refresh_from_db()
        self.assertEqual(self.a_acc.balance, Decimal("500.00"))
        self.assertEqual(Transaction.objects.count(), 0)

    def test_cash_services_refuse_non_teller(self):
        with self.assertRaises(BankingError):
            services.deposit(account_id=self.a_acc.pk, amount=Decimal("1"), actor=self.alice)
        with self.assertRaises(BankingError):
            services.deposit(account_id=self.a_acc.pk, amount=Decimal("1"), actor=self.teller,
                             channel=Transaction.Channel.ONLINE)
        with self.assertRaises(BankingError):
            services.withdraw(account_id=self.a_acc.pk, amount=Decimal("1"), actor=None)

    def test_transfer_moves_money_atomically(self):
        res = self._transfer(self.a_acc, self.b_acc, "120.00", description="rent")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["direction"], "debit")
        self.assertEqual(res.data["performed_by"], "Mobile banking")
        self.a_acc.refresh_from_db()
        self.b_acc.refresh_from_db()
        self.assertEqual(self.a_acc.balance, Decimal("380.00"))
        self.assertEqual(self.b_acc.balance, Decimal("130.00"))

    def test_insufficient_funds(self):
        res = self._transfer(self.a_acc, self.b_acc, "9999")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["detail"].code, "insufficient_funds")
        self.assertEqual(Transaction.objects.count(), 0)

    def test_recipient_sees_transfer_as_credit_without_sender_balance(self):
        self._transfer(self.a_acc, self.b_acc, "20")
        self.login_as(self.bob)
        res = self.client.get(reverse("transaction-list"))
        self.assertEqual(res.data["count"], 1)
        row = res.data["results"][0]
        self.assertEqual(row["direction"], "credit")
        self.assertIsNone(row["balance_after"])

    def test_cannot_use_someone_elses_or_unlinked_account(self):
        self.assertEqual(self._transfer(self.b_acc, self.a_acc, "1").status_code, 404)
        unlinked = BankAccount.objects.create(customer=self.a_acc.customer, balance=Decimal("100"))
        self.assertEqual(self._transfer(unlinked, self.b_acc, "1").status_code, 404)

    def test_service_refuses_online_transfer_from_account_not_linked_to_actor(self):
        with self.assertRaises(BankingError):
            services.transfer(source_id=self.b_acc.pk, destination_id=self.a_acc.pk, amount=Decimal("1"),
                              actor=self.alice, channel=Transaction.Channel.ONLINE)

    def test_transfer_validation(self):
        self.assertEqual(self._transfer(self.a_acc, self.a_acc, "1").status_code, 400)
        self.assertEqual(self._transfer(self.a_acc, self.b_acc, "-5").status_code, 400)
        self.assertEqual(self._transfer(self.a_acc, "0000000000", "1").status_code, 404)

    def test_currency_mismatch_and_frozen_account(self):
        eur = BankAccount.objects.create(customer=make_customer("e@example.com"), currency="EUR")
        self.assertEqual(self._transfer(self.a_acc, eur, "1").status_code, 400)
        self.a_acc.status = BankAccount.Status.FROZEN
        self.a_acc.save()
        res = self._transfer(self.a_acc, self.b_acc, "1")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["detail"].code, "account_not_active")

    def test_daily_outgoing_limit(self):
        self.a_acc.balance = Decimal("50000.00")
        self.a_acc.save()
        self.assertEqual(self._transfer(self.a_acc, self.b_acc, "9000").status_code, 201)
        too_much = self._transfer(self.a_acc, self.b_acc, "2000")
        self.assertEqual(too_much.status_code, 400)
        self.assertEqual(too_much.data["detail"].code, "limit_exceeded")

    def test_large_transaction_is_flagged(self):
        self.a_acc.balance = Decimal("8000.00")
        self.a_acc.save()
        self._transfer(self.a_acc, self.b_acc, "6000")
        self.assertTrue(SuspiciousActivity.objects.filter(
            activity_type=SuspiciousActivity.ActivityType.LARGE_TRANSACTION).exists())

    def test_history_includes_teller_operations_filter_and_statement_pdf(self):
        services.deposit(account_id=self.a_acc.pk, amount=Decimal("10"), actor=self.teller)
        self._transfer(self.a_acc, self.b_acc, "5")
        res = self.client.get(reverse("transaction-list"), {"transaction_type": "deposit"})
        self.assertEqual(res.data["count"], 1)
        self.assertEqual(res.data["results"][0]["channel"], "teller")

        res = self.client.get(reverse("account-transactions", args=[self.a_acc.pk]))
        self.assertEqual(res.data["count"], 2)

        res = self.client.get(reverse("account-statement", args=[self.a_acc.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertTrue(res.content.startswith(b"%PDF"))
        bad = self.client.get(reverse("account-statement", args=[self.a_acc.pk]), {"date_from": "nope"})
        self.assertEqual(bad.status_code, 400)

    def test_recipient_lookup_masks_name(self):
        res = self.client.get(reverse("transaction-recipient"), {"account_number": self.b_acc.account_number})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["holder_name"], "Bob K***")
        self.assertEqual(self.client.get(reverse("transaction-recipient"),
                                         {"account_number": "123"}).status_code, 404)
