from decimal import Decimal

from django.urls import reverse

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase
from core_apps.ledger.models import Journal
from core_apps.ledger.services import ensure_default_chart
from core_apps.portal.models import AuditEvent
from core_apps.teller.models import TillSession
from core_apps.teller.till import cash_position
from core_apps.users.models import Branch

from . import services
from .models import Vault, VaultMovement


class VaultTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        ensure_default_chart()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.other_branch = Branch.objects.create(code="GIT", name="Gitega")
        self.custodian = self.make_user("ht@bank.test", role="head_teller", branch=self.branch)
        self.custodian2 = self.make_user("ht2@bank.test", role="head_teller", branch=self.branch)
        self.manager = self.make_user("bm@bank.test", role="branch_manager", branch=self.branch)
        self.teller = self.make_user("t@bank.test", role="teller", branch=self.branch)
        self.till = TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={"USD": "0"})
        self.vault = Vault.objects.create(branch=self.branch, name="BJM vault")

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password=TEST_PASSWORD))

    def fund_vault(self, amount="50000.00"):
        m = services.request_external(custodian=self.custodian, vault=self.vault, kind="cash_in", currency="USD",
                                      amount=Decimal(amount), counterparty="BRB cash centre", counter_gl="1020")
        approvals.decide(ApprovalRequest.objects.get(reference=m.approval_reference).pk, self.manager, approve=True)
        m.refresh_from_db()
        return m

    def lines(self, journal_ref):
        return {(l.account.code, l.debit, l.credit) for l in Journal.objects.get(reference=journal_ref).lines.all()}

    def test_cash_in_needs_manager_approval_and_posts_gl(self):
        m = services.request_external(custodian=self.custodian, vault=self.vault, kind="cash_in", currency="USD",
                                      amount=Decimal("50000"), counterparty="BRB cash centre", counter_gl="1020")
        self.assertEqual(services.balances(self.vault), {})
        req = ApprovalRequest.objects.get(reference=m.approval_reference)
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.custodian, approve=True)
        approvals.decide(req.pk, self.manager, approve=True)
        m.refresh_from_db()
        self.assertEqual(m.status, "completed")
        self.assertEqual(services.balances(self.vault), {"USD": Decimal("50000.00")})
        self.assertEqual(self.lines(m.journal_reference), {("1011", Decimal("50000.00"), 0), ("1020", 0, Decimal("50000.00"))})

    def test_issue_to_till_and_return_need_the_other_person(self):
        self.fund_vault()
        self.login(self.custodian)
        res = self.client.post(reverse("vault:home"), {"action": "issue", "issue-session": self.till.pk,
                                                       "issue-currency": "USD", "issue-amount": "3000.00",
                                                       "issue-denominations": "100x25, 50x10", "issue-note": ""})
        self.assertEqual(res.status_code, 302)
        issue = VaultMovement.objects.get(kind="issue")
        self.assertEqual((issue.status, issue.denominations), ("pending", {"100": 25, "50": 10}))
        self.assertEqual(services.balances(self.vault)["USD"], Decimal("50000.00"))  # not moved until confirmed
        # the custodian cannot confirm their own issue; the teller does
        self.client.post(reverse("vault:confirm", kwargs={"reference": issue.reference}), {"decision": "accept"})
        issue.refresh_from_db()
        self.assertEqual(issue.status, "pending")
        self.client.logout()
        self.login(self.teller)
        self.assertContains(self.client.get(reverse("teller:till")), issue.reference)
        self.client.post(reverse("vault:confirm", kwargs={"reference": issue.reference}), {"decision": "accept"})
        issue.refresh_from_db()
        self.assertEqual(issue.status, "completed")
        self.assertEqual(self.lines(issue.journal_reference), {("1010", Decimal("3000.00"), 0), ("1011", 0, Decimal("3000.00"))})
        self.assertEqual(services.balances(self.vault)["USD"], Decimal("47000.00"))
        self.assertEqual(cash_position(self.till)["USD"]["expected"], Decimal("3000.00"))

        # return: more than the till holds is refused, then a valid return is confirmed by the custodian
        self.client.post(reverse("vault:return"), {"currency": "USD", "amount": "5000.00"})
        self.assertFalse(VaultMovement.objects.filter(kind="return").exists())
        self.client.post(reverse("vault:return"), {"currency": "USD", "amount": "1000.00"})
        ret = VaultMovement.objects.get(kind="return")
        with self.assertRaises(services.VaultError):
            services.confirm(ret, user=self.teller, accept=True)
        services.confirm(ret, user=self.custodian, accept=True)
        ret.refresh_from_db()
        self.assertEqual(self.lines(ret.journal_reference), {("1011", Decimal("1000.00"), 0), ("1010", 0, Decimal("1000.00"))})
        pos = cash_position(self.till)["USD"]
        self.assertEqual((pos["from_vault"], pos["to_vault"], pos["expected"]),
                         (Decimal("3000.00"), Decimal("1000.00"), Decimal("2000.00")))
        self.assertTrue(AuditEvent.objects.filter(action="vault_movement_confirmed").count() >= 2)

    def test_cannot_issue_more_than_the_vault_holds_or_to_another_branch(self):
        self.fund_vault("100.00")
        with self.assertRaises(services.VaultError):
            services.issue_to_till(custodian=self.custodian, vault=self.vault, session=self.till, currency="USD",
                                   amount=Decimal("200"))
        other_teller = self.make_user("t2@bank.test", role="teller", branch=self.other_branch)
        other_till = TillSession.objects.create(teller=other_teller, branch=self.other_branch, opening_float={})
        with self.assertRaises(services.VaultError):
            services.issue_to_till(custodian=self.custodian, vault=self.vault, session=other_till, currency="USD",
                                   amount=Decimal("10"))
        with self.assertRaises(services.VaultError):
            services.issue_to_till(custodian=self.custodian, vault=self.vault, session=self.till, currency="USD",
                                   amount=Decimal("100"), denominations={"50": 1})

    def test_rejected_cash_out_does_not_move_money(self):
        self.fund_vault("1000.00")
        m = services.request_external(custodian=self.custodian, vault=self.vault, kind="cash_out", currency="USD",
                                      amount=Decimal("400"), counterparty="Head office", counter_gl="1020")
        approvals.decide(ApprovalRequest.objects.get(reference=m.approval_reference).pk, self.manager, approve=False,
                         comment="No transport booked")
        m.refresh_from_db()
        self.assertEqual(m.status, "rejected")
        self.assertEqual(services.balances(self.vault)["USD"], Decimal("1000.00"))

    def test_count_with_dual_control(self):
        self.fund_vault("1000.00")
        c = services.record_count(custodian=self.custodian, vault=self.vault, counted={"USD": Decimal("990")})
        self.assertEqual(c.variance, {"USD": "-10.00"})
        with self.assertRaises(services.VaultError):
            services.verify_count(c, user=self.custodian, agree=True)
        services.verify_count(c, user=self.custodian2, agree=True)
        c.refresh_from_db()
        self.assertEqual(c.status, "verified")
        self.assertTrue(AuditEvent.objects.filter(action="vault_counted", success=False).exists())

    def test_permissions(self):
        self.login(self.teller)
        self.assertEqual(self.client.get(reverse("vault:home")).status_code, 403)
        self.client.logout()
        self.login(self.manager)
        res = self.client.get(reverse("vault:home"))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["operate"])
        self.assertEqual(self.client.post(reverse("vault:home"), {"action": "count"}).status_code, 403)
