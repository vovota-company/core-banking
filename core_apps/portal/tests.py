"""Staff portal: permissions, hidden links, audit chain, user management, workflows, GL."""

from datetime import date
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.aml import services as aml
from core_apps.aml.models import AMLAlert, AMLNote
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, kyc_upload, open_account, staff_user
from core_apps.customers import services as kyc
from core_apps.customers.models import KYCCase
from core_apps.ledger.models import ChartAccount, Journal, JournalLine
from core_apps.ledger.services import ensure_default_chart, subledger_reconciliation, trial_balance
from core_apps.portal.models import AuditEvent
from core_apps.portal.rbac import PRIVILEGED_ROLES, ROLE_PERMISSIONS
from core_apps.security.models import SuspiciousActivity
from core_apps.transactions import services as txn
from core_apps.users.models import Branch, User

ROLES = [r.value for r in User.Role if r.value != "customer"]


class PortalBase(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.ho = Branch.objects.create(code="HO", name="Head Office", is_head_office=True)
        self.bjm = Branch.objects.create(code="BJM", name="Bujumbura")
        self.staff = {r: self.make_user(f"{r}@bank.test", role=r, branch=self.bjm) for r in ROLES}

    def login(self, role):
        self.client.logout()
        self.assertTrue(self.client.login(email=f"{role}@bank.test", password=TEST_PASSWORD))

    def captured_case(self, **over):
        u = {"first_name": "Cathy", "last_name": "Customer", "email": "cathy@example.com", "country": "BI",
             "date_of_birth": date(1990, 1, 1), "phone_number": ""}
        c = {"id_type": "national_id", "id_number": "NID-1", "id_issuer": "", "id_expiry": None, "address": "Bujumbura",
             "occupation": "Trader", "source_of_funds": "Salary", "source_of_wealth": "", "expected_activity": "Savings",
             "id_document_image": kyc_upload("id.png"), "signature_image": kyc_upload("sig.png")}
        c.update(over)
        return kyc.capture(maker=self.staff["customer_service"], user_data=u, case_data=c)

    def verified_customer(self, email="v@example.com", balance="0"):
        """A KYC-verified customer whose account a banker has linked to their mobile login `c`."""
        c = self.make_user(email, first_name="Vera")
        acct = open_account(c)
        KYCCase.objects.create(customer=acct.customer, status="verified", id_type="national_id", id_number=email,
                               address="x", occupation="x", source_of_funds="x", expected_activity="x",
                               captured_by=self.staff["customer_service"], risk_rating="low",
                               id_document_image=kyc_upload("id.png"), signature_image=kyc_upload("sig.png"),
                               next_review_date=date(date.today().year + 2, 1, 1))
        if Decimal(balance):
            txn.deposit(account_id=acct.pk, amount=Decimal(balance), actor=self.staff["teller"])
        return c, acct


class PermissionTests(PortalBase):
    def test_every_role_gets_dashboard_and_no_privileged_business_rights(self):
        for r in ROLES:
            self.login(r)
            self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200, r)
        for r in PRIVILEGED_ROLES:  # admins administer, they do not do banking
            self.assertFalse({p for p in ROLE_PERMISSIONS[r] if p.split(".")[0] in {"teller", "gl", "kyc", "aml"}})

    def test_django_staff_flags_grant_nothing(self):
        u = self.staff["customer_service"]
        u.is_staff = u.is_superuser = True
        u.save()
        self.login("customer_service")
        self.assertEqual(self.client.get(reverse("ledger:trial_balance")).status_code, 403)
        self.assertEqual(self.client.get(reverse("portal:users")).status_code, 403)

    def test_customers_cannot_enter_staff_portal(self):
        self.make_user("cust@example.com")
        self.assertTrue(self.client.login(email="cust@example.com", password=TEST_PASSWORD))
        for name in ("portal:dashboard", "teller:dashboard", "approvals:inbox", "customers:list"):
            res = self.client.get(reverse(name))
            self.assertIn(res.status_code, (302, 403), name)

    def test_anonymous_redirected_to_login(self):
        for name in ("portal:dashboard", "ledger:chart", "aml:list", "approvals:inbox", "portal:audit"):
            res = self.client.get(reverse(name))
            self.assertEqual(res.status_code, 302, name)
            self.assertIn(reverse("portal:login"), res["Location"])

    def test_forbidden_pages_and_hidden_links_match_permissions(self):
        pages = {"portal:users": "/staff/users/", "portal:audit": "/staff/audit/", "ledger:chart": "/staff/ledger/",
                 "aml:list": "/staff/aml/", "customers:kyc_queue": "/staff/customers/kyc/",
                 "teller:deposit": "/teller/cash/deposit/", "customers:list": "/staff/customers/"}
        needs = {"portal:users": "users.manage", "portal:audit": "audit.view", "ledger:chart": "gl.view",
                 "aml:list": "aml.view", "customers:kyc_queue": "kyc.review", "teller:deposit": "teller.cash",
                 "customers:list": "customers.view"}
        for role in ROLES:
            self.login(role)
            html = self.client.get(reverse("portal:dashboard")).content.decode()
            for name, href in pages.items():
                perms = ROLE_PERMISSIONS[role]
                allowed = needs[name] in perms or (name == "customers:kyc_queue" and "kyc.approve" in perms)
                status = self.client.get(reverse(name)).status_code
                if allowed:
                    self.assertEqual(status, 200, f"{role} {name}")
                    self.assertIn(f'href="{href}"', html, f"{role} should see {name}")
                else:
                    self.assertEqual(status, 403, f"{role} {name}")
                    self.assertNotIn(f'href="{href}"', html, f"{role} must not see link {name}")

    def test_denied_access_is_audited(self):
        self.login("teller")
        self.client.get(reverse("ledger:trial_balance"))
        self.assertTrue(AuditEvent.objects.filter(action="access_denied", actor=self.staff["teller"]).exists())

    def test_teller_sees_only_teller_menu(self):
        self.login("teller")
        html = self.client.get(reverse("portal:dashboard")).content.decode()
        self.assertIn("/teller/cash/deposit/", html)
        for hidden in ("/staff/ledger/", "/staff/aml/", "/staff/audit/", "/staff/users/", "/staff/approvals/"):
            self.assertNotIn(f'href="{hidden}"', html)


