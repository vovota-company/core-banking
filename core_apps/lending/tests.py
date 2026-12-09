from datetime import date, timedelta
from decimal import Decimal

from django.test import override_settings
from django.urls import reverse

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, kyc_upload, open_account, staff_user
from core_apps.customers.models import KYCCase
from core_apps.ledger.models import Journal
from core_apps.ledger.services import ensure_default_chart, subledger_reconciliation, trial_balance
from core_apps.transactions import services as txn
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch

from . import schedule as sched
from . import services
from .models import Loan, LoanProduct


class ScheduleTests(BankingTestCase):
    def test_annuity_matches_the_formula_and_adds_up(self):
        rows = sched.build(Decimal("10000"), Decimal("12"), 12, "annuity", date(2027, 1, 31))
        self.assertEqual(sched.annuity_payment(Decimal("10000"), Decimal("12"), 12), Decimal("888.49"))
        self.assertEqual(sum(r["principal"] for r in rows), Decimal("10000.00"))
        self.assertEqual(rows[0]["interest"], Decimal("100.00"))
        self.assertEqual([r["due_date"] for r in rows[:3]], [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)])

    def test_declining(self):
        rows = sched.build(Decimal("1200"), Decimal("12"), 12, "declining", date(2027, 1, 15))
        self.assertTrue(all(r["principal"] == Decimal("100.00") for r in rows))
        self.assertEqual((rows[0]["interest"], rows[-1]["interest"]), (Decimal("12.00"), Decimal("1.00")))

    def test_classification(self):
        self.assertEqual([services.classify(d) for d in (0, 31, 91, 181, 361)],
                         ["standard", "watch", "substandard", "doubtful", "loss"])


