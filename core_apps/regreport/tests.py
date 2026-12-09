from datetime import timedelta
from unittest.mock import patch
from decimal import Decimal
from xml.etree import ElementTree as ET

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core_apps.aml.models import AMLAlert
from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, make_customer, open_account, staff_user
from core_apps.ledger.services import ensure_default_chart, post_journal
from core_apps.lending.models import Loan, LoanProduct
from core_apps.teller.models import TillSession
from core_apps.transactions import services as txn_services
from core_apps.transactions.models import Transaction
from core_apps.treasury.models import FxRate
from core_apps.users.models import Branch

from . import services
from .models import RegulatoryReport


def table(report, heading):
    return next(s for s in report.data["sections"] if s["heading"].startswith(heading))


def summary(report):
    return dict(report.data["summary"])


@override_settings(BANK_BASE_CURRENCY="BIF", REG_CASH_REPORT_THRESHOLD=Decimal("1000000"),
                   REG_PROVISION_RATES={"standard": Decimal(1), "watch": Decimal(5), "substandard": Decimal(20),
                                        "doubtful": Decimal(50), "loss": Decimal(100)})
class RegulatoryReportTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        ensure_default_chart()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.finance = staff_user("finance_officer", branch=self.branch)
        self.cfo = staff_user("cfo", branch=self.branch)
        self.compliance = staff_user("compliance_officer", branch=self.branch)
        self.mlro = staff_user("mlro", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)
        TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={"BIF": "0"})
        self.today = self.yesterday = timezone.localdate()
        self.start = self.today.replace(day=1)

        # capital 100m BIF, a 5m deposit, a 2m (and a small) cash deposit, a USD account, a 30m loan
        post_journal(source="manual", description="Paid-up capital", currency="BIF",
                     lines=[("1030", "100000000", 0, "capital"), ("3010", 0, "100000000", "capital")])
        self.company = make_customer("acme@example.com", kind="company", company_name="Acme Ltd",
                                     registration_number="RC1")
        self.acct = open_account(self.company, currency="BIF")
        self.usd = open_account(make_customer("usd@example.com"), currency="USD")
        for amount in ("5000000", "2000000", "1000"):
            txn_services.deposit(account_id=self.acct.pk, amount=Decimal(amount), actor=self.teller,
                                 description="cash", ip="127.0.0.1", channel=Transaction.Channel.TELLER)
        txn_services.deposit(account_id=self.usd.pk, amount=Decimal("1000"), actor=self.teller, description="cash",
                             ip="127.0.0.1", channel=Transaction.Channel.TELLER)
        product = LoanProduct.objects.create(code="SME", name="SME", currency="BIF", annual_rate=Decimal("12"),
                                             min_amount=1, max_amount=Decimal("100000000"), min_term=1, max_term=60,
                                             created_by=self.cfo)
        Loan.objects.create(customer=self.company, account=self.acct, product=product, currency="BIF",
                            principal=Decimal("30000000"), outstanding_principal=Decimal("30000000"), term_months=12,
                            annual_rate=Decimal("12"), method=product.method, purpose="stock",
                            monthly_income=Decimal("1"), status=Loan.Status.ACTIVE, classification="substandard",
                            officer=self.finance)
        post_journal(source="loan_disb", description="disbursement", currency="BIF",
                     lines=[("1500", "30000000", 0, "loan"), ("1030", 0, "30000000", "loan")])
        post_journal(source="fee", description="fees", currency="BIF",
                     lines=[("1030", "250000", 0, "fee"), ("4010", 0, "250000", "fee")])
        # report on a period that ends today, as if run tomorrow
        patcher = patch("core_apps.regreport.services._today", return_value=self.today + timedelta(days=1))
        patcher.start()
        self.addCleanup(patcher.stop)

    def gen(self, kind, user=None):
        return services.generate(maker=user or self.finance, kind=kind, start=self.start, end=self.yesterday)

    def test_balance_sheet_and_income_statement(self):
        bs = self.gen("balance_sheet")
        s = summary(bs)
        self.assertEqual(s["Total liabilities"], "7001000.00")  # USD left out: no rate
        self.assertEqual(s["Total assets"], s["Liabilities + equity"])
        self.assertEqual(s["Equity incl. result"], "100250000.00")
        self.assertTrue(any("No USD rate" in w for w in bs.data["warnings"]))
        inc = self.gen("income_statement")
        self.assertEqual(summary(inc)["Net result for the period"], "250000.00")

    def test_foreign_currency_converted_at_mid(self):
        FxRate.objects.create(currency="USD", mid=Decimal("2900"), buy=Decimal("2850"), sell=Decimal("2950"),
                              in_force=True, published_by=self.cfo)
        bs = self.gen("balance_sheet")
        self.assertEqual(summary(bs)["Total liabilities"], str(Decimal("7001000") + Decimal("2900000")) + ".00")
        self.assertEqual(bs.data["rates"][0][0], "USD")
        self.assertEqual(Decimal(bs.data["rates"][0][1]), Decimal("2900"))
        self.assertFalse(bs.data["warnings"])

    def test_prudential_ratios_and_large_exposures(self):
        r = self.gen("prudential")
        s = summary(r)
        self.assertEqual(s["Core capital"], "100250000.00")
        ratios = {row[0].split(" (")[0]: row for row in table(r, "Ratios")["rows"]}
        self.assertEqual(ratios["Largest single borrower / core capital %"][1], "29.93")
        self.assertEqual(ratios["Largest single borrower / core capital %"][3], "BREACH")  # over 25 %
        large = table(r, "Large exposures")["rows"]
        self.assertEqual(large[0][1], "Acme Ltd")
        self.assertEqual(large[0][4], "BREACH")

    def test_loan_classification_provisions(self):
        r = self.gen("loan_classification")
        s = summary(r)
        self.assertEqual(s["Non-performing loans (91+ days)"], "30000000.00")
        self.assertEqual(s["Required provisions"], "6000000.00")  # 20 % substandard
        self.assertEqual(s["NPL ratio %"], "100.00")

    def test_deposits(self):
        r = self.gen("deposits")
        s = summary(r)
        self.assertEqual(s["Total deposits"], "7001000.00")
        by_kind = {row[0]: row for row in table(r, "By customer type")["rows"]}
        self.assertEqual(by_kind["company"][2], "7001000.00")

    def test_cash_transaction_report_lists_only_large_cash(self):
        r = self.gen("cash_transactions", self.compliance)
        rows = table(r, "Cash transactions")["rows"]
        self.assertEqual(sorted(row[8] for row in rows), ["2000000.00", "5000000.00"])
        self.assertEqual(rows[0][5], "Acme Ltd")

    def test_suspicious_report(self):
        AMLAlert.objects.create(scenario="structuring", summary="split cash", status=AMLAlert.Status.REPORTED,
                                decided_at=timezone.now(), decided_by=self.mlro,
                                report_reference="STR-001")
        r = self.gen("suspicious", self.compliance)
        self.assertEqual(table(r, "Suspicious")["rows"][0][1], "STR-001")

    def test_period_must_be_closed(self):
        with self.assertRaises(services.ReportError):
            services.generate(maker=self.finance, kind="balance_sheet", start=self.start,
                              end=self.today + timedelta(days=1))

    def test_maker_checker_freeze_and_submission(self):
        r = self.gen("balance_sheet")
        r = services.submit_for_approval(r, maker=self.finance)
        req = ApprovalRequest.objects.get(reference=r.approval_reference)
        self.assertEqual(req.kind, "regreport")
        with self.assertRaises(Exception):  # MLRO cannot approve financial returns
            approvals.decide(req.pk, self.mlro, approve=True)
        # a second draft for the same period cannot go for approval while one is pending
        other = self.gen("balance_sheet")
        with self.assertRaises(services.ReportError):
            services.submit_for_approval(other, maker=self.finance)
        approvals.decide(req.pk, self.cfo, approve=True)
        r.refresh_from_db()
        self.assertEqual(r.status, "approved")
        with self.assertRaises(services.ReportError):
            services.mark_submitted(r, user=self.finance, acknowledgement=" ")
        services.mark_submitted(r, user=self.finance, acknowledgement="BRB-ACK-42")
        r.refresh_from_db()
        self.assertEqual((r.status, r.submission_reference), ("submitted", "BRB-ACK-42"))

    def test_fiu_return_goes_to_mlro_and_rejection_is_kept(self):
        r = self.gen("cash_transactions", self.compliance)
        r = services.submit_for_approval(r, maker=self.compliance)
        req = ApprovalRequest.objects.get(reference=r.approval_reference)
        self.assertEqual(req.kind, "regreport_fiu")
        with self.assertRaises(Exception):
            approvals.decide(req.pk, self.cfo, approve=True)
        approvals.decide(req.pk, self.mlro, approve=False, comment="Missing yesterday's branch")
        r.refresh_from_db()
        self.assertEqual(r.status, "rejected")
        self.assertIn("Missing", r.rejection_reason)

    def test_portal_access_and_downloads(self):
        self.assertTrue(self.client.login(email=self.finance.email, password=TEST_PASSWORD))
        res = self.client.post(reverse("regreport:index"), {"kind": "balance_sheet", "period_start": self.start,
                                                            "period_end": self.yesterday})
        r = RegulatoryReport.objects.get()
        self.assertRedirects(res, reverse("regreport:detail", kwargs={"reference": r.reference}))
        self.assertContains(self.client.get(res["Location"]), "Total assets")
        csv_res = self.client.get(reverse("regreport:download", kwargs={"reference": r.reference, "fmt": "csv"}))
        self.assertIn(b"Total assets", csv_res.content)
        xml = ET.fromstring(self.client.get(reverse("regreport:download", kwargs={"reference": r.reference,
                                                                                    "fmt": "xml"})).content)
        self.assertEqual(xml.get("kind"), "balance_sheet")
        self.assertTrue(xml.findall("Section/Row"))
        # finance cannot generate an FIU return
        self.client.post(reverse("regreport:index"), {"kind": "cash_transactions", "period_start": self.start,
                                                      "period_end": self.yesterday})
        self.assertEqual(RegulatoryReport.objects.count(), 1)
        # a teller has no access
        self.client.logout()
        self.assertTrue(self.client.login(email=self.teller.email, password=TEST_PASSWORD))
        self.assertEqual(self.client.get(reverse("regreport:index")).status_code, 403)
        # compliance sees FIU returns only
        self.client.logout()
        self.assertTrue(self.client.login(email=self.compliance.email, password=TEST_PASSWORD))
        self.assertEqual(self.client.get(reverse("regreport:detail", kwargs={"reference": r.reference})).status_code,
                         403)