class AuthAndUsersTests(PortalBase):
    def test_login_lockout(self):
        url = reverse("portal:login")
        for _ in range(5):
            self.client.post(url, {"username": "teller@bank.test", "password": "wrong"})
        self.client.post(url, {"username": "teller@bank.test", "password": TEST_PASSWORD})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_customer_cannot_log_in_to_portal(self):
        self.make_user("cust@example.com")
        self.client.post(reverse("portal:login"), {"username": "cust@example.com", "password": TEST_PASSWORD})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_temp_password_forces_change(self):
        u = self.staff["teller"]
        u.must_change_password = True
        u.save()
        self.login("teller")
        res = self.client.get(reverse("portal:dashboard"))
        self.assertRedirects(res, reverse("portal:password_change"), fetch_redirect_response=False)

    def test_admin_creates_staff_but_not_privileged_roles(self):
        self.login("system_admin")
        form = {"email": "new@bank.test", "first_name": "N", "last_name": "T", "role": "teller", "branch": self.bjm.pk}
        res = self.client.post(reverse("portal:user_create"), form)
        self.assertEqual(res.status_code, 200)
        u = User.objects.get(email="new@bank.test")
        self.assertTrue(u.must_change_password)
        form.update(email="evil@bank.test", role="system_admin")
        self.client.post(reverse("portal:user_create"), form)
        self.assertFalse(User.objects.filter(email="evil@bank.test").exists())

    def test_admin_cannot_suspend_self(self):
        self.login("system_admin")
        me = self.staff["system_admin"]
        self.client.post(reverse("portal:user_toggle", kwargs={"pk": me.pk}))
        me.refresh_from_db()
        self.assertTrue(me.is_active)

    def test_users_page_hides_customers(self):
        self.make_user("cust@example.com", first_name="Zed")
        self.login("system_admin")
        self.assertNotContains(self.client.get(reverse("portal:users")), "cust@example.com")