@override_settings(LOAN_LARGE_AMOUNT="50000", LOAN_MAX_DTI=40, LOAN_WRITE_OFF_MIN_DPD=180)
class LoanWorkflowTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        ensure_default_chart()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.officer = staff_user("credit_officer", branch=self.branch)
        self.manager = staff_user("credit_manager", branch=self.branch)
        self.head_ops = staff_user("head_operations", branch=self.branch)
        self.ceo = staff_user("ceo", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)
        self.cs = staff_user("customer_service", branch=self.branch)
        self.user = self.make_user("borrower@example.com", first_name="Bea", last_name="Borrower")
        self.acct = open_account(self.user)
        self.customer = self.acct.customer
        self.product = LoanProduct.objects.create(
            code="SME12", name="SME loan", currency="USD", annual_rate=Decimal("12"), min_amount=Decimal("500"),
            max_amount=Decimal("100000"), min_term=3, max_term=36, fee_percent=Decimal("1"),
            penalty_rate=Decimal("24"), created_by=self.manager)

    def verify_kyc(self):
        KYCCase.objects.create(customer=self.customer, status="verified", id_type="national_id", id_number="N1",
                               address="x", occupation="x", source_of_funds="x", expected_activity="x",
                               captured_by=self.cs, risk_rating="low", id_document_image=kyc_upload("id.png"),
                               signature_image=kyc_upload("sig.png"), next_review_date=date(date.today().year + 2, 1, 1))

    def apply(self, amount="10000", **kw):
        return services.apply(officer=self.officer, customer=self.customer, account=self.acct, product=self.product,
                              amount=Decimal(amount), term=kw.get("term", 12), purpose="Stock for the shop",
                              monthly_income=Decimal(kw.get("income", "5000")),
                              monthly_obligations=Decimal("0"), dti_justification=kw.get("why", ""))

    def decide(self, ref, user, approve=True):
        return approvals.decide(ApprovalRequest.objects.get(reference=ref).pk, user, approve=approve,
                                comment="" if approve else "No")

    def disbursed_loan(self, amount="10000"):
        self.verify_kyc()
        loan = self.apply(amount)
        self.decide(loan.approval_reference, self.manager)
        loan.refresh_from_db()
        services.request_disbursement(loan, officer=self.officer, conditions="Contract 12/2026 signed")
        loan.refresh_from_db()
        self.decide(loan.approval_reference, self.head_ops)
        loan.refresh_from_db()
        return loan

    def test_kyc_and_policy_checks(self):
        with self.assertRaises(services.LoanError):
            self.apply()
        self.verify_kyc()
        with self.assertRaises(services.LoanError):
            self.apply("200")                      # below product minimum
        with self.assertRaises(services.LoanError):
            self.apply("10000", income="1000")     # repayments > 40 % of income, no justification
        loan = self.apply("10000", income="1000", why="Seasonal income, guarantor salary 3,000")
        self.assertGreater(loan.debt_to_income, 40)

    def test_full_cycle_with_maker_checker_and_ledger(self):
        self.verify_kyc()
        loan = self.apply()
        self.assertEqual(ApprovalRequest.objects.get(reference=loan.approval_reference).kind, "loan_approval")
        with self.assertRaises(approvals.ApprovalError):
            self.decide(loan.approval_reference, self.officer)       # maker cannot approve
        with self.assertRaises(approvals.ApprovalError):
            self.decide(loan.approval_reference, self.head_ops)      # not a credit approver
        self.decide(loan.approval_reference, self.manager)
        loan.refresh_from_db()
        self.assertEqual(loan.status, "approved")
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("0.00"))          # approval moves no money

        services.request_disbursement(loan, officer=self.officer, conditions="Contract 12/2026 signed")
        loan.refresh_from_db()
        with self.assertRaises(approvals.ApprovalError):
            self.decide(loan.approval_reference, self.manager)       # disbursement is Head of Operations
        self.decide(loan.approval_reference, self.head_ops)
        loan.refresh_from_db()
        self.acct.refresh_from_db()
        self.assertEqual(loan.status, "active")
        self.assertEqual(self.acct.balance, Decimal("9900.00"))       # 10,000 less 1 % fee
        self.assertEqual(loan.instalments.count(), 12)
        self.assertEqual(loan.instalment, Decimal("888.49"))
        types = list(Transaction.objects.filter(account=self.acct).values_list("transaction_type", flat=True))
        self.assertCountEqual(types, ["loan_disb", "fee"])
        disb = Journal.objects.get(source="loan_disb")
        self.assertEqual({(l.account.code, l.debit, l.credit) for l in disb.lines.all()},
                         {("1500", Decimal("10000.00"), 0), ("2010", 0, Decimal("10000.00"))})

        # first instalment falls due: interest booked, then collected from the account
        first = loan.instalments.get(number=1)
        services.collect(loan, actor=self.officer, today=first.due_date)
        first.refresh_from_db()
        self.assertTrue(first.is_paid)
        loan.refresh_from_db()
        self.assertEqual(loan.outstanding_principal, Decimal("10000.00") - first.principal_due)
        rep = Journal.objects.get(source="loan_repay")
        self.assertEqual({(l.account.code, l.debit, l.credit) for l in rep.lines.all()},
                         {("2010", Decimal("888.49"), 0), ("1500", 0, first.principal_due),
                          ("1510", 0, Decimal("100.00"))})
        self.assertTrue(Journal.objects.filter(source="loan", description__contains="Interest due").exists())
        _, totals = trial_balance()
        self.assertTrue(totals["USD"]["balanced"])
        rec = subledger_reconciliation()
        self.assertTrue(rec and all(r["ok"] for r in rec))

        # the customer sees the loan and its schedule in mobile banking
        self.login_as(self.user)
        data = self.client.get(reverse("loan-detail", kwargs={"reference": loan.reference})).data
        self.assertEqual((data["status"], len(data["schedule"])), ("active", 12))
        hist = self.client.get(reverse("transaction-list")).data["results"]
        self.assertIn(("loan_disb", "credit"), [(r["transaction_type"], r["direction"]) for r in hist])
        self.assertIn(("loan_repay", "debit"), [(r["transaction_type"], r["direction"]) for r in hist])

    def test_large_loan_needs_ceo_or_cfo(self):
        self.verify_kyc()
        self.product.max_amount = Decimal("200000")
        self.product.save()
        loan = self.apply("60000", income="20000")
        self.assertEqual(ApprovalRequest.objects.get(reference=loan.approval_reference).kind, "loan_approval_large")
        with self.assertRaises(approvals.ApprovalError):
            self.decide(loan.approval_reference, self.manager)
        self.decide(loan.approval_reference, self.ceo)
        loan.refresh_from_db()
        self.assertEqual(loan.status, "approved")

    def test_rejected_application(self):
        self.verify_kyc()
        loan = self.apply()
        self.decide(loan.approval_reference, self.manager, approve=False)
        loan.refresh_from_db()
        self.assertEqual(loan.status, "rejected")

    def test_arrears_partial_collection_and_prepayment(self):
        loan = self.disbursed_loan()
        txn.withdraw(account_id=self.acct.pk, amount=Decimal("9900.00"), actor=self.teller)  # customer spent it
        txn.deposit(account_id=self.acct.pk, amount=Decimal("300.00"), actor=self.teller)
        first = loan.instalments.get(number=1)
        later = first.due_date + timedelta(days=40)
        services.collect(loan, actor=self.officer, today=later)
        first.refresh_from_db()
        loan.refresh_from_db()
        self.assertEqual(first.interest_paid, Decimal("100.00"))         # interest before principal
        self.assertEqual(first.principal_paid, Decimal("200.00"))
        self.assertEqual((loan.days_past_due, loan.classification), (40, "watch"))
        services.accrue_penalty(loan, later)
        first.refresh_from_db()
        self.assertGreater(first.penalty_due, 0)

        txn.deposit(account_id=self.acct.pk, amount=Decimal("20000.00"), actor=self.teller)
        services.prepay(loan, actor=self.officer, amount=Decimal("100000"), customer_request="REQ-77", today=later)
        loan.refresh_from_db()
        self.assertEqual((loan.status, loan.outstanding_principal), ("closed", Decimal("0.00")))

    def test_write_off_after_180_days(self):
        loan = self.disbursed_loan()
        txn.withdraw(account_id=self.acct.pk, amount=Decimal("9900.00"), actor=self.teller)
        with self.assertRaises(services.LoanError):
            services.request_write_off(loan, officer=self.officer, reason="No contact")
        first = loan.instalments.get(number=1)
        services.collect(loan, actor=self.officer, today=first.due_date + timedelta(days=200))
        services.request_write_off(loan, officer=self.officer, reason="Business closed, guarantor pursued")
        loan.refresh_from_db()
        with self.assertRaises(approvals.ApprovalError):
            self.decide(loan.approval_reference, self.manager)
        self.decide(loan.approval_reference, self.ceo)
        loan.refresh_from_db()
        self.assertEqual(loan.status, "written_off")
        wo = Journal.objects.filter(source="loan", description__startswith="Write-off").get()
        self.assertIn(("5030", loan.written_off_amount, Decimal("0")),
                      {(l.account.code, l.debit, l.credit) for l in wo.lines.all()})

    def test_staff_screens(self):
        self.verify_kyc()
        self.client.login(email=self.officer.email, password=TEST_PASSWORD)
        res = self.client.post(reverse("lending:new"), {
            "account_number": self.acct.account_number, "product": self.product.pk, "amount": "5000",
            "term_months": "12", "purpose": "Equipment", "monthly_income": "4000", "monthly_obligations": "0",
            "action": "submit"})
        loan = Loan.objects.get()
        self.assertRedirects(res, reverse("lending:detail", kwargs={"reference": loan.reference}))
        self.assertEqual(self.client.get(reverse("lending:portfolio")).status_code, 200)
        self.client.logout()
        self.client.login(email=self.teller.email, password=TEST_PASSWORD)
        self.assertEqual(self.client.get(reverse("lending:list")).status_code, 403)
