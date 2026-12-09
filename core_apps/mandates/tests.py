from decimal import Decimal

from django.urls import reverse

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import (TEST_PASSWORD, BankingTestCase, kyc_upload, make_customer, open_account,
                                      staff_user)
from core_apps.teller.models import TellerAction, TillSession
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch

from . import rules as R
from . import services
from .models import Mandate


class RuleParsingTests(BankingTestCase):
    def test_parse_and_bands(self):
        bands = R.parse("5,000: any 1\n50000: A1 + B1\nabove: A2")
        self.assertEqual(bands[0], {"up_to": "5000", "any": 1})
        self.assertEqual(bands[1]["groups"], {"A": 1, "B": 1})
        self.assertIsNone(bands[2]["up_to"])
        self.assertEqual(R.band_for(bands, Decimal("5000")), bands[0])
        self.assertEqual(R.band_for(bands, Decimal("5000.01")), bands[1])
        self.assertEqual(R.band_for(bands, Decimal("1000000")), bands[2])
        self.assertTrue(R.satisfied(bands[1], ["A", "B"]))
        self.assertFalse(R.satisfied(bands[1], ["A", "A"]))
        self.assertTrue(R.single_signature(bands[0], "B"))
        self.assertFalse(R.single_signature(bands[1], "A"))

    def test_bad_rules_refused(self):
        for text in ("", "5000 any 1", "5000: any 1", "abc: any 1\nabove: any 1", "500: any 1\n100: any 1\nabove: A1",
                     "above: any 1\n500: any 1", "above: X"):
            with self.assertRaises(R.RuleError, msg=text):
                R.parse(text)