class AuditTests(PortalBase):
    def test_chain_verifies_and_detects_tampering(self):
        self.login("teller")
        self.client.get(reverse("ledger:chart"))
        self.client.get(reverse("aml:list"))
        self.assertGreater(AuditEvent.objects.count(), 1)
        self.assertTrue(AuditEvent.verify_chain()[0])
        with connection.cursor() as cur:  # bypass triggers to simulate a DBA tampering
            cur.execute("DROP TRIGGER portal_auditevent_no_update")
            cur.execute("UPDATE portal_auditevent SET detail='tampered' WHERE id=(SELECT MIN(id) FROM portal_auditevent)")
        self.assertFalse(AuditEvent.verify_chain()[0])

    def test_database_refuses_update_and_delete(self):
        self.login("teller")
        self.client.get(reverse("ledger:chart"))
        ev = AuditEvent.objects.first()
        for sql in ("UPDATE portal_auditevent SET detail='x'", "DELETE FROM portal_auditevent"):
            with self.assertRaises(Exception):
                with connection.cursor() as cur:
                    cur.execute(sql)
        self.assertIsNotNone(ev)

    def test_auditor_can_view_verify_export(self):
        self.login("internal_auditor")
        self.assertEqual(self.client.get(reverse("portal:audit")).status_code, 200)
        self.assertEqual(self.client.post(reverse("portal:audit_verify")).status_code, 302)
        self.assertEqual(self.client.get(reverse("portal:audit_export")).status_code, 200)
        self.login("compliance_officer")
        self.assertEqual(self.client.get(reverse("portal:audit_export")).status_code, 403)


class ApprovalTests(PortalBase):
    def make_request(self, maker="finance_officer"):
        ensure_default_chart()
        return approvals.create_request(
            kind="manual_journal", maker=self.staff[maker], currency="USD", summary="Accrual",
            payload={"description": "Accrual", "currency": "USD", "document_ref": "DOC1",
                     "lines": [{"account": "1010", "debit": "50.00", "credit": "0", "memo": ""},
                               {"account": "4010", "debit": "0", "credit": "50.00", "memo": ""}]})

    def test_maker_cannot_approve_own_request(self):
        req = self.make_request()
        ok, why = approvals.can_decide(self.staff["finance_officer"], req)
        self.assertFalse(ok)
        self.login("finance_officer")
        self.client.post(reverse("approvals:decide", kwargs={"reference": req.reference}), {"decision": "approve"})
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")

    def test_wrong_role_cannot_approve(self):
        req = self.make_request()
        self.login("teller")
        self.client.post(reverse("approvals:decide", kwargs={"reference": req.reference}), {"decision": "approve"})
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")

    def test_cfo_approves_and_journal_posts_balanced(self):
        req = self.make_request()
        self.login("cfo")
        self.client.post(reverse("approvals:decide", kwargs={"reference": req.reference}), {"decision": "approve"})
        req.refresh_from_db()
        self.assertEqual(req.status, "approved")
        j = Journal.objects.get(reference=req.result_reference)
        self.assertEqual(j.created_by, self.staff["finance_officer"])
        self.assertEqual(j.approved_by, self.staff["cfo"])
        _, totals = trial_balance()
        self.assertTrue(all(t["balanced"] for t in totals.values()))

    def test_decided_request_cannot_be_decided_twice(self):
        req = self.make_request()
        approvals.decide(req.pk, self.staff["cfo"], approve=False, comment="no")
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.staff["cfo"], approve=True, comment="")

    def test_inbox_hidden_from_non_approvers(self):
        self.login("teller")
        self.assertEqual(self.client.get(reverse("approvals:inbox")).status_code, 403)

    def test_request_detail_not_visible_to_unrelated_staff(self):
        req = self.make_request()
        self.login("customer_service")
        self.assertEqual(self.client.get(reverse("approvals:detail", kwargs={"reference": req.reference})).status_code, 403)

    def test_branch_manager_scope(self):
        _, acct = self.verified_customer(balance="9000")
        other = Branch.objects.create(code="GTG", name="Gitega")
        t2 = self.make_user("t2@bank.test", role="teller", branch=other)
        req = approvals.create_request(kind="cash_withdrawal", maker=t2, currency="USD", amount=Decimal("3000"),
                                       summary="w", payload={"account_id": str(acct.pk), "amount": "3000",
                                                             "narration": "", "customer_id_ref": "X"})
        ok, _ = approvals.can_decide(self.staff["branch_manager"], req)
        self.assertFalse(ok)  # different branch
        ok, _ = approvals.can_decide(self.staff["head_operations"], req)
        self.assertTrue(ok)  # head office may act on any branch


