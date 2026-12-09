from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, open_account, staff_user
from core_apps.ledger.models import JournalLine
from core_apps.ledger.services import ensure_default_chart, subledger_reconciliation, trial_balance
from core_apps.teller.models import TillSession
from core_apps.transactions import services as txn
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch

from . import services
from .models import BusinessDay, InterestAccrual


def gl(code, cur="USD"):
    return sum((l.debit - l.credit for l in JournalLine.objects.filter(account__code=code, journal__currency=cur)),
               Decimal("0"))


@override_settings(DEPOSIT_INTEREST_RATES="savings:USD:3.65", DEPOSIT_INTEREST_WHT_PERCENT="10")
class EodTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        ensure_default_chart()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.ops = staff_user("head_operations", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)
        self.user = self.make_user("saver@example.com")
        self.acct = open_account(self.user, account_type="savings")
        txn.deposit(account_id=self.acct.pk, amount=Decimal("10000"), actor=self.teller)
        self.today = timezone.localdate()

    def test_open_till_blocks_the_close(self):
        TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={})
        with self.assertRaises(services.EodError):
            services.run(day=self.today, actor=self.ops)
        self.assertEqual(BusinessDay.objects.get().status, "failed")

    def test_days_close_in_order_once(self):
        d1 = self.today - timedelta(days=2)
        services.run(day=d1, actor=self.ops)
        with self.assertRaises(services.EodError):
            services.run(day=d1, actor=self.ops)
        with self.assertRaises(services.EodError):
            services.run(day=self.today, actor=self.ops)          # skips a day
        with self.assertRaises(services.EodError):
            services.run(day=self.today + timedelta(days=5), actor=self.ops)

    def test_interest_accrual_and_month_end_payment(self):
        # 10,000 at 3.65 % = 1.00 a day (365-day year) or 0.997... in a leap year
        month_end = date(2025, 1, 31)
        start = date(2025, 1, 30)
        Transaction.objects.filter(account=self.acct).update(created_at=timezone.make_aware(
            timezone.datetime(2025, 1, 1, 10)))
        services.run(day=start, actor=self.ops)
        acc = InterestAccrual.objects.get()
        self.assertEqual(acc.accrued, Decimal("1.000000"))
        self.assertEqual(gl("5010"), Decimal("1.00"))
        services.run(day=month_end, actor=self.ops)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("10001.80"))       # 2.00 gross less 10 % tax
        self.assertEqual(gl("2030"), Decimal("-0.20"))
        self.assertEqual(gl("2020"), Decimal("0.00"))
        _, totals = trial_balance()
        self.assertTrue(all(t["balanced"] for t in totals.values()))
        self.assertTrue(all(r["ok"] for r in subledger_reconciliation()))
        self.assertEqual(Transaction.objects.filter(transaction_type="interest").count(), 1)

    def test_balance_at_end_of_past_day(self):
        yesterday = self.today - timedelta(days=1)
        Transaction.objects.filter(account=self.acct).update(created_at=timezone.now() - timedelta(days=3))
        txn.withdraw(account_id=self.acct.pk, amount=Decimal("4000"), actor=self.teller)
        self.acct.refresh_from_db()
        self.assertEqual(services.balance_at_end_of(self.acct, yesterday), Decimal("10000.00"))
        self.assertEqual(services.balance_at_end_of(self.acct, self.today), Decimal("6000.00"))

    def test_loans_are_collected_by_the_batch(self):
        from core_apps.lending.models import Instalment, Loan, LoanProduct

        product = LoanProduct.objects.create(code="P", name="P", currency="USD", annual_rate=Decimal("12"),
                                             min_amount=1, max_amount=100000, min_term=1, max_term=60,
                                             created_by=self.ops)
        loan = Loan.objects.create(customer=self.acct.customer, account=self.acct, product=product, currency="USD",
                                   principal=Decimal("1000"), term_months=1, annual_rate=Decimal("12"),
                                   method="annuity", purpose="x", monthly_income=Decimal("1000"),
                                   status=Loan.Status.ACTIVE, officer=self.ops, outstanding_principal=Decimal("1000"))
        Instalment.objects.create(loan=loan, number=1, due_date=self.today, principal_due=Decimal("1000"),
                                  interest_due=Decimal("10"))
        bd = services.run(day=self.today, actor=self.ops)
        loan.refresh_from_db()
        self.assertEqual(loan.status, "closed")
        self.assertEqual(bd.steps[0]["result"]["collected"], "1010.00")

    def test_command_and_screen(self):
        out = StringIO()
        call_command("run_eod", "--user", self.ops.email, stdout=out)
        self.assertIn("closed", out.getvalue())
        self.assertTrue(BusinessDay.objects.filter(date=self.today - timedelta(days=1), status="closed").exists())
        self.client.login(email=self.ops.email, password=TEST_PASSWORD)
        res = self.client.get(reverse("eod:home"))
        self.assertEqual(res.context["day"], self.today)
        self.client.post(reverse("eod:home"), {"day": self.today.isoformat()})
        self.assertTrue(BusinessDay.objects.filter(date=self.today, status="closed").exists())
        self.client.logout()
        self.client.login(email=self.teller.email, password=TEST_PASSWORD)
        self.assertEqual(self.client.get(reverse("eod:home")).status_code, 403)
