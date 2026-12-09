from datetime import date
from decimal import Decimal

from django.test import override_settings
from django.urls import reverse

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, open_account, staff_user
from core_apps.ledger.models import ChartAccount, Journal, JournalLine
from core_apps.ledger.services import ensure_default_chart, subledger_reconciliation, trial_balance
from core_apps.payments.models import CorrespondentAccount
from core_apps.transactions import services as txn
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch

from . import services
from .models import FxDeal, FxPosition


def gl(code, cur):
    rows = JournalLine.objects.filter(account__code=code, journal__currency=cur)
    return sum((l.debit - l.credit for l in rows), Decimal("0"))


@override_settings(BANK_BASE_CURRENCY="BIF", FX_APPROVAL_LIMIT="30000000", MOBILE_FX_LIMIT="10000000",
                   FX_RATE_MAX_MOVE="5", FX_POSITION_LIMITS={"USD": Decimal("500000"), "EUR": Decimal("300000")})
class FxTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        ensure_default_chart()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.dealer = staff_user("treasury_dealer", branch=self.branch)
        self.cfo = staff_user("cfo", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)
        self.user = self.make_user("fx@example.com", first_name="Felix")
        self.usd = open_account(self.user, currency="USD")
        self.eur = open_account(self.usd.customer, currency="EUR", mobile_user=self.user)
        self.bif = open_account(self.usd.customer, currency="BIF", mobile_user=self.user)
        txn.deposit(account_id=self.usd.pk, amount=Decimal("10000"), actor=self.teller)
        services.publish_rate(dealer=self.dealer, currency="USD", mid=Decimal("2900"), spread_percent=Decimal("1"))
        services.publish_rate(dealer=self.dealer, currency="EUR", mid=Decimal("3100"), spread_percent=Decimal("1"))

    def test_quote_uses_buy_and_sell_rates(self):
        qt = services.quote("USD", Decimal("100"), "BIF")
        self.assertEqual(qt["buy_amount"], Decimal("287100.00"))          # 100 x 2,871
        qt = services.quote("USD", Decimal("100"), "EUR")
        self.assertEqual(qt["buy_amount"], Decimal("91.69"))              # 287,100 / 3,131 = 91.6959, rounded down

    def test_conversion_books_both_currencies_and_margin(self):
        deal = services.convert(actor=self.teller, from_account=self.usd, to_account=self.eur, amount=Decimal("1000"),
                                channel=Transaction.Channel.TELLER)
        self.usd.refresh_from_db()
        self.eur.refresh_from_db()
        self.assertEqual((self.usd.balance, self.eur.balance), (Decimal("9000.00"), deal.buy_amount))
        self.assertEqual(deal.buy_amount, Decimal("916.95"))             # 2,871,000 / 3,131 rounded down
        # positions: long USD 1,000 at mid, short EUR at mid; margin = 2,900,000 - 916.96 x 3,100
        self.assertEqual(FxPosition.objects.get(currency="USD").amount, Decimal("1000.00"))
        self.assertEqual(FxPosition.objects.get(currency="EUR").amount, Decimal("-916.95"))
        self.assertEqual(-gl("4030", "BIF"), Decimal("2900000.00") - Decimal("2842545.00"))
        _, totals = trial_balance()
        self.assertTrue(all(t["balanced"] for t in totals.values()))
        self.assertTrue(all(r["ok"] for r in subledger_reconciliation()))
        types = set(Transaction.objects.values_list("transaction_type", flat=True))
        self.assertTrue({"fx_out", "fx_in"} <= types)

    def test_large_staff_conversion_needs_treasury(self):
        txn.deposit(account_id=self.usd.pk, amount=Decimal("20000"), actor=self.teller)
        deal = services.convert(actor=self.teller, from_account=self.usd, to_account=self.bif, amount=Decimal("15000"),
                                channel=Transaction.Channel.TELLER)
        self.assertEqual(deal.status, "pending")
        self.usd.refresh_from_db()
        self.assertEqual(self.usd.balance, Decimal("30000.00"))
        approvals.decide(ApprovalRequest.objects.get(reference=deal.approval_reference).pk, self.dealer, approve=True)
        deal.refresh_from_db()
        self.bif.refresh_from_db()
        self.assertEqual((deal.status, self.bif.balance), ("done", Decimal("43065000.00")))

    def test_position_limit(self):
        FxPosition.objects.create(currency="USD", amount=Decimal("499500"), base_cost=Decimal("0"))
        with self.assertRaises(services.FxError):
            services.convert(actor=self.teller, from_account=self.usd, to_account=self.bif, amount=Decimal("1000"),
                             channel=Transaction.Channel.TELLER)

    def test_big_rate_move_needs_cfo_and_revaluation(self):
        services.convert(actor=self.teller, from_account=self.usd, to_account=self.bif, amount=Decimal("1000"),
                         channel=Transaction.Channel.TELLER)
        rate = services.publish_rate(dealer=self.dealer, currency="USD", mid=Decimal("3100"), spread_percent=Decimal("1"))
        self.assertFalse(rate.in_force)
        self.assertEqual(services.current_rate("USD").mid, Decimal("2900"))
        req = ApprovalRequest.objects.get(kind="fx_rate")
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.dealer, approve=True)
        approvals.decide(req.pk, self.cfo, approve=True)
        self.assertEqual(services.current_rate("USD").mid, Decimal("3100"))
        services.revalue()
        self.assertEqual(-gl("4031", "BIF"), Decimal("200000.00"))   # 1,000 USD x (3,100 - 2,900)
        self.assertEqual(FxPosition.objects.get(currency="USD").base_cost, Decimal("3100000.00"))
        self.assertEqual(gl("1601", "BIF"), Decimal("3100000.00"))

    def test_interbank_deal_with_cfo_approval(self):
        ChartAccount.objects.create(code="1031", name="Nostro Citi USD", category="asset")
        ChartAccount.objects.create(code="1032", name="Nostro Deutsche EUR", category="asset")
        n_usd = CorrespondentAccount.objects.create(kind="nostro", bic="CITIUS33", bank_name="Citi", currency="USD",
                                                    account_number="1", gl_code="1031", created_by=self.cfo)
        n_eur = CorrespondentAccount.objects.create(kind="nostro", bic="DEUTDEFF", bank_name="DB", currency="EUR",
                                                    account_number="2", gl_code="1032", created_by=self.cfo)
        deal = services.book_interbank(dealer=self.dealer, counterparty_bic="bnpafrpp", we_buy_currency="EUR",
                                       we_buy_amount=Decimal("100000"), we_sell_currency="USD",
                                       we_sell_amount=Decimal("106500"), receive_nostro=n_eur, pay_nostro=n_usd,
                                       value_date=date(2026, 12, 11))
        req = ApprovalRequest.objects.get(reference=deal.approval_reference)
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.dealer, approve=True)
        approvals.decide(req.pk, self.cfo, approve=True)
        self.assertEqual((gl("1032", "EUR"), gl("1031", "USD")), (Decimal("100000.00"), Decimal("-106500.00")))
        self.assertEqual(FxDeal.objects.get().status, "done")

    def test_mobile_exchange(self):
        self.login_as(self.user)
        rates = self.client.get(reverse("fx-rates")).data
        self.assertEqual(rates["base_currency"], "BIF")
        qt = self.client.post(reverse("fx-quote"), {"from_account": self.usd.account_number,
                                                    "to_account": self.bif.account_number, "amount": "100"}).data
        res = self.client.post(reverse("fx-convert"), {"from_account": self.usd.account_number,
                                                       "to_account": self.bif.account_number, "amount": "100",
                                                       "expected_amount": qt["buy_amount"]})
        self.assertEqual(res.status_code, 201)
        res = self.client.post(reverse("fx-convert"), {"from_account": self.usd.account_number,
                                                       "to_account": self.bif.account_number, "amount": "100",
                                                       "expected_amount": "1.00"})
        self.assertEqual(res.status_code, 400)
        res = self.client.post(reverse("fx-convert"), {"from_account": self.usd.account_number,
                                                       "to_account": self.bif.account_number, "amount": "5000"})
        self.assertEqual(res.status_code, 400)   # over the mobile limit

    def test_staff_screen(self):
        self.client.login(email=self.teller.email, password=TEST_PASSWORD)
        data = {"from_account": self.usd.account_number, "to_account": self.eur.account_number, "amount": "50",
                "customer_id_ref": "NID-1"}
        res = self.client.post(reverse("treasury:convert"), {**data, "action": "quote"})
        expected = res.context["quote"]["buy_amount"]
        self.client.post(reverse("treasury:convert"), {**data, "action": "execute", "expected": str(expected)})
        self.assertEqual(FxDeal.objects.get().buy_amount, expected)
        self.assertEqual(self.client.get(reverse("treasury:home")).status_code, 403)