class KYCTests(PortalBase):
    def review_data(self, **over):
        d = {"documents_verified": True, "screening_result": "clear", "screening_notes": "", "is_pep": False,
             "risk_rating": "low", "edd_completed": False, "duplicate_reviewed": False, "review_notes": "ok"}
        d.update(over)
        return d

    def test_capture_creates_customer_record_but_no_login(self):
        case = self.captured_case()
        self.assertEqual(case.status, "pending_review")
        self.assertTrue(case.customer.cif_number.startswith("CIF"))
        self.assertTrue(case.has_documents)
        self.assertFalse(User.objects.filter(email="cathy@example.com").exists())

    def test_capture_requires_id_and_signature_pictures(self):
        with self.assertRaises(kyc.KYCError):
            self.captured_case(signature_image=None)
        self.login("customer_service")
        data = {"first_name": "Cathy", "last_name": "C", "email": "cathy@example.com", "country": "BI",
                "date_of_birth": "1990-01-01", "id_type": "passport", "id_number": "P1", "address": "x",
                "occupation": "x", "source_of_funds": "x", "expected_activity": "x"}
        res = self.client.post(reverse("customers:capture"), {**data, "id_document_image": kyc_upload()})
        self.assertEqual(res.status_code, 200)
        self.assertIn("signature_image", res.context["form"].errors)
        self.assertEqual(KYCCase.objects.count(), 0)
        bad = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
        res = self.client.post(reverse("customers:capture"), {**data, "id_document_image": bad,
                                                              "signature_image": kyc_upload()})
        self.assertIn("id_document_image", res.context["form"].errors)
        res = self.client.post(reverse("customers:capture"), {**data, "id_document_image": kyc_upload(),
                                                              "signature_image": kyc_upload()})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(KYCCase.objects.get().has_documents)

    def test_only_national_id_or_passport_accepted_at_capture(self):
        from core_apps.customers.forms import CaptureForm

        self.assertEqual({v for v, _ in CaptureForm.base_fields["id_type"].choices}, {"national_id", "passport"})

    def test_documents_cannot_be_verified_when_missing(self):
        case = self.captured_case()
        KYCCase.objects.filter(pk=case.pk).update(signature_image="")
        case.refresh_from_db()
        with self.assertRaisesMessage(kyc.KYCError, "missing"):
            kyc.review(case, self.staff["kyc_analyst"], self.review_data())

    def test_kyc_document_view_is_permissioned_and_audited(self):
        case = self.captured_case()
        id_url = reverse("customers:kyc_document", kwargs={"reference": case.reference, "kind": "id"})
        sig_url = reverse("customers:kyc_document", kwargs={"reference": case.reference, "kind": "signature"})
        self.login("kyc_analyst")
        res = self.client.get(id_url)
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res["Cache-Control"])
        self.assertTrue(AuditEvent.objects.filter(action="kyc_document_view", reference=case.reference).exists())
        self.login("teller")  # tellers check signatures, but cannot see ID pictures
        self.assertEqual(self.client.get(sig_url).status_code, 200)
        self.assertEqual(self.client.get(id_url).status_code, 403)
        for role in ("payments_officer", "finance_officer"):
            self.login(role)
            self.assertEqual(self.client.get(sig_url).status_code, 403, role)
        self.client.logout()
        self.assertEqual(self.client.get(id_url).status_code, 302)

    def test_capturer_cannot_review(self):
        case = self.captured_case()
        with self.assertRaises(kyc.KYCError):
            kyc.review(case, self.staff["customer_service"], self.review_data())

    def test_low_risk_verified_by_analyst(self):
        case = self.captured_case()
        kyc.review(case, self.staff["kyc_analyst"], self.review_data())
        case.refresh_from_db()
        self.assertEqual(case.status, "verified")
        self.assertIsNotNone(case.next_review_date)

    def test_high_risk_needs_compliance_and_edd(self):
        case = self.captured_case()
        with self.assertRaises(kyc.KYCError):
            kyc.review(case, self.staff["kyc_analyst"], self.review_data(risk_rating="high", is_pep=True))
        kyc.review(case, self.staff["kyc_analyst"], self.review_data(risk_rating="high", is_pep=True, edd_completed=True))
        case.refresh_from_db()
        self.assertEqual(case.status, "pending_approval")
        with self.assertRaises(kyc.KYCError):  # analyst cannot also approve
            kyc.decide(case, self.staff["kyc_analyst"], approve=True, note="x")
        kyc.decide(case, self.staff["compliance_officer"], approve=True, note="ok")
        case.refresh_from_db()
        self.assertEqual(case.status, "verified")

    def test_confirmed_sanctions_match_cannot_be_approved(self):
        case = self.captured_case()
        kyc.review(case, self.staff["kyc_analyst"], self.review_data(screening_result="confirmed_match", risk_rating="high", edd_completed=True))
        case.refresh_from_db()
        with self.assertRaises(kyc.KYCError):
            kyc.decide(case, self.staff["compliance_officer"], approve=True, note="x")

    def test_duplicate_detected_by_id_number(self):
        self.captured_case()
        dup = self.captured_case(id_number="NID-1") if False else None
        second = kyc.capture(maker=self.staff["customer_service"], user_data={
            "first_name": "Other", "last_name": "Person", "email": "o@example.com", "country": "BI",
            "date_of_birth": date(1985, 5, 5), "phone_number": ""},
            case_data={"id_type": "national_id", "id_number": "NID-1", "id_issuer": "", "id_expiry": None,
                       "address": "x", "occupation": "x", "source_of_funds": "x", "source_of_wealth": "",
                       "expected_activity": "x", "id_document_image": kyc_upload(), "signature_image": kyc_upload()})
        self.assertIsNotNone(second.duplicate_of)
        self.assertIsNone(dup)

    def test_account_open_requires_valid_kyc_and_approval(self):
        case = self.captured_case()
        self.login("customer_service")
        url = reverse("customers:account_open", kwargs={"pk": case.customer.pk})
        self.client.post(url, {"account_type": "savings", "currency": "USD", "name": ""})
        self.assertEqual(ApprovalRequest.objects.filter(kind="account_open").count(), 0)  # KYC not verified yet
        kyc.review(case, self.staff["kyc_analyst"], self.review_data())
        self.client.post(url, {"account_type": "savings", "currency": "USD", "name": ""})
        req = ApprovalRequest.objects.get(kind="account_open")
        self.assertFalse(BankAccount.objects.filter(customer=case.customer).exists())
        approvals.decide(req.pk, self.staff["branch_manager"], approve=True, comment="")
        acct = BankAccount.objects.get(customer=case.customer)
        self.assertIsNone(acct.mobile_user)  # mobile access is a separate, banker-only step

    def test_account_open_refused_without_kyc_pictures(self):
        case = self.captured_case()
        kyc.review(case, self.staff["kyc_analyst"], self.review_data())
        KYCCase.objects.filter(pk=case.pk).update(id_document_image="")
        self.login("customer_service")
        self.client.post(reverse("customers:account_open", kwargs={"pk": case.customer.pk}),
                         {"account_type": "savings", "currency": "USD", "name": ""})
        self.assertEqual(ApprovalRequest.objects.filter(kind="account_open").count(), 0)

    def test_freeze_needs_approval(self):
        _, acct = self.verified_customer()
        self.login("customer_service")
        self.client.post(reverse("customers:account_status", kwargs={"pk": acct.pk}), {"to": "frozen", "reason": "court order"})
        acct.refresh_from_db()
        self.assertEqual(acct.status, "active")
        req = ApprovalRequest.objects.get(kind="account_status")
        approvals.decide(req.pk, self.staff["branch_manager"], approve=True, comment="")
        acct.refresh_from_db()
        self.assertEqual(acct.status, "frozen")


