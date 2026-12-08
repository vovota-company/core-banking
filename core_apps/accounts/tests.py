from decimal import Decimal

from django.urls import reverse

from core_apps.accounts import services
from core_apps.accounts.models import BankAccount
from core_apps.common.testing import BankingTestCase, make_customer, open_account, staff_user
from core_apps.portal.models import AuditEvent
from core_apps.transactions import services as txn
from core_apps.users.models import Branch


class MobileAccountApiTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.alice = self.make_user("alice@example.com")
        self.bob = self.make_user("bob@example.com")
        self.login_as(self.alice)

    def test_lists_only_accounts_linked_to_me(self):
        mine = open_account(self.alice)
        open_account(self.bob)
        open_account(make_customer("carol@example.com"))  # not linked to anyone
        res = self.client.get(reverse("account-list"))
        self.assertEqual(res.status_code, 200)
        self.assertEqual([a["account_number"] for a in res.data["results"]], [mine.account_number])
        self.assertEqual(res.data["results"][0]["holder_name"], "Alice Doe")

    def test_customers_cannot_open_close_or_freeze_accounts(self):
        acct = open_account(self.alice)
        self.assertEqual(self.client.post(reverse("account-list"), {"currency": "USD"}, format="json").status_code, 405)
        for path in ("close", "freeze", "unfreeze"):
            self.assertEqual(self.client.post(f"/api/v1/accounts/{acct.pk}/{path}/").status_code, 404, path)

    def test_cannot_view_other_users_account(self):
        other = open_account(self.bob)
        self.assertEqual(self.client.get(reverse("account-detail", args=[other.pk])).status_code, 404)

    def test_unlinked_account_of_same_customer_is_invisible(self):
        customer = make_customer("alice@example.com")
        acct = BankAccount.objects.create(customer=customer)
        self.assertEqual(self.client.get(reverse("account-detail", args=[acct.pk])).status_code, 404)

    def test_staff_are_refused_by_mobile_api(self):
        self.login_as(staff_user("teller"))
        self.assertEqual(self.client.get(reverse("account-list")).status_code, 403)

    def test_teller_transactions_show_in_mobile_history(self):
        branch = Branch.objects.create(code="BJM", name="Bujumbura Main")
        teller = staff_user("teller", branch=branch)
        acct = open_account(self.alice)
        txn.deposit(account_id=acct.pk, amount=Decimal("80.00"), actor=teller, description="Cash")
        txn.withdraw(account_id=acct.pk, amount=Decimal("30.00"), actor=teller, description="Cash")
        res = self.client.get(reverse("account-transactions", args=[acct.pk]))
        self.assertEqual(res.data["count"], 2)
        rows = {r["transaction_type"]: r for r in res.data["results"]}
        self.assertEqual(rows["deposit"]["direction"], "credit")
        self.assertEqual(rows["withdrawal"]["direction"], "debit")
        self.assertEqual(rows["deposit"]["channel"], "teller")
        self.assertEqual(rows["deposit"]["performed_by"], "Teller at Bujumbura Main")
        self.assertEqual(Decimal(rows["withdrawal"]["balance_after"]), Decimal("50.00"))


class MobileLinkServiceTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.banker = staff_user("customer_service")
        self.customer = make_customer("alice@example.com")
        self.account = BankAccount.objects.create(customer=self.customer)

    def link(self, email, account=None):
        return services.link_mobile_user(account=account or self.account, email=email, banker=self.banker)

    def test_link_requires_matching_email(self):
        self.make_user("mallory@example.com")
        with self.assertRaisesMessage(services.MobileLinkError, "does not match"):
            self.link("mallory@example.com")
        self.assertTrue(AuditEvent.objects.filter(action="mobile_link", success=False).exists())

    def test_link_requires_registered_verified_customer_login(self):
        with self.assertRaisesMessage(services.MobileLinkError, "register in the app first"):
            self.link("alice@example.com")
        self.make_user("alice@example.com", is_email_verified=False)
        with self.assertRaisesMessage(services.MobileLinkError, "not verified"):
            self.link("alice@example.com")

    def test_email_match_is_case_insensitive_and_audited(self):
        alice = self.make_user("alice@example.com")
        self.link("  ALICE@example.com ")
        self.account.refresh_from_db()
        self.assertEqual(self.account.mobile_user, alice)
        self.assertEqual(self.account.mobile_linked_by, self.banker)
        self.assertTrue(AuditEvent.objects.filter(action="mobile_link", success=True,
                                                  reference=self.account.account_number).exists())

    def test_account_cannot_have_two_mobile_owners(self):
        self.make_user("alice@example.com")
        self.link("alice@example.com")
        with self.assertRaisesMessage(services.MobileLinkError, "already linked"):
            self.link("alice@example.com")

    def test_staff_login_with_customer_email_cannot_be_linked(self):
        staff_user("teller", email="alice@example.com")
        with self.assertRaisesMessage(services.MobileLinkError, "No mobile banking user"):
            self.link("alice@example.com")

    def test_unlink_needs_reason_and_frees_the_account(self):
        self.make_user("alice@example.com")
        self.link("alice@example.com")
        with self.assertRaises(services.MobileLinkError):
            services.unlink_mobile_user(account=self.account, banker=self.banker, reason="")
        services.unlink_mobile_user(account=self.account, banker=self.banker, reason="lost phone")
        self.account.refresh_from_db()
        self.assertIsNone(self.account.mobile_user)
        self.assertTrue(AuditEvent.objects.filter(action="mobile_unlink").exists())

    def test_closed_account_cannot_be_linked(self):
        self.make_user("alice@example.com")
        self.account.status = BankAccount.Status.CLOSED
        self.account.save()
        with self.assertRaisesMessage(services.MobileLinkError, "closed"):
            self.link("alice@example.com")
