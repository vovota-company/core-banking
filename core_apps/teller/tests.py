from decimal import Decimal

from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase
from core_apps.approvals.models import ApprovalRequest
from core_apps.teller.models import TellerAction, TillSession
from core_apps.users.models import Branch
from core_apps.transactions.models import Transaction


class TellerPortalTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.teller = self.make_user("teller@bank.test", role="teller", branch=self.branch)
        self.supervisor = self.make_user("boss@bank.test", role="branch_manager", branch=self.branch)
        self.till = TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={"USD": "5000.00"})
        self.customer = self.make_user("cust@example.com", first_name="Cathy", last_name="Customer")
        self.acct = BankAccount.objects.create(owner=self.customer, balance=Decimal("1000.00"))
        self.other = BankAccount.objects.create(
            owner=self.make_user("other@example.com", first_name="Olga"), balance=Decimal("10.00"))

    # -- helpers -----------------------------------------------------------
    def login(self, email="teller@bank.test"):
        self.assertTrue(self.client.login(email=email, password=TEST_PASSWORD))

    def token(self, url):
        return self.client.get(url).context["form"]["form_token"].value()

    def post_cash(self, kind, token=None, **overrides):
        url = reverse(f"teller:{kind}")
        data = {
            "account_number": self.acct.account_number, "amount": "100.00", "narration": "counter",
            "customer_id_ref": "NID-123456", "id_verified": "on", "form_token": token or self.token(url),
        }
        data.update(overrides)
        return self.client.post(url, data)

    # -- access ------------------------------------------------------------
    def test_login_required(self):
        res = self.client.get(reverse("teller:dashboard"))
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse("portal:login"), res["Location"])

    def test_non_teller_cannot_use_portal(self):
        self.assertTrue(self.client.login(email="cust@example.com", password=TEST_PASSWORD))
        self.assertEqual(self.client.get(reverse("teller:deposit")).status_code, 403)

    def test_other_staff_roles_cannot_post_cash(self):
        self.login("boss@bank.test")
        self.assertEqual(self.client.get(reverse("teller:deposit")).status_code, 403)

    def test_cash_blocked_without_open_till(self):
        self.till.status, self.till.closed_at = "closed", self.till.opened_at
        self.till.save()
        self.login()
        res = self.post_cash("deposit")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_large_withdrawal_needs_approval_and_does_not_move_money(self):
        self.acct.balance = Decimal("9000.00")
        self.acct.save()
        self.login()
        res = self.post_cash("withdraw", amount="3000.00")
        req = ApprovalRequest.objects.get()
        self.assertRedirects(res, reverse("approvals:detail", kwargs={"reference": req.reference}))
        self.assertEqual(Transaction.objects.count(), 0)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("9000.00"))

    # -- cash operations -----------------------------------------------------
    def test_cash_deposit_is_traceable(self):
        self.login()
        res = self.post_cash("deposit")
        txn = Transaction.objects.get()
        self.assertRedirects(res, reverse("teller:receipt", kwargs={"reference": txn.reference}))
        self.assertEqual(txn.channel, Transaction.Channel.TELLER)
        self.assertEqual(txn.created_by, self.teller)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1100.00"))

        action = TellerAction.objects.get(action="cash_deposit")
        self.assertEqual(action.transaction, txn)
        self.assertEqual(action.transaction_reference, txn.reference)
        self.assertEqual(action.customer_id_ref, "NID-123456")
        self.assertTrue(action.audit_ref.startswith("AUD"))

        page = self.client.get(reverse("teller:receipt", kwargs={"reference": txn.reference}))
        self.assertContains(page, txn.reference)
        self.assertContains(page, action.audit_ref)

    def test_form_token_blocks_resubmission(self):
        self.login()
        token = self.token(reverse("teller:deposit"))
        self.post_cash("deposit", token=token)
        res = self.post_cash("deposit", token=token)  # browser refresh / double submit
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_withdrawal_requires_id_document_and_confirmation(self):
        self.login()
        res = self.post_cash("withdraw", customer_id_ref="")
        self.assertEqual(res.status_code, 200)
        res = self.post_cash("withdraw", id_verified="")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_small_deposit_does_not_need_id_but_large_does(self):
        self.login()
        self.post_cash("deposit", customer_id_ref="", amount="20.00")
        self.assertEqual(Transaction.objects.count(), 1)
        self.post_cash("deposit", customer_id_ref="", amount="7000.00")
        self.assertEqual(Transaction.objects.count(), 1)  # large deposit rejected without ID

    def test_failed_withdrawal_is_audited(self):
        self.login()
        res = self.post_cash("withdraw", amount="2500.00")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Transaction.objects.count(), 0)
        failed = TellerAction.objects.get(action="cash_withdrawal")
        self.assertFalse(failed.success)
        self.assertIn("Insufficient", failed.failure_reason)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))

    def test_cash_withdrawal_success(self):
        self.login()
        self.post_cash("withdraw", amount="250.00")
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("750.00"))
        self.assertEqual(Transaction.objects.get().transaction_type, "withdrawal")

    def test_transfer(self):
        self.login()
        url = reverse("teller:transfer")
        res = self.client.post(url, {
            "from_account": self.acct.account_number, "to_account": self.other.account_number,
            "amount": "300.00", "narration": "rent", "customer_id_ref": "PP-998877",
            "id_verified": "on", "form_token": self.token(url),
        })
        txn = Transaction.objects.get()
        self.assertRedirects(res, reverse("teller:receipt", kwargs={"reference": txn.reference}))
        self.acct.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual((self.acct.balance, self.other.balance), (Decimal("700.00"), Decimal("310.00")))
        action = TellerAction.objects.get(action="transfer")
        self.assertEqual(action.counterparty_account_number, self.other.account_number)

    # -- search, trace, journal ---------------------------------------------
    def test_search_by_name_is_logged(self):
        self.login()
        res = self.client.get(reverse("teller:search"), {"q": "Cathy Customer"})
        self.assertContains(res, self.acct.account_number)
        self.assertTrue(TellerAction.objects.filter(action="search", detail="Cathy Customer").exists())
        res = self.client.get(reverse("teller:search"), {"q": "ab"})
        self.assertContains(res, "at least 3 characters")

    def test_trace_by_txn_and_audit_reference(self):
        self.login()
        self.post_cash("deposit")
        txn = Transaction.objects.get()
        action = TellerAction.objects.get(action="cash_deposit")
        for ref in (txn.reference, action.audit_ref, txn.reference.lower()):
            res = self.client.get(reverse("teller:trace"), {"reference": ref})
            self.assertContains(res, txn.reference)
            self.assertContains(res, action.audit_ref)
        res = self.client.get(reverse("teller:trace"), {"reference": "TXNDOESNOTEXIST"})
        self.assertContains(res, "No record found")

    def test_journal_scoping_and_csv(self):
        self.login()
        self.post_cash("deposit")
        TellerAction.objects.create(teller=self.supervisor, teller_email="boss@bank.test", action="search",
                                    detail="boss-only-search")
        res = self.client.get(reverse("teller:journal"))
        self.assertNotContains(res, "boss-only-search")  # tellers see only their own rows

        self.client.logout()
        self.login("boss@bank.test")
        res = self.client.get(reverse("teller:journal"))
        self.assertContains(res, "boss-only-search")
        self.assertContains(res, "teller@bank.test")

        csv_res = self.client.get(reverse("teller:journal"), {"export": "csv"})
        self.assertEqual(csv_res["Content-Type"], "text/csv")
        self.assertTrue(csv_res.content.decode().startswith("audit_ref,"))

    def test_statement_pdf(self):
        self.login()
        res = self.client.get(reverse("teller:statement", kwargs={"account_id": self.acct.pk}))
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertTrue(TellerAction.objects.filter(action="statement").exists())

    def test_audit_rows_are_append_only(self):
        row = TellerAction.objects.create(teller=self.teller, teller_email="t", action="search")
        row.detail = "tampered"
        with self.assertRaises(ValueError):
            row.save()
        with self.assertRaises(ValueError):
            row.delete()