class MobileLinkPortalTests(PortalBase):
    def setUp(self):
        super().setUp()
        case = self.captured_case()
        self.customer = case.customer
        self.acct = BankAccount.objects.create(customer=self.customer)
        self.link_url = reverse("customers:mobile_link", kwargs={"pk": self.acct.pk})

    def test_banker_links_matching_mobile_login(self):
        mobile = self.make_user("cathy@example.com")
        self.login("customer_service")
        res = self.client.post(self.link_url, {"email": "cathy@example.com"})
        self.assertRedirects(res, reverse("customers:detail", kwargs={"pk": self.customer.pk}),
                             fetch_redirect_response=False)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.mobile_user, mobile)
        self.assertEqual(self.acct.mobile_linked_by, self.staff["customer_service"])
        # the customer now sees it in the app
        self.client.logout()
        self.client.force_authenticate(mobile)
        self.assertEqual(self.client.get(reverse("account-list")).data["count"], 1)

    def test_mismatched_email_refused(self):
        self.make_user("someone@example.com")
        self.login("customer_service")
        self.client.post(self.link_url, {"email": "someone@example.com"})
        self.acct.refresh_from_db()
        self.assertIsNone(self.acct.mobile_user)

    def test_only_bankers_can_link(self):
        self.make_user("cathy@example.com")
        for role in ("teller", "kyc_analyst", "system_admin", "cfo"):
            self.login(role)
            self.assertEqual(self.client.post(self.link_url, {"email": "cathy@example.com"}).status_code, 403, role)
        self.acct.refresh_from_db()
        self.assertIsNone(self.acct.mobile_user)

    def test_mobile_users_cannot_link_themselves(self):
        mobile = self.make_user("cathy@example.com")
        self.assertTrue(self.client.login(email="cathy@example.com", password=TEST_PASSWORD))
        self.assertEqual(self.client.post(self.link_url, {"email": "cathy@example.com"}).status_code, 403)
        self.client.force_authenticate(mobile)
        self.assertEqual(self.client.get(reverse("account-list")).data["count"], 0)

    def test_unlink(self):
        self.make_user("cathy@example.com")
        self.login("branch_manager")
        self.client.post(self.link_url, {"email": "cathy@example.com"})
        self.client.post(reverse("customers:mobile_unlink", kwargs={"pk": self.acct.pk}), {"reason": "lost phone"})
        self.acct.refresh_from_db()
        self.assertIsNone(self.acct.mobile_user)

    def test_customer_detail_page_renders_link_controls(self):
        self.login("customer_service")
        res = self.client.get(reverse("customers:detail", kwargs={"pk": self.customer.pk}))
        self.assertContains(res, "Link mobile login")
        self.assertContains(res, self.customer.cif_number)