class MandateFlowTests(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.branch = Branch.objects.create(code="BJM", name="Bujumbura")
        self.cs = staff_user("customer_service", branch=self.branch)
        self.manager = staff_user("branch_manager", branch=self.branch)
        self.teller = staff_user("teller", branch=self.branch)
        TillSession.objects.create(teller=self.teller, branch=self.branch, opening_float={"USD": "100000.00"})
        self.company = make_customer("finance@acme.test", kind="company", company_name="Acme Ltd",
                                     registration_number="RC-123", first_name="Jean", last_name="Rep")
        self.acct = open_account(self.company, balance=Decimal("200000.00"))
        self.other = open_account(make_customer("bob@example.com"), balance=Decimal("0"))

    def login(self, user):
        self.assertTrue(self.client.login(email=user.email, password=TEST_PASSWORD))

    def capture(self, rules="5000: any 1\n50000: A1 + B1\nabove: A2"):
        sigs = [{"name": "Alice A", "title": "MD", "group": "A", "id_number": "ID1", "email": "finance@acme.test",
                 "signature_image": kyc_upload()},
                {"name": "Andre A", "title": "Director", "group": "A", "id_number": "ID2", "email": "",
                 "signature_image": kyc_upload()},
                {"name": "Bea B", "title": "CFO", "group": "B", "id_number": "ID3", "email": "",
                 "signature_image": kyc_upload()}]
        return services.submit(maker=self.cs, account=self.acct, rules_text=rules, board_resolution="BR-2026-01",
                               signatories=sigs)

    def activate(self, m):
        req = ApprovalRequest.objects.get(reference=m.approval_reference)
        approvals.decide(req.pk, self.manager, approve=True)
        m.refresh_from_db()
        return m

    def test_capture_through_portal_and_approval(self):
        self.login(self.cs)
        url = reverse("mandates:account", kwargs={"pk": self.acct.pk})
        self.assertEqual(self.client.get(url).status_code, 200)
        data = {"rules_text": "1000: any 1\nabove: any 2", "board_resolution": "BR-9",
                "sig-TOTAL_FORMS": "5", "sig-INITIAL_FORMS": "0", "sig-MIN_NUM_FORMS": "1", "sig-MAX_NUM_FORMS": "12"}
        for i, name in enumerate(["Ann", "Ben"]):
            data.update({f"sig-{i}-name": name, f"sig-{i}-group": "A", f"sig-{i}-id_number": f"N{i}",
                         f"sig-{i}-signature_image": kyc_upload()})
        for i in range(2, 5):
            data[f"sig-{i}-group"] = "A"
        res = self.client.post(url, data)
        self.assertRedirects(res, url)
        m = Mandate.objects.get()
        self.assertEqual(m.status, Mandate.Status.PENDING)
        self.assertEqual([s.code for s in m.signatories.all()], ["S1", "S2"])
        self.assertIsNone(services.active_mandate(self.acct))
        # the maker cannot approve their own request
        with self.assertRaises(Exception):
            approvals.decide(ApprovalRequest.objects.get().pk, self.cs, approve=True)
        self.assertEqual(self.activate(m).status, Mandate.Status.ACTIVE)
        # signature specimen is served (audited) to the teller
        self.client.logout()
        self.login(self.teller)
        self.assertEqual(self.client.get(reverse("mandates:signature", kwargs={"pk": m.signatories.first().pk}))
                         .status_code, 200)

    def test_teller_cannot_capture(self):
        self.login(self.teller)
        url = reverse("mandates:account", kwargs={"pk": self.acct.pk})
        res = self.client.get(url)  # tellers may look (accounts.view) but not capture
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, "Send for approval")
        self.assertEqual(self.client.post(url, {"rules_text": "above: any 1"}).status_code, 403)
        self.assertEqual(Mandate.objects.count(), 0)

    def test_new_mandate_supersedes_and_reject_marks_rejected(self):
        first = self.activate(self.capture())
        second = self.capture("above: any 1")
        self.assertEqual(services.active_mandate(self.acct), first)
        self.activate(second)
        first.refresh_from_db()
        self.assertEqual(first.status, Mandate.Status.SUPERSEDED)
        third = self.capture("above: any 2")
        approvals.decide(ApprovalRequest.objects.get(reference=third.approval_reference).pk, self.manager,
                         approve=False, comment="Resolution not signed")
        third.refresh_from_db()
        self.assertEqual(third.status, Mandate.Status.REJECTED)
        self.assertEqual(services.active_mandate(self.acct), second)

    def test_rules_must_match_signatories(self):
        with self.assertRaises(services.MandateError):
            self.capture("above: A1 + C1")
        with self.assertRaises(services.MandateError):
            self.capture("above: any 4")

    def test_check(self):
        self.activate(self.capture())
        self.assertEqual(services.check(self.other, Decimal("10"), ""), "")  # no mandate
        self.assertIn("S3", services.check(self.acct, Decimal("4000"), "S3"))
        with self.assertRaises(services.MandateError):
            services.check(self.acct, Decimal("4000"), "")
        with self.assertRaises(services.MandateError):
            services.check(self.acct, Decimal("20000"), "S1,S2")  # needs A + B
        self.assertTrue(services.check(self.acct, Decimal("20000"), "s1, s3"))
        with self.assertRaises(services.MandateError):
            services.check(self.acct, Decimal("60000"), "S1,S3")
        self.assertTrue(services.check(self.acct, Decimal("60000"), "S1,S2"))
        with self.assertRaises(services.MandateError):
            services.check(self.acct, Decimal("60000"), "S1,S1")
        with self.assertRaises(services.MandateError):
            services.check(self.acct, Decimal("100"), "S9")

    def post_withdraw(self, amount, signed_by):
        url = reverse("teller:withdraw")
        token = self.client.get(url).context["form"]["form_token"].value()
        return self.client.post(url, {"account_number": self.acct.account_number, "amount": amount,
                                      "narration": "petty cash", "customer_id_ref": "ID1", "id_verified": "on",
                                      "signed_by": signed_by, "form_token": token})

    def test_teller_withdrawal_enforces_mandate(self):
        self.activate(self.capture())
        self.login(self.teller)
        res = self.post_withdraw("900.00", "")
        self.assertEqual(res.status_code, 200)
        self.assertIn("signed_by", res.context["form"].errors)
        self.assertEqual(Transaction.objects.count(), 0)
        res = self.post_withdraw("900.00", "S2")
        txn = Transaction.objects.get()
        self.assertRedirects(res, reverse("teller:receipt", kwargs={"reference": txn.reference}))
        self.assertIn("S2 Andre A", TellerAction.objects.get(action="cash_withdrawal").narration)
        # the account card shows the signatories
        res = self.client.get(reverse("teller:withdraw") + f"?account={self.acct.account_number}")
        self.assertContains(res, "Signing mandate")
        self.assertContains(res, "Bea B")

    def test_teller_transfer_enforces_mandate(self):
        self.activate(self.capture())
        self.login(self.teller)
        url = reverse("teller:transfer")
        token = self.client.get(url).context["form"]["form_token"].value()
        data = {"from_account": self.acct.account_number, "to_account": self.other.account_number, "amount": "800.00",
                "customer_id_ref": "ID1", "id_verified": "on", "signed_by": "S1,S2", "form_token": token}
        res = self.client.post(url, {**data, "amount": "8000.00"})  # A+A not enough above 5,000
        self.assertIn("signed_by", res.context["form"].errors)
        self.assertEqual(Transaction.objects.count(), 0)
        res = self.client.post(url, {**data, "form_token": res.context["form"]["form_token"].value()})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(Transaction.objects.exists())

    def test_mobile_transfer_only_for_single_signatory_with_matching_email(self):
        from core_apps.users.models import User
        self.activate(self.capture())
        login = self.make_user("finance@acme.test")
        self.acct.mobile_user = login
        self.acct.save()
        self.login_as(login)
        ok = self.client.post(reverse("transaction-transfer"), {
            "from_account": self.acct.account_number, "to_account": self.other.account_number, "amount": "100.00",
            "description": "x"}, format="json")
        self.assertEqual(ok.status_code, 201, ok.content)
        refused = self.client.post(reverse("transaction-transfer"), {
            "from_account": self.acct.account_number, "to_account": self.other.account_number, "amount": "9000.00",
            "description": "x"}, format="json")
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertIn("mandate", refused.json()["detail"].lower() if "detail" in refused.json() else str(refused.json()))
        self.assertTrue(User.objects.filter(email="finance@acme.test").exists())