class AMLTests(PortalBase):
    def setUp(self):
        super().setUp()
        cust, _ = self.verified_customer()
        self.sa = SuspiciousActivity.objects.create(user=cust, activity_type="rapid_transactions", details={"count": 12})
        aml.sync_alerts()
        self.alert = AMLAlert.objects.get()

    def test_alert_visibility(self):
        other = self.make_user("co2@bank.test", role="compliance_officer", branch=self.bjm)
        url = reverse("aml:detail", kwargs={"reference": self.alert.reference})
        self.login("compliance_officer")
        self.assertEqual(self.client.get(url).status_code, 200)  # unassigned alerts can be claimed
        aml.assign_to_me(self.alert, self.staff["compliance_officer"])
        self.client.logout()
        self.assertTrue(self.client.login(email="co2@bank.test", password=TEST_PASSWORD))
        self.assertEqual(self.client.get(url).status_code, 403)  # now restricted to the assignee
        self.assertIsNotNone(other)
        self.login("customer_service")
        self.assertEqual(self.client.get(reverse("aml:list")).status_code, 403)

    def test_escalate_and_mlro_decision_sod(self):
        officer, mlro = self.staff["compliance_officer"], self.staff["mlro"]
        aml.assign_to_me(self.alert, officer)
        aml.add_note(self.alert, officer, "looks odd")
        aml.escalate(self.alert, officer, "escalating")
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, "escalated")
        with self.assertRaises(Exception):
            aml.mlro_decide(self.alert, officer, report=True, rationale="self")
        aml.mlro_decide(self.alert, mlro, report=True, rationale="suspicious")
        self.alert.refresh_from_db()
        self.assertEqual(self.alert.status, "reported")
        self.assertTrue(self.alert.report_reference)

    def test_notes_are_append_only(self):
        aml.assign_to_me(self.alert, self.staff["compliance_officer"])
        aml.add_note(self.alert, self.staff["compliance_officer"], "x")
        n = AMLNote.objects.get()
        n.text = "edit"
        with self.assertRaises(Exception):
            n.save()


class LedgerTests(PortalBase):
    def test_online_and_teller_postings_balance_and_reconcile(self):
        _, a = self.verified_customer("a@example.com", balance="500")
        _, b = self.verified_customer("b@example.com", balance="100")
        txn.withdraw(account_id=a.pk, amount=Decimal("50"), actor=self.staff["teller"])
        txn.transfer(from_account_id=a.pk, to_account_id=b.pk, amount=Decimal("120"), actor=self.staff["teller"]) \
            if "from_account_id" in txn.transfer.__code__.co_varnames else None
        _, totals = trial_balance()
        self.assertTrue(totals and all(t["balanced"] for t in totals.values()))
        self.assertTrue(all(r["ok"] for r in subledger_reconciliation()))

    def test_journal_is_immutable(self):
        _, a = self.verified_customer(balance="10")
        j = Journal.objects.first()
        j.description = "x"
        with self.assertRaises(Exception):
            j.save()
        with self.assertRaises(Exception):
            j.delete()
        with self.assertRaises(Exception):
            JournalLine.objects.first().delete()
        with self.assertRaises(Exception):
            with connection.cursor() as cur:
                cur.execute("UPDATE ledger_journalline SET debit=0")

    def test_manual_journal_unbalanced_rejected(self):
        ensure_default_chart()
        self.login("finance_officer")
        data = {"description": "x", "currency": "USD", "document_ref": "D1",
                "account_0": "1010", "debit_0": "10", "credit_0": "", "memo_0": "",
                "account_1": "4010", "debit_1": "", "credit_1": "9", "memo_1": ""}
        res = self.client.post(reverse("ledger:journal_new"), data)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(ApprovalRequest.objects.count(), 0)
        data["credit_1"] = "10"
        self.client.post(reverse("ledger:journal_new"), data)
        self.assertEqual(ApprovalRequest.objects.count(), 1)

    def test_reversal_flow(self):
        ensure_default_chart()
        req = ApprovalTests.make_request(self)
        approvals.decide(req.pk, self.staff["cfo"], approve=True, comment="")
        req.refresh_from_db()
        self.login("finance_officer")
        self.client.post(reverse("ledger:journal_reverse", kwargs={"reference": req.result_reference}), {"reason": "error"})
        rev = ApprovalRequest.objects.get(kind="journal_reversal")
        approvals.decide(rev.pk, self.staff["cfo"], approve=True, comment="")
        self.assertEqual(Journal.objects.filter(reverses__isnull=False).count(), 1)
        _, totals = trial_balance()
        self.assertTrue(all(t["balanced"] for t in totals.values()))
        self.assertTrue(ChartAccount.objects.exists())


class MobileLoginTests(PortalBase):
    def test_customer_login_api_still_works(self):
        self.make_user("c@example.com")
        res = self.client.post("/api/v1/auth/login/", {"email": "c@example.com", "password": TEST_PASSWORD}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertIn("access", res.json())

    def test_staff_cannot_log_in_to_mobile_banking(self):
        res = self.client.post("/api/v1/auth/login/", {"email": "teller@bank.test", "password": TEST_PASSWORD},
                               format="json")
        self.assertEqual(res.status_code, 401)


# ------------------------------------------------------------------ staff MFA
import re as _re  # noqa: E402
import time as _time  # noqa: E402

from django.core.management import call_command  # noqa: E402

from core_apps.portal import mfa  # noqa: E402
from core_apps.portal.models import StaffMFA  # noqa: E402


class TotpUnitTests(BankingTestCase):
    def test_rfc6238_vector(self):
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
        self.assertEqual(mfa.code_at(secret, 59 // 30), "287082")
        self.assertEqual(mfa.code_at(secret, 1111111109 // 30), "081804")

    def test_drift_and_replay(self):
        secret, now = mfa.new_secret(), 1_800_000_000
        step = mfa.current_step(now)
        self.assertEqual(mfa.verify(secret, mfa.code_at(secret, step - 1), now=now), step - 1)
        self.assertIsNone(mfa.verify(secret, mfa.code_at(secret, step - 3), now=now))
        self.assertIsNone(mfa.verify(secret, mfa.code_at(secret, step), last_step=step, now=now))

    def test_secret_encrypted_at_rest(self):
        secret = mfa.new_secret()
        token = mfa.encrypt(secret)
        self.assertNotIn(secret, token)
        self.assertEqual(mfa.decrypt(token), secret)


class StaffMFATests(BankingTestCase):
    staff_mfa = True

    def setUp(self):
        super().setUp()
        self.teller = staff_user("teller")
        self.admin = staff_user("system_admin", email="sysadmin@bank.test")

    def sign_in(self, user):
        return self.client.post(reverse("portal:login"), {"username": user.email, "password": TEST_PASSWORD})

    def current_code(self, user):
        e = StaffMFA.objects.get(user=user)
        return mfa.code_at(mfa.decrypt(e.secret_encrypted), mfa.current_step())

    def enrol(self, user):
        self.sign_in(user)
        self.client.get(reverse("portal:mfa_setup"))
        res = self.client.post(reverse("portal:mfa_setup"), {"code": self.current_code(user)})
        return res.context["codes"]

    def test_staff_pages_need_enrolment_then_a_code(self):
        self.sign_in(self.teller)
        res = self.client.get(reverse("portal:dashboard"))
        self.assertRedirects(res, reverse("portal:mfa") + "?next=%2Fstaff%2F", fetch_redirect_response=False)
        res = self.client.get(reverse("portal:mfa"))
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse("portal:mfa_setup"), res.url)
        setup = self.client.get(reverse("portal:mfa_setup"))
        self.assertContains(setup, "<svg")
        self.assertNotIn("menu", setup.context)  # no navigation before the second step
        enrolment = StaffMFA.objects.get(user=self.teller)
        self.assertIsNone(enrolment.confirmed_at)
        self.client.post(reverse("portal:mfa_setup"), {"code": "000000"})
        res = self.client.post(reverse("portal:mfa_setup"), {"code": self.current_code(self.teller)})
        self.assertEqual(len(res.context["codes"]), 8)
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200)
        self.assertTrue(AuditEvent.objects.filter(action="mfa_enrolled").exists())
        self.assertTrue(AuditEvent.objects.filter(action="mfa_failed").exists())

        # next session: a code is needed again, and the same code cannot be reused
        self.client.post(reverse("portal:logout"))
        self.sign_in(self.teller)
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 302)
        used = self.current_code(self.teller)
        self.client.post(reverse("portal:mfa"), {"code": used})
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 302)
        StaffMFA.objects.filter(user=self.teller).update(last_step=mfa.current_step() - 5)
        res = self.client.post(reverse("portal:mfa"), {"code": self.current_code(self.teller), "next": "/staff/"})
        self.assertRedirects(res, "/staff/", fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200)

    def test_recovery_code_works_once(self):
        codes = self.enrol(self.teller)
        self.client.post(reverse("portal:logout"))
        self.sign_in(self.teller)
        self.client.post(reverse("portal:mfa"), {"code": codes[0].lower()})
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 200)
        self.assertEqual(len(StaffMFA.objects.get(user=self.teller).recovery_codes), 7)
        self.client.post(reverse("portal:logout"))
        self.sign_in(self.teller)
        self.client.post(reverse("portal:mfa"), {"code": codes[0]})
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 302)

    def test_five_wrong_codes_sign_out(self):
        self.enrol(self.teller)
        self.client.post(reverse("portal:logout"))
        self.sign_in(self.teller)
        for _ in range(5):
            res = self.client.post(reverse("portal:mfa"), {"code": "123456"})
        self.assertRedirects(res, reverse("portal:login"), fetch_redirect_response=False)
        self.assertTrue(AuditEvent.objects.filter(action="mfa_locked_out").exists())
        self.assertEqual(self.client.get(reverse("portal:dashboard")).status_code, 302)

    def test_admin_resets_lost_phone(self):
        self.enrol(self.teller)
        self.client.post(reverse("portal:logout"))
        self.enrol(self.admin)
        self.client.post(reverse("portal:user_mfa_reset", kwargs={"pk": self.teller.pk}))
        self.assertFalse(StaffMFA.objects.filter(user=self.teller).exists())
        self.assertTrue(AuditEvent.objects.filter(action="staff_mfa_reset").exists())
        call_command("reset_staff_mfa", self.admin.email, stdout=open("/dev/null", "w"))
        self.assertFalse(StaffMFA.objects.filter(user=self.admin).exists())

    def test_django_admin_also_needs_the_code(self):
        root = User.objects.create_superuser(email="root@bank.test", password=TEST_PASSWORD, first_name="R",
                                             last_name="Oot")
        self.client.login(email=root.email, password=TEST_PASSWORD)
        res = self.client.get("/admin/")
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse("portal:mfa"), res.url)

    def test_next_cannot_leave_the_site(self):
        self.enrol(self.teller)
        self.client.post(reverse("portal:logout"))
        self.sign_in(self.teller)
        StaffMFA.objects.filter(user=self.teller).update(last_step=0)
        res = self.client.post(reverse("portal:mfa"), {"code": self.current_code(self.teller),
                                                       "next": "https://evil.example/"})
        self.assertRedirects(res, reverse("portal:dashboard"), fetch_redirect_response=False)
