import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from core_apps.approvals import services as approvals
from core_apps.approvals.models import ApprovalRequest
from core_apps.common.testing import TEST_PASSWORD, BankingTestCase, open_account, staff_user
from core_apps.ledger.models import Journal
from core_apps.portal.models import AuditEvent
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch

from . import iso20022 as iso
from .iso20022 import common, pacs002
from .models import Payment, SwiftMessage

OUTBOX = tempfile.mkdtemp(prefix="marov-swift-outbox-")


def incoming_xml(*, account="1234567890", amount="250.00", ccy="USD", bic="MAROBIBI", e2e="INV-2026-77",
                 uetr="8a562c67-ca16-48ba-b074-65581be6f001", msg_id="DEUTDEFF20261208A1", nb="1", wrap=False):
    doc = f"""<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08">
 <FIToFICstmrCdtTrf>
  <GrpHdr><MsgId>{msg_id}</MsgId><CreDtTm>2026-12-08T09:30:00+00:00</CreDtTm><NbOfTxs>{nb}</NbOfTxs>
   <SttlmInf><SttlmMtd>INDA</SttlmMtd></SttlmInf></GrpHdr>
  <CdtTrfTxInf>
   <PmtId><InstrId>DE-1</InstrId><EndToEndId>{e2e}</EndToEndId><UETR>{uetr}</UETR></PmtId>
   <IntrBkSttlmAmt Ccy="{ccy}">{amount}</IntrBkSttlmAmt><IntrBkSttlmDt>2026-12-08</IntrBkSttlmDt>
   <InstdAmt Ccy="{ccy}">{amount}</InstdAmt><ChrgBr>SHAR</ChrgBr>
   <InstgAgt><FinInstnId><BICFI>DEUTDEFF</BICFI></FinInstnId></InstgAgt>
   <InstdAgt><FinInstnId><BICFI>{bic}</BICFI></FinInstnId></InstdAgt>
   <Dbtr><Nm>Hans Muller GmbH</Nm><PstlAdr><Ctry>DE</Ctry><AdrLine>Hauptstrasse 1</AdrLine></PstlAdr></Dbtr>
   <DbtrAcct><Id><IBAN>DE89370400440532013000</IBAN></Id></DbtrAcct>
   <DbtrAgt><FinInstnId><BICFI>DEUTDEFF</BICFI></FinInstnId></DbtrAgt>
   <CdtrAgt><FinInstnId><BICFI>{bic}</BICFI></FinInstnId></CdtrAgt>
   <Cdtr><Nm>Cathy Customer</Nm></Cdtr>
   <CdtrAcct><Id><Othr><Id>{account}</Id></Othr></Id></CdtrAcct>
   <RmtInf><Ustrd>Invoice 77</Ustrd></RmtInf>
  </CdtTrfTxInf>
 </FIToFICstmrCdtTrf>
</Document>"""
    if wrap:
        doc = ('<Envelope><AppHdr xmlns="urn:iso:std:iso:20022:tech:xsd:head.001.001.02"><MsgDefIdr>pacs.008.001.08'
               '</MsgDefIdr></AppHdr>' + doc + "</Envelope>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + doc).encode()


class Iso20022Tests(BankingTestCase):
    def test_build_then_parse_round_trip(self):
        tx = iso.CreditTransfer(
            instruction_id="PAY1", end_to_end_id="E2E", uetr="11111111-2222-4333-8444-555555555555",
            amount=Decimal("1234.50"), currency="USD", settlement_date=date(2026, 12, 9), charge_bearer="DEBT",
            instructing_agent_bic="MAROBIBI", instructed_agent_bic="CITIUS33",
            debtor=iso.Party(name="Cathy Customer", country="BI", account="1234567890", agent_bic="MAROBIBI"),
            creditor=iso.Party(name="ACME Ltd", country="GB", account="GB82WEST12345698765432", account_is_iban=True,
                               agent_bic="NWBKGB2L", address_lines=["1 High Street"]),
            remittance_info="Invoice 9")
        xml = iso.build(iso.Pacs008(message_id="M1", created_at="2026-12-09T10:00:00+00:00", transactions=[tx]))
        self.assertIn(b'xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08"', xml)
        self.assertIn(b'<IntrBkSttlmAmt Ccy="USD">1234.50</IntrBkSttlmAmt>', xml)
        back = iso.parse(xml)
        self.assertEqual(back.message_id, "M1")
        self.assertEqual(back.settlement_method, "INDA")
        t = back.transactions[0]
        self.assertEqual((t.amount, t.currency, t.charge_bearer), (Decimal("1234.50"), "USD", "DEBT"))
        self.assertEqual(t.creditor.account, "GB82WEST12345698765432")
        self.assertTrue(t.creditor.account_is_iban)
        self.assertEqual((t.debtor.agent_bic, t.creditor.agent_bic, t.instructed_agent_bic),
                         ("MAROBIBI", "NWBKGB2L", "CITIUS33"))

    def test_translate_explains_fields(self):
        sections = iso.translate(iso.parse(incoming_xml()))
        flat = {label: (value, why) for s in sections for label, value, why in s["rows"]}
        self.assertEqual(flat["Amount to settle"][0], "250.00 USD")
        self.assertEqual(flat["Payer name"][0], "Hans Muller GmbH")
        self.assertEqual(flat["Beneficiary account"][0], "1234567890")
        self.assertIn("Shared", flat["Charges"][1])
        self.assertIn("gpi", flat["UETR"][1])

    def test_parse_inside_envelope_with_app_header(self):
        self.assertEqual(iso.parse(incoming_xml(wrap=True)).message_id, "DEUTDEFF20261208A1")

    def test_refuses_dtd_and_entities(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd">]><d>&x;</d>'
        with self.assertRaisesMessage(iso.Pacs008Error, "DTD"):
            iso.parse(evil)

    def test_refuses_other_messages_and_bad_counts(self):
        with self.assertRaisesMessage(iso.Pacs008Error, "not a pacs.008"):
            iso.parse(b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.002.001.10"><FIToFIPmtStsRpt/></Document>')
        with self.assertRaisesMessage(iso.Pacs008Error, "not well-formed"):
            iso.parse(b"<Document>")
        with self.assertRaisesMessage(iso.Pacs008Error, "announces 2"):
            iso.parse(incoming_xml(nb="2"))
        with self.assertRaisesMessage(iso.Pacs008Error, "valid amount"):
            iso.parse(incoming_xml(amount="12,5"))

    def test_iban_and_bic_checks(self):
        self.assertTrue(iso.is_iban("GB82 WEST 1234 5698 7654 32"))
        self.assertFalse(iso.is_iban("GB83WEST12345698765432"))
        self.assertTrue(iso.is_bic("DEUTDEFF500"))
        self.assertFalse(iso.is_bic("DEUT1EFF"))


@override_settings(BANK_BIC="MAROBIBI", SWIFT_OUTBOX_DIR=OUTBOX)
class PaymentsBase(BankingTestCase):
    def setUp(self):
        super().setUp()
        self.ho = Branch.objects.create(code="HO", name="Head office", is_head_office=True)
        self.officer = staff_user("payments_officer", branch=self.ho)
        self.officer2 = staff_user("payments_officer", email="po2@bank.test", branch=self.ho)
        self.head_ops = staff_user("head_operations", branch=self.ho)
        self.customer = self.make_user("cust@example.com", first_name="Cathy", last_name="Customer")
        self.acct = open_account(self.customer, balance=Decimal("1000.00"))

    def login(self, user):
        self.client.force_authenticate(user=None)
        self.assertTrue(self.client.login(email=user.email, password=TEST_PASSWORD))

    def outgoing_data(self, **overrides):
        data = {"account_number": self.acct.account_number, "amount": "400.00", "creditor_name": "ACME Ltd",
                "creditor_account": "GB82 WEST 1234 5698 7654 32", "creditor_bic": "NWBKGB2L",
                "creditor_country": "GB", "creditor_address": "1 High Street\nLondon", "correspondent_bic": "",
                "charge_bearer": "SHAR", "remittance_info": "Invoice 9", "end_to_end_id": "CUST-REF-9",
                "purpose": "SUPP", "customer_instruction_ref": "PO-2026-001", "confirm_identity": "on",
                "settlement": "INDA", "nostro": ""}
        data.update(overrides)
        return data

    def prepare(self, **overrides):
        self.login(self.officer)
        res = self.client.post(reverse("payments:new"), self.outgoing_data(**overrides))
        payment = Payment.objects.get(direction="out")
        self.assertRedirects(res, reverse("payments:detail", kwargs={"reference": payment.reference}))
        return payment

    def approve(self, payment, user=None):
        req = ApprovalRequest.objects.get(reference=payment.approval_reference)
        with self.captureOnCommitCallbacks(execute=True):
            done = approvals.decide(req.pk, user or self.head_ops, approve=True)
        payment.refresh_from_db()
        return done

    def upload(self, data, name="in.xml"):
        self.login(self.officer)
        return self.client.post(reverse("payments:import"), {"file": SimpleUploadedFile(name, data)})



@override_settings(BANK_BIC="MAROBIBI", SWIFT_OUTBOX_DIR=OUTBOX)
class PaymentsWorkflowTests(PaymentsBase):
    # -- outgoing ------------------------------------------------------------
    def test_outgoing_needs_release_before_any_money_moves(self):
        payment = self.prepare()
        self.assertEqual(payment.status, Payment.Status.PENDING_RELEASE)
        self.assertEqual(payment.creditor_account, "GB82WEST12345698765432")
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertFalse(payment.messages.exists())
        # the officer can neither approve their own payment, nor approve at all
        req = ApprovalRequest.objects.get(reference=payment.approval_reference)
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.officer, approve=True)
        with self.assertRaises(approvals.ApprovalError):
            approvals.decide(req.pk, self.officer2, approve=True)

    def test_release_debits_posts_ledger_and_writes_outbox(self):
        payment = self.prepare()
        done = self.approve(payment)
        self.assertEqual(done.status, ApprovalRequest.Status.APPROVED)
        self.assertEqual(payment.status, Payment.Status.RELEASED)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("600.00"))
        txn = payment.transaction
        self.assertEqual((txn.transaction_type, txn.channel, txn.created_by), ("payment_out", "swift", self.officer))
        journal = Journal.objects.get(source_ref=txn.reference)
        self.assertEqual(journal.approved_by, self.head_ops)
        lines = {(l.account.code, l.debit, l.credit) for l in journal.lines.select_related("account")}
        self.assertEqual(lines, {("2010", Decimal("400.00"), Decimal("0")), ("1030", Decimal("0"), Decimal("400.00"))})
        message = payment.messages.get(msg_type="pacs.008")
        written = (Path(OUTBOX) / message.filename).read_text()
        self.assertEqual(written, message.xml)
        self.assertIn("<AppHdr", written)  # CBPR+ business application header around the Document
        self.assertEqual(iso.detect(written).header["to_bic"], "NWBKGB2L")
        msg = iso.parse(written)
        t = msg.transactions[0]
        self.assertEqual((t.amount, t.debtor.account, t.creditor.agent_bic, t.end_to_end_id, t.uetr),
                         (Decimal("400.00"), self.acct.account_number, "NWBKGB2L", "CUST-REF-9", payment.uetr))
        self.assertTrue(AuditEvent.objects.filter(action="payment_released", reference=payment.reference).exists())
        # the officer records the hand-over to SWIFT
        self.login(self.officer)
        self.client.post(reverse("payments:transmitted", kwargs={"reference": payment.reference}),
                         {"swift_ack_ref": "ACK-123"})
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.swift_ack_ref), (Payment.Status.TRANSMITTED, "ACK-123"))

    def test_correspondent_becomes_instructed_agent(self):
        payment = self.prepare(correspondent_bic="CITIUS33")
        t = iso.parse(payment.xml).transactions[0]
        self.assertEqual((t.instructed_agent_bic, t.creditor.agent_bic), ("CITIUS33", "NWBKGB2L"))

    def test_rejected_release_moves_nothing(self):
        payment = self.prepare()
        req = ApprovalRequest.objects.get(reference=payment.approval_reference)
        approvals.decide(req.pk, self.head_ops, approve=False, comment="Beneficiary not verified")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REJECTED)
        self.assertIn("Beneficiary not verified", payment.note)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))

    def test_release_fails_cleanly_when_funds_left_meanwhile(self):
        payment = self.prepare()
        self.acct.balance = Decimal("10.00")
        self.acct.save()
        done = self.approve(payment)
        self.assertEqual(done.status, ApprovalRequest.Status.FAILED)
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertFalse(payment.messages.exists())

    def test_form_validation(self):
        self.login(self.officer)
        res = self.client.post(reverse("payments:new"), self.outgoing_data(
            creditor_account="GB83WEST12345698765432", creditor_bic="BAD", creditor_name="Zoë <script>",
            amount="5000.00"))
        self.assertEqual(res.status_code, 200)
        errors = res.context["form"].errors
        self.assertIn("creditor_account", errors)
        self.assertIn("creditor_bic", errors)
        self.assertIn("creditor_name", errors)
        res = self.client.post(reverse("payments:new"), self.outgoing_data(amount="5000.00"))
        self.assertContains(res, "Insufficient funds")
        self.assertEqual(Payment.objects.count(), 0)

    # -- incoming ------------------------------------------------------------
    def test_incoming_import_credit_and_customer_history(self):
        res = self.upload(incoming_xml(account=self.acct.account_number))
        payment = Payment.objects.get(direction="in")
        self.assertRedirects(res, reverse("payments:detail", kwargs={"reference": payment.reference}))
        self.assertEqual((payment.status, payment.account), (Payment.Status.RECEIVED, self.acct))
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))  # nothing credited on import
        # importing the same file again is refused, so it can never be credited twice
        self.upload(incoming_xml(account=self.acct.account_number))
        self.assertEqual(Payment.objects.filter(direction="in").count(), 1)

        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING_CREDIT)
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.CREDITED)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1250.00"))
        lines = {(l.account.code, l.debit, l.credit)
                 for l in Journal.objects.get(source_ref=payment.transaction.reference).lines.select_related("account")}
        # INDA from the sender: we debit the sending bank's account with us (vostro, "due to banks")
        self.assertEqual(lines, {("2040", Decimal("250.00"), Decimal("0")), ("2010", Decimal("0"), Decimal("250.00"))})

        # the customer sees it in mobile banking as a credit from the bank's payments department
        self.client.logout()
        self.login_as(self.customer)
        row = self.client.get(reverse("transaction-list")).data["results"][0]
        self.assertEqual((row["transaction_type"], row["direction"]), ("payment_in", "credit"))
        self.assertEqual(row["performed_by"], "Bank payments department (SWIFT)")
        self.assertIn("Hans Muller GmbH", row["description"])

    def test_iban_of_our_account_is_matched(self):
        self.upload(incoming_xml(account=f"BI42000010000{self.acct.account_number}"))
        self.assertEqual(Payment.objects.get().account, self.acct)

    def test_unmatched_incoming_waits_for_officer(self):
        self.upload(incoming_xml(account="9999999999"))
        payment = Payment.objects.get()
        self.assertIsNone(payment.account)
        self.assertIn("No account of ours", payment.note)

    def test_import_refuses_payment_for_another_bank(self):
        res = self.upload(incoming_xml(bic="NWBKGB2L"))
        self.assertContains(res, "not for us")
        self.assertEqual(Payment.objects.count(), 0)
        self.assertTrue(AuditEvent.objects.filter(action="payment_import_refused").exists())

    def test_credit_refused_for_currency_mismatch(self):
        self.upload(incoming_xml(account=self.acct.account_number, ccy="EUR"))
        payment = Payment.objects.get()
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.RECEIVED)
        self.assertFalse(ApprovalRequest.objects.exists())

    # -- translate & download ---------------------------------------------------
    def test_translate_upload_stores_nothing(self):
        self.login(self.head_ops)
        res = self.client.post(reverse("payments:translate"),
                               {"file": SimpleUploadedFile("x.xml", incoming_xml()), "as": "html"})
        self.assertContains(res, "Hans Muller GmbH")
        self.assertContains(res, "Shared")
        self.assertEqual(Payment.objects.count(), 0)
        res = self.client.post(reverse("payments:translate"),
                               {"file": SimpleUploadedFile("x.xml", incoming_xml()), "as": "pdf"})
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertTrue(AuditEvent.objects.filter(action="payment_translated").exists())

    def test_downloads_are_audited(self):
        payment = self.prepare()
        auditor = staff_user("internal_auditor", branch=self.ho)
        self.login(auditor)
        res = self.client.get(reverse("payments:xml", kwargs={"reference": payment.reference}))
        self.assertEqual(res.content.decode(), payment.xml)
        res = self.client.get(reverse("payments:pdf", kwargs={"reference": payment.reference}))
        self.assertEqual(res["Content-Type"], "application/pdf")
        self.assertEqual(AuditEvent.objects.filter(action="payment_downloaded", actor=auditor).count(), 2)

    # -- roles -------------------------------------------------------------------
    def test_role_boundaries(self):
        teller = staff_user("teller", branch=self.ho)
        auditor = staff_user("internal_auditor", branch=self.ho)
        compliance = staff_user("compliance_officer", branch=self.ho)
        cases = [
            (teller, "payments:list", 403), (teller, "payments:translate", 403),
            (auditor, "payments:list", 200), (auditor, "payments:translate", 200), (auditor, "payments:new", 403),
            (compliance, "payments:list", 200), (compliance, "payments:import", 403),
            (self.head_ops, "payments:new", 403), (self.head_ops, "payments:import", 403),
            (self.head_ops, "payments:outbox", 200),
            (self.officer, "payments:new", 200), (self.officer, "payments:import", 200),
            (self.officer, "payments:outbox", 200),
        ]
        for user, name, expected in cases:
            self.login(user)
            self.assertEqual(self.client.get(reverse(name)).status_code, expected, (user.role, name))

    def test_head_of_operations_sees_payment_in_approval_inbox(self):
        payment = self.prepare()
        self.login(self.head_ops)
        res = self.client.get(reverse("approvals:inbox"))
        self.assertContains(res, payment.approval_reference)
        res = self.client.get(reverse("approvals:detail", kwargs={"reference": payment.approval_reference}))
        self.assertContains(res, reverse("payments:detail", kwargs={"reference": payment.reference}))


def status_report_xml(payment, status, reason="", msg_id="NWBKGB2L-STS-1", sender="NWBKGB2L"):
    rep = pacs002.StatusReport(message_id=msg_id, created_at="2026-12-09T08:00:00+00:00", items=[pacs002.TxStatus(
        original_message_id=payment.message_id, original_message_type="pacs.008.001.08",
        original_end_to_end_id=payment.end_to_end_id, original_uetr=payment.uetr, status=status, reason_code=reason,
        instructing_agent_bic=sender, instructed_agent_bic="MAROBIBI")])
    hdr = common.app_header(from_bic=sender, to_bic="MAROBIBI", biz_msg_id=msg_id, msg_def_id=pacs002.MSG_DEF,
                            created_at="2026-12-09T08:00:00+00:00")
    return common.envelope(pacs002.build_document(rep), hdr)


@override_settings(BANK_BIC="MAROBIBI", SWIFT_OUTBOX_DIR=OUTBOX)
class StatusReportTests(PaymentsBase):
    """pacs.002 in both directions, SWIFT message register and refunds."""

    def released(self):
        payment = self.prepare()
        self.approve(payment)
        return payment

    def test_transmit_through_message_marks_payment_sent(self):
        payment = self.released()
        message = payment.messages.get()
        self.login(self.officer)
        self.client.post(reverse("payments:message_transmitted", kwargs={"reference": message.reference}),
                         {"swift_ack_ref": "SAA-0001"})
        message.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(message.status, SwiftMessage.Status.TRANSMITTED)
        self.assertEqual((payment.status, payment.swift_ack_ref), (Payment.Status.TRANSMITTED, "SAA-0001"))
        self.assertEqual(self.client.get(reverse("payments:outbox")).context["items"].count(), 0)

    def test_accc_status_completes_outgoing_payment(self):
        payment = self.released()
        res = self.upload(status_report_xml(payment, "ACCC"), name="sts.xml")
        message = SwiftMessage.objects.get(direction="in")
        self.assertRedirects(res, reverse("payments:message", kwargs={"reference": message.reference}))
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.last_status_code), (Payment.Status.COMPLETED, "ACCC"))
        self.assertEqual(message.payment, payment)
        # the same file cannot be processed twice
        res = self.upload(status_report_xml(payment, "ACCC"), name="sts.xml")
        self.assertContains(res, "already")
        self.assertEqual(SwiftMessage.objects.filter(direction="in").count(), 1)

    def test_rejection_by_receiving_bank_then_refund(self):
        payment = self.released()
        self.upload(status_report_xml(payment, "RJCT", "AC04"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REJECTED_REMOTE)
        self.assertIn("Account closed", payment.last_status_reason)
        self.client.post(reverse("payments:refund", kwargs={"reference": payment.reference}))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUND_PENDING)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("600.00"))  # nothing back before approval
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.assertEqual(payment.messages.get(direction="in").status, SwiftMessage.Status.PROCESSED)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))
        refund = Transaction.objects.get(transaction_type="payment_in")
        lines = {(l.account.code, l.debit, l.credit)
                 for l in Journal.objects.get(source_ref=refund.reference).lines.select_related("account")}
        self.assertEqual(lines, {("1030", Decimal("400.00"), Decimal("0")), ("2010", Decimal("0"), Decimal("400.00"))})

    def test_unmatched_status_report_needs_action(self):
        payment = self.released()
        payment.uetr, payment.reference = "00000000-0000-4000-8000-000000000000", "PAYNOTOURS0000"
        payment.message_id = "NOT-OURS"
        self.upload(status_report_xml(payment, "ACCC", msg_id="X-1"))
        self.assertEqual(SwiftMessage.objects.get(direction="in").status, SwiftMessage.Status.NEEDS_ACTION)

    def test_credit_queues_accc_status_report_to_sender(self):
        self.upload(incoming_xml(account=self.acct.account_number))
        payment = Payment.objects.get(direction="in")
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual(payment.received_in.status, SwiftMessage.Status.PROCESSED)
        out = payment.messages.get(direction="out")
        self.assertEqual((out.msg_type, out.counterparty_bic), ("pacs.002", "DEUTDEFF"))
        item = pacs002.parse(out.xml).items[0]
        self.assertEqual((item.status, item.original_uetr, item.original_message_id),
                         ("ACCC", payment.uetr, "DEUTDEFF20261208A1"))
        self.assertTrue((Path(OUTBOX) / out.filename).exists())

    def test_decline_sends_rjct_and_moves_no_money(self):
        self.upload(incoming_xml(account="9999999999"))
        payment = Payment.objects.get(direction="in")
        self.client.post(reverse("payments:decline", kwargs={"reference": payment.reference}),
                         {"reason_code": "AC01", "reason_text": "No such account"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.DECLINED)
        item = pacs002.parse(payment.messages.get(direction="out").xml).items[0]
        self.assertEqual((item.status, item.reason_code), ("RJCT", "AC01"))
        self.assertEqual(payment.received_in.status, SwiftMessage.Status.PROCESSED)
        self.assertEqual(Transaction.objects.count(), 0)

    def test_translate_status_report_and_message_pages(self):
        payment = self.released()
        self.login(self.head_ops)
        res = self.client.post(reverse("payments:translate"), {
            "file": SimpleUploadedFile("s.xml", status_report_xml(payment, "RJCT", "RR04")), "as": "html"})
        self.assertContains(res, "Regulatory reason")
        message = payment.messages.get()
        self.assertContains(self.client.get(reverse("payments:messages")), message.reference)
        res = self.client.get(reverse("payments:message", kwargs={"reference": message.reference}))
        self.assertContains(res, "pacs.008.001.08")
        self.assertEqual(self.client.get(reverse("payments:message_xml", kwargs={"reference": message.reference}))
                         .content.decode(), message.xml)


from .iso20022 import cancellation, pacs004  # noqa: E402


def return_xml(payment, amount, reason="AC04", msg_id="NWBK-RTR-1", sender="NWBKGB2L"):
    ret = pacs004.PaymentReturn(message_id=msg_id, created_at="2026-12-10T08:00:00+00:00", items=[pacs004.ReturnTx(
        return_id="R1", original_message_id=payment.message_id, original_end_to_end_id=payment.end_to_end_id,
        original_uetr=payment.uetr, original_amount=payment.amount, returned_amount=Decimal(amount),
        currency=payment.currency, settlement_date=date(2026, 12, 10), instructing_agent_bic=sender,
        instructed_agent_bic="MAROBIBI", original_debtor=iso.Party(name=payment.debtor_name),
        original_creditor=iso.Party(name=payment.creditor_name), reason_code=reason)])
    return common.envelope(pacs004.build_document(ret), common.app_header(
        from_bic=sender, to_bic="MAROBIBI", biz_msg_id=msg_id, msg_def_id=pacs004.MSG_DEF,
        created_at="2026-12-10T08:00:00+00:00"))


def resolution_xml(payment, status, reason="", msg_id="NWBK-029-1", sender="NWBKGB2L"):
    res = cancellation.Resolution(assignment_id=msg_id, assigner_bic=sender, assignee_bic="MAROBIBI",
                                  created_at="2026-12-10T08:00:00+00:00", status=status,
                                  items=[cancellation.ResolutionTx(original_message_id=payment.message_id,
                                                                   original_end_to_end_id=payment.end_to_end_id,
                                                                   original_uetr=payment.uetr, status=status,
                                                                   reason_code=reason)])
    return common.envelope(cancellation.build_029(res), None)


def recall_xml(payment_uetr, msg_id="DEUT-056-1", reason="DUPL"):
    req = cancellation.CancellationRequest(
        assignment_id=msg_id, assigner_bic="DEUTDEFF", assignee_bic="MAROBIBI", created_at="2026-12-10T08:00:00+00:00",
        items=[cancellation.CancelTx(cancellation_id="C1", case_id="CASE-1", original_message_id="DEUTDEFF20261208A1",
                                     original_end_to_end_id="INV-2026-77", original_uetr=payment_uetr,
                                     original_amount=Decimal("250.00"), currency="USD", reason_code=reason)])
    return common.envelope(cancellation.build_056(req), None)


class ReturnsAndRecallsTests(PaymentsBase):
    def released(self, transmit=True):
        payment = self.prepare()
        self.approve(payment)
        if transmit:
            from . import services
            services.mark_transmitted(payment.messages.get(), user=self.officer, swift_ack_ref="ACK")
            payment.refresh_from_db()
        return payment

    def incoming(self, credit=True):
        self.upload(incoming_xml(account=self.acct.account_number))
        payment = Payment.objects.get(direction="in")
        if credit:
            self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                             {"account_number": self.acct.account_number, "confirm_name": "on"})
            payment.refresh_from_db()
            self.approve(payment)
        return payment

    def test_return_of_credited_incoming_debits_customer_and_sends_pacs004(self):
        payment = self.incoming()
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1250.00"))
        self.login(self.officer)
        self.client.post(reverse("payments:return", kwargs={"reference": payment.reference}),
                         {"reason_code": "BE01", "reason_text": "Name does not match"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.RETURN_PENDING)
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.RETURNED)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))
        out = payment.messages.get(msg_type="pacs.004")
        item = pacs004.parse(out.xml).items[0]
        self.assertEqual((item.returned_amount, item.reason_code, item.original_uetr, out.counterparty_bic),
                         (Decimal("250.00"), "BE01", payment.uetr, "DEUTDEFF"))

    def test_return_before_credit_moves_no_customer_money(self):
        payment = self.incoming(credit=False)
        self.client.post(reverse("payments:return", kwargs={"reference": payment.reference}),
                         {"reason_code": "AC01"})
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.RETURNED)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(payment.received_in.status, SwiftMessage.Status.PROCESSED)

    def test_incoming_return_of_our_payment_then_refund_net_amount(self):
        payment = self.released()
        self.upload(return_xml(payment, "390.00"))
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.return_amount), (Payment.Status.RETURNED_REMOTE, Decimal("390.00")))
        self.client.post(reverse("payments:refund", kwargs={"reference": payment.reference}))
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("990.00"))  # 1000 - 400 + 390 (charges kept by the other bank)

    def test_return_larger_than_payment_is_not_applied(self):
        payment = self.released()
        self.upload(return_xml(payment, "500.00"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.TRANSMITTED)

    def test_recall_refused_by_other_bank(self):
        payment = self.released()
        self.login(self.officer)
        self.client.post(reverse("payments:recall", kwargs={"reference": payment.reference}),
                         {"reason_code": "DUPL", "reason_text": "Sent twice"})
        payment.refresh_from_db()
        self.assertEqual(payment.cancellation_status, Payment.Cancellation.REQUESTED)
        req = cancellation.parse_056(payment.messages.get(msg_type="camt.056").xml)
        self.assertEqual((req.items[0].original_uetr, req.items[0].reason_code, req.assignee_bic),
                         (payment.uetr, "DUPL", "NWBKGB2L"))
        self.upload(resolution_xml(payment, "RJCR", "CUST"))
        payment.refresh_from_db()
        self.assertEqual(payment.cancellation_status, Payment.Cancellation.REFUSED)
        self.assertIn("refused", payment.note)

    def test_recall_accepted_then_return_arrives(self):
        payment = self.released()
        self.login(self.officer)
        self.client.post(reverse("payments:recall", kwargs={"reference": payment.reference}), {"reason_code": "FRAD"})
        self.upload(resolution_xml(payment, "CNCL"))
        self.upload(return_xml(payment, "400.00", reason="FOCR"))
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.cancellation_status),
                         (Payment.Status.RETURNED_REMOTE, Payment.Cancellation.ACCEPTED))

    def test_incoming_recall_refused_with_camt029(self):
        payment = self.incoming()
        self.upload(recall_xml(payment.uetr))
        payment.refresh_from_db()
        self.assertEqual(payment.cancellation_status, Payment.Cancellation.RECEIVED)
        self.client.post(reverse("payments:refuse_recall", kwargs={"reference": payment.reference}),
                         {"reason_code": "CUST", "reason_text": "Beneficiary does not agree"})
        payment.refresh_from_db()
        self.assertEqual(payment.cancellation_status, Payment.Cancellation.REFUSED)
        res = cancellation.parse_029(payment.messages.get(msg_type="camt.029").xml)
        self.assertEqual((res.status, res.items[0].reason_code, res.items[0].original_uetr), ("RJCR", "CUST", payment.uetr))
        self.assertEqual(payment.messages.get(msg_type="camt.056").status, SwiftMessage.Status.PROCESSED)

    def test_incoming_recall_accepted_by_returning(self):
        payment = self.incoming()
        self.upload(recall_xml(payment.uetr))
        self.client.post(reverse("payments:return", kwargs={"reference": payment.reference}), {"reason_code": "FOCR"})
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual((payment.status, payment.cancellation_status),
                         (Payment.Status.RETURNED, Payment.Cancellation.ACCEPTED))

    def test_translate_all_new_types(self):
        payment = self.released()
        self.login(self.head_ops)
        for data, text in [(return_xml(payment, "390.00"), "Amount returned"),
                           (resolution_xml(payment, "RJCR", "NOAS"), "No answer from the beneficiary"),
                           (recall_xml(payment.uetr, reason="FRAD"), "Fraudulent origin")]:
            res = self.client.post(reverse("payments:translate"), {"file": SimpleUploadedFile("m.xml", data), "as": "html"})
            self.assertContains(res, text)


from core_apps.ledger.models import ChartAccount  # noqa: E402

from .iso20022 import pacs009  # noqa: E402
from .models import CorrespondentAccount, StatementEntry  # noqa: E402


class Pacs009AndCorrespondentTests(PaymentsBase):
    def setUp(self):
        super().setUp()
        from core_apps.ledger.services import ensure_default_chart
        ensure_default_chart()
        ChartAccount.objects.create(code="1031", name="Nostro Citibank NY USD", category="asset")
        self.nostro = CorrespondentAccount.objects.create(
            kind="nostro", bic="CITIUS33", bank_name="Citibank NY", currency="USD", account_number="36001234",
            gl_code="1031", created_by=self.head_ops)
        self.dealer = staff_user("treasury_dealer", branch=self.ho)

    def journal_lines(self, ref):
        return {(l.account.code, l.debit, l.credit)
                for l in Journal.objects.get(source_ref=ref).lines.select_related("account")}

    def test_head_of_operations_adds_correspondent_others_only_view(self):
        self.login(self.head_ops)
        self.client.post(reverse("payments:correspondents"), {
            "kind": "vostro", "bic": "DEUTDEFF", "bank_name": "Deutsche Bank", "currency": "USD",
            "account_number": "0099887766", "gl_code": "2040"})
        self.assertTrue(CorrespondentAccount.objects.filter(kind="vostro", bic="DEUTDEFF").exists())
        self.login(self.officer)
        res = self.client.get(reverse("payments:correspondents"))
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.context["form"])
        self.assertEqual(self.client.post(reverse("payments:correspondents"), {"toggle": self.nostro.pk}).status_code, 403)

    def test_serial_payment_through_nostro_posts_to_its_gl(self):
        payment = self.prepare(nostro=self.nostro.pk)
        self.assertEqual(payment.instructed_agent_bic, "CITIUS33")
        self.approve(payment)
        self.assertEqual(self.journal_lines(payment.transaction.reference),
                         {("2010", Decimal("400.00"), Decimal("0")), ("1031", Decimal("0"), Decimal("400.00"))})

    def test_cover_payment_sends_pacs008_and_pacs009_cov(self):
        payment = self.prepare(nostro=self.nostro.pk, settlement="COVE")
        self.approve(payment)
        direct = payment.messages.get(msg_type="pacs.008")
        cover = payment.messages.get(msg_type="pacs.009")
        self.assertEqual((direct.counterparty_bic, cover.counterparty_bic), ("NWBKGB2L", "CITIUS33"))
        self.assertEqual(iso.parse(direct.xml).settlement_method, "COVE")
        tx = pacs009.parse(cover.xml).transactions[0]
        self.assertTrue(tx.is_cover)
        self.assertEqual((tx.uetr, tx.creditor_bic, tx.underlying.creditor.name), (payment.uetr, "NWBKGB2L", "ACME Ltd"))

    def test_cover_requires_nostro(self):
        self.login(self.officer)
        res = self.client.post(reverse("payments:new"), self.outgoing_data(settlement="COVE"))
        self.assertIn("nostro", res.context["form"].errors)

    def test_bank_transfer_by_treasury_dealer(self):
        self.login(self.dealer)
        res = self.client.post(reverse("payments:bank_transfer"), {
            "nostro": self.nostro.pk, "amount": "50000.00", "creditor_bic": "BNPAFRPP", "creditor_account": "FR-NOSTRO-1",
            "gl_account": "1020", "remittance_info": "Funding", "document_ref": "DEAL-77"})
        payment = Payment.objects.get(kind="bank")
        self.assertRedirects(res, reverse("payments:detail", kwargs={"reference": payment.reference}))
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.RELEASED)
        self.assertEqual(self.journal_lines(payment.reference),
                         {("1020", Decimal("50000.00"), Decimal("0")), ("1031", Decimal("0"), Decimal("50000.00"))})
        msg = payment.messages.get()
        tx = pacs009.parse(msg.xml).transactions[0]
        self.assertEqual((msg.counterparty_bic, tx.creditor_bic, tx.debtor_account, tx.is_cover),
                         ("CITIUS33", "BNPAFRPP", "36001234", False))
        from . import services
        services.mark_transmitted(msg, user=self.officer, swift_ack_ref="X")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.TRANSMITTED)
        self.assertEqual(Transaction.objects.count(), 0)  # no customer involved

    def test_treasury_dealer_cannot_make_customer_payments(self):
        self.login(self.dealer)
        self.assertEqual(self.client.get(reverse("payments:new")).status_code, 403)
        self.login(self.officer)
        self.assertEqual(self.client.get(reverse("payments:bank_transfer")).status_code, 403)

    def cover_xml(self, uetr, amount="250.00", sender="CITIUS33", msg_id="CITI-COV-1"):
        cover = pacs009.Pacs009(message_id=msg_id, created_at="2026-12-08T10:00:00+00:00", transactions=[
            pacs009.FITransfer(instruction_id="C1", uetr=uetr, amount=Decimal(amount), currency="USD",
                               settlement_date=date(2026, 12, 8), instructing_agent_bic=sender,
                               instructed_agent_bic="MAROBIBI", debtor_bic="DEUTDEFF", creditor_bic="MAROBIBI",
                               underlying=pacs009.Underlying(debtor=iso.Party(name="Hans Muller GmbH"),
                                                             creditor=iso.Party(name="Cathy Customer")))])
        return common.envelope(pacs009.build_document(cover), None)

    def cove_incoming(self):
        xml = incoming_xml(account=self.acct.account_number).replace(b"<SttlmMtd>INDA", b"<SttlmMtd>COVE")
        self.upload(xml)
        return Payment.objects.get(direction="in", kind="customer")

    def test_incoming_cove_waits_for_cover_then_credits_against_nostro(self):
        payment = self.cove_incoming()
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.RECEIVED)  # refused: no cover yet
        self.upload(self.cover_xml(payment.uetr))
        payment.refresh_from_db()
        self.assertTrue(payment.cover_received)
        self.assertEqual(payment.correspondent, self.nostro)
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual(self.journal_lines(payment.transaction.reference),
                         {("1031", Decimal("250.00"), Decimal("0")), ("2010", Decimal("0"), Decimal("250.00"))})

    def test_cover_arriving_first_is_matched_later(self):
        uetr = "8a562c67-ca16-48ba-b074-65581be6f001"
        self.upload(self.cover_xml(uetr))
        self.assertEqual(SwiftMessage.objects.get(msg_type="pacs.009").status, SwiftMessage.Status.NEEDS_ACTION)
        payment = self.cove_incoming()
        self.assertTrue(payment.cover_received)
        self.assertEqual(SwiftMessage.objects.get(msg_type="pacs.009").status, SwiftMessage.Status.PROCESSED)

    def test_incoming_bank_transfer_booked_to_gl(self):
        core = pacs009.Pacs009(message_id="BNP-1", created_at="2026-12-08T10:00:00+00:00", transactions=[
            pacs009.FITransfer(instruction_id="B1", uetr="11111111-1111-4111-8111-111111111111",
                               amount=Decimal("1500.00"), currency="USD", settlement_date=date(2026, 12, 8),
                               instructing_agent_bic="BNPAFRPP", instructed_agent_bic="MAROBIBI",
                               debtor_bic="BNPAFRPP", creditor_bic="MAROBIBI", remittance_info="Fee rebate")])
        self.upload(common.envelope(pacs009.build_document(core), None))
        payment = Payment.objects.get(kind="bank")
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}), {"gl_account": "4010"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING_CREDIT)
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.CREDITED)
        self.assertEqual(self.journal_lines(payment.reference),
                         {("2040", Decimal("1500.00"), Decimal("0")), ("4010", Decimal("0"), Decimal("1500.00"))})


def camt053(entries, *, account="36001234", servicer="CITIUS33", msg_id="CITI-STMT-1", closing="9575.00"):
    ntry = "".join(f"""<Ntry><Amt Ccy="USD">{amt}</Amt><CdtDbtInd>{ind}</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts>
      <BookgDt><Dt>2026-12-09</Dt></BookgDt><ValDt><Dt>2026-12-09</Dt></ValDt><AcctSvcrRef>{ref}</AcctSvcrRef>
      <NtryDtls><TxDtls><Refs>{refs}</Refs></TxDtls></NtryDtls><AddtlNtryInf>{info}</AddtlNtryInf></Ntry>"""
                   for amt, ind, ref, refs, info in entries)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><BkToCstmrStmt>
 <GrpHdr><MsgId>{msg_id}</MsgId><CreDtTm>2026-12-09T22:00:00Z</CreDtTm></GrpHdr>
 <Stmt><Id>STMT-20261209</Id><ElctrncSeqNb>12</ElctrncSeqNb><CreDtTm>2026-12-09T22:00:00Z</CreDtTm>
  <FrToDt><FrDtTm>2026-12-09T00:00:00Z</FrDtTm><ToDtTm>2026-12-09T23:59:59Z</ToDtTm></FrToDt>
  <Acct><Id><Othr><Id>{account}</Id></Othr></Id><Ccy>USD</Ccy><Svcr><FinInstnId><BICFI>{servicer}</BICFI></FinInstnId></Svcr></Acct>
  <Bal><Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp><Amt Ccy="USD">10000.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-12-09</Dt></Dt></Bal>
  <Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="USD">{closing}</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-12-09</Dt></Dt></Bal>
  {ntry}
 </Stmt></BkToCstmrStmt></Document>""".encode()


class NostroReconciliationTests(PaymentsBase):
    def setUp(self):
        super().setUp()
        from core_apps.ledger.services import ensure_default_chart
        ensure_default_chart()
        ChartAccount.objects.create(code="1031", name="Nostro Citibank NY USD", category="asset")
        self.nostro = CorrespondentAccount.objects.create(
            kind="nostro", bic="CITIUS33", bank_name="Citibank NY", currency="USD", account_number="36001234",
            gl_code="1031", created_by=self.head_ops)
        self.finance = staff_user("finance_officer", branch=self.ho)

    def test_statement_auto_matches_and_charges_are_booked_with_approval(self):
        payment = self.prepare(nostro=self.nostro.pk)
        self.approve(payment)
        self.upload(camt053([("400.00", "DBIT", "CITI-1", f"<InstrId>{payment.reference}</InstrId><UETR>{payment.uetr}</UETR>", ""),
                             ("25.00", "DBIT", "CITI-2", "", "Transfer charges")]))
        message = SwiftMessage.objects.get(msg_type="camt.053")
        self.assertEqual(message.status, SwiftMessage.Status.NEEDS_ACTION)
        auto = StatementEntry.objects.get(amount=Decimal("400.00"))
        self.assertEqual((auto.match_status, auto.payment), ("auto", payment))
        charge = StatementEntry.objects.get(amount=Decimal("25.00"))
        self.login(self.finance)
        res = self.client.get(reverse("payments:reconcile", kwargs={"pk": self.nostro.pk}))
        self.assertEqual(res.context["latest"].closing_balance, Decimal("9575.00"))
        self.assertEqual(res.context["gl_balance"], Decimal("-400.00"))
        self.client.post(reverse("payments:reconcile", kwargs={"pk": self.nostro.pk}), {
            "entry": charge.pk, "action": "explain", "explanation": "Correspondent charges", "book_to_gl": "5020"})
        charge.refresh_from_db()
        self.assertEqual(charge.match_status, "explained")
        req = ApprovalRequest.objects.get(kind="manual_journal")
        self.assertEqual({(l["account"], l["debit"], l["credit"]) for l in req.payload["lines"]},
                         {("1031", "", "25.00"), ("5020", "25.00", "")})
        message.refresh_from_db()
        self.assertEqual(message.status, SwiftMessage.Status.PROCESSED)

    def test_manual_match_and_wrong_amount_refused(self):
        payment = self.prepare(nostro=self.nostro.pk)
        self.approve(payment)
        self.upload(camt053([("400.00", "DBIT", "CITI-9", "", "Payment"), ("399.00", "DBIT", "CITI-10", "", "")],
                            msg_id="CITI-STMT-2"))
        good, bad = StatementEntry.objects.order_by("-amount")
        self.assertEqual(good.match_status, "unmatched")
        self.login(self.officer)
        url = reverse("payments:reconcile", kwargs={"pk": self.nostro.pk})
        self.client.post(url, {"entry": bad.pk, "action": "match", "payment": payment.reference})
        bad.refresh_from_db()
        self.assertEqual(bad.match_status, "unmatched")
        self.client.post(url, {"entry": good.pk, "action": "match", "payment": payment.reference})
        good.refresh_from_db()
        self.assertEqual((good.match_status, good.payment), ("manual", payment))
        self.assertEqual(self.client.get(url).context["not_on_statement"].count(), 0)

    def test_statement_for_unknown_account_is_refused(self):
        res = self.upload(camt053([], account="999"))
        self.assertContains(res, "No nostro account")
        self.assertFalse(SwiftMessage.objects.exists())

    def test_translate_statement(self):
        self.login(self.officer)
        res = self.client.post(reverse("payments:translate"), {
            "file": SimpleUploadedFile("s.xml", camt053([("25.00", "DBIT", "X", "", "Charges")])), "as": "html"})
        self.assertContains(res, "Closing booked balance")
        self.assertContains(res, "Charges")


from datetime import datetime as _dt  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from core_apps.aml.models import AMLAlert  # noqa: E402

from . import controls  # noqa: E402
from .models import SanctionsEntry  # noqa: E402


class ControlsUnitTests(BankingTestCase):
    def test_name_similarity(self):
        self.assertEqual(controls.similarity("KIM JONG-UN", "Kim Jong Un"), 1.0)
        self.assertEqual(controls.similarity("Un Kim Jong", "Kim Jong Un"), 1.0)
        self.assertGreaterEqual(controls.similarity("Osama Bin Ladin", "Usama bin Laden"), 0.8)
        self.assertLess(controls.similarity("ACME Ltd", "Kim Jong Un"), 0.5)
        self.assertEqual(controls.similarity("Société Générale SA", "SOCIETE GENERALE"), 1.0)

    @override_settings(SWIFT_CUTOFFS={"USD": "16:00"}, BANK_HOLIDAYS=["2026-12-25"])
    def test_value_dates(self):
        tz = ZoneInfo("Africa/Bujumbura")
        self.assertEqual(controls.value_date("USD", _dt(2026, 12, 9, 10, 0, tzinfo=tz)), date(2026, 12, 9))
        self.assertEqual(controls.value_date("USD", _dt(2026, 12, 9, 16, 30, tzinfo=tz)), date(2026, 12, 10))
        self.assertEqual(controls.value_date("USD", _dt(2026, 12, 11, 17, 0, tzinfo=tz)), date(2026, 12, 14))  # Fri
        self.assertEqual(controls.value_date("USD", _dt(2026, 12, 24, 18, 0, tzinfo=tz)), date(2026, 12, 28))  # Xmas
        self.assertEqual(controls.value_date("USD", _dt(2026, 12, 12, 9, 0, tzinfo=tz)), date(2026, 12, 14))  # Sat


class ScreeningAndDuplicateTests(PaymentsBase):
    def setUp(self):
        super().setUp()
        self.compliance = staff_user("compliance_officer", branch=self.ho)
        SanctionsEntry.objects.create(name="Kim Jong Un", aliases="KIM Jong-Un;Kim Jung Un", country="KP",
                                      source="UN Security Council", list_ref="KPi.033", added_by=self.compliance)

    def decide(self, payment, decision, note="Checked passport"):
        self.login(self.compliance)
        self.client.post(reverse("payments:screening"), {"payment": payment.reference, "decision": decision,
                                                         "note": note})
        payment.refresh_from_db()

    def test_sanctioned_beneficiary_is_held_then_cleared_and_released(self):
        payment = self.prepare(creditor_name="KIM JONG-UN")
        self.assertEqual((payment.status, payment.screening_status), (Payment.Status.ON_HOLD, "hit"))
        self.assertEqual(payment.approval_reference, "")
        self.assertFalse(ApprovalRequest.objects.exists())
        self.decide(payment, "clear", "Different person: date of birth differs")
        self.assertEqual((payment.status, payment.screening_status), (Payment.Status.PENDING_RELEASE, "cleared"))
        req = ApprovalRequest.objects.get()
        self.assertEqual(req.maker, self.officer)  # the officer stays the maker
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.RELEASED)

    def test_blocked_payment_stops_and_opens_aml_alert(self):
        payment = self.prepare(creditor_name="Kim Jong Un")
        self.decide(payment, "block", "Confirmed match")
        self.assertEqual((payment.status, payment.screening_status), (Payment.Status.REJECTED, "blocked"))
        alert = AMLAlert.objects.get(scenario="sanctions_match")
        self.assertEqual(alert.details["payment"], payment.reference)
        self.acct.refresh_from_db()
        self.assertEqual(self.acct.balance, Decimal("1000.00"))

    def test_high_risk_country_is_held(self):
        payment = self.prepare(creditor_country="KP")
        self.assertEqual(payment.status, Payment.Status.ON_HOLD)
        self.assertEqual(payment.screening_hits[0]["type"], "country")

    def test_maker_cannot_decide_own_payment(self):
        from . import services
        payment = self.prepare(creditor_name="Kim Jong Un")
        with self.assertRaisesMessage(services.PaymentError, "segregation"):
            services.decide_screening(payment, user=self.officer, clear=True, note="x")
        self.login(self.officer)
        self.assertEqual(self.client.get(reverse("payments:screening")).status_code, 403)

    def test_incoming_from_sanctioned_payer_cannot_be_credited(self):
        xml = incoming_xml(account=self.acct.account_number).replace(b"Hans Muller GmbH", b"Kim Jong Un")
        self.upload(xml)
        payment = Payment.objects.get(direction="in")
        self.assertEqual(payment.screening_status, "hit")
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.RECEIVED)
        self.decide(payment, "block", "Confirmed")
        self.login(self.officer)
        self.client.post(reverse("payments:decline", kwargs={"reference": payment.reference}), {"reason_code": "RR04"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.DECLINED)

    def test_duplicate_needs_confirmation(self):
        self.prepare()
        res = self.client.post(reverse("payments:new"), self.outgoing_data())
        self.assertIn("confirm_not_duplicate", res.context["form"].errors)
        self.assertEqual(Payment.objects.count(), 1)
        self.client.post(reverse("payments:new"), self.outgoing_data(confirm_not_duplicate="on"))
        self.assertEqual(Payment.objects.count(), 2)

    def test_sanctions_list_import_and_roles(self):
        self.login(self.compliance)
        csv_data = b"name,aliases,country,source,reference\nIvan Example,I. Example;Ivan Exampl,RU,OFAC SDN,SDN-1\n"
        self.client.post(reverse("payments:sanctions"), {"action": "import",
                                                         "file": SimpleUploadedFile("l.csv", csv_data)})
        self.assertTrue(SanctionsEntry.objects.filter(name="Ivan Example", source="OFAC SDN").exists())
        self.login(self.officer)
        self.assertEqual(self.client.get(reverse("payments:sanctions")).status_code, 403)


# ------------------------------------------------------------------ vostro statements, camt.052, camt.057
from datetime import timedelta  # noqa: E402

from django.utils import timezone  # noqa: E402

from . import services  # noqa: E402
from .iso20022 import notice, statements  # noqa: E402


def camt052(*, account="36001234", msg_id="CITI-RPT-1"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt>
 <GrpHdr><MsgId>{msg_id}</MsgId><CreDtTm>2026-12-09T12:00:00Z</CreDtTm></GrpHdr>
 <Rpt><Id>RPT-1</Id><CreDtTm>2026-12-09T12:00:00Z</CreDtTm>
  <Acct><Id><Othr><Id>{account}</Id></Othr></Id><Ccy>USD</Ccy><Svcr><FinInstnId><BICFI>CITIUS33</BICFI></FinInstnId></Svcr></Acct>
  <Bal><Tp><CdOrPrtry><Cd>ITBD</Cd></CdOrPrtry></Tp><Amt Ccy="USD">9600.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>2026-12-09</Dt></Dt></Bal>
  <Ntry><Amt Ccy="USD">400.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts><BookgDt><Dt>2026-12-09</Dt></BookgDt><AcctSvcrRef>C1</AcctSvcrRef></Ntry>
 </Rpt></BkToCstmrAcctRpt></Document>""".encode()


def camt057(*, uetr="", msg_id="DEUT-057-1", amount="5000.00"):
    item_uetr = f"<UETR>{uetr}</UETR>" if uetr else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.057.001.06"><NtfctnToRcv>
 <GrpHdr><MsgId>{msg_id}</MsgId><CreDtTm>2026-12-09T08:00:00Z</CreDtTm></GrpHdr>
 <Ntfctn><Id>N-1</Id><Acct><Id><Othr><Id>DEUT-VOSTRO-1</Id></Othr></Id><Ccy>USD</Ccy></Acct>
  <AcctOwnr><Agt><FinInstnId><BICFI>DEUTDEFF</BICFI></FinInstnId></Agt></AcctOwnr>
  <Itm><Id>I-1</Id>{item_uetr}<Amt Ccy="USD">{amount}</Amt><XpctdValDt>2026-12-10</XpctdValDt>
   <DbtrAgt><FinInstnId><BICFI>DEUTDEFF</BICFI></FinInstnId></DbtrAgt></Itm>
 </Ntfctn></NtfctnToRcv></Document>""".encode()


@override_settings(BANK_BIC="MAROBIBI", SWIFT_OUTBOX_DIR=OUTBOX)
class VostroAndNoticeTests(PaymentsBase):
    def setUp(self):
        super().setUp()
        from core_apps.ledger.services import ensure_default_chart
        ensure_default_chart()
        ChartAccount.objects.create(code="2041", name="Vostro Deutsche Bank USD", category="liability")
        ChartAccount.objects.create(code="1031", name="Nostro Citibank NY USD", category="asset")
        self.vostro = CorrespondentAccount.objects.create(
            kind="vostro", bic="DEUTDEFF", bank_name="Deutsche Bank", currency="USD", account_number="DEUT-VOSTRO-1",
            gl_code="2041", created_by=self.head_ops)
        self.nostro = CorrespondentAccount.objects.create(
            kind="nostro", bic="CITIUS33", bank_name="Citibank NY", currency="USD", account_number="36001234",
            gl_code="1031", created_by=self.head_ops)
        self.finance = staff_user("finance_officer", branch=self.ho)
        self.dealer = staff_user("treasury_dealer", branch=self.ho)

    def credit_incoming(self):
        self.upload(incoming_xml(account=self.acct.account_number))
        payment = Payment.objects.get(direction="in")
        self.client.post(reverse("payments:credit", kwargs={"reference": payment.reference}),
                         {"account_number": self.acct.account_number, "confirm_name": "on"})
        payment.refresh_from_db()
        self.approve(payment)
        self.assertEqual(payment.status, Payment.Status.CREDITED)
        return payment

    def test_vostro_statement_from_the_ledger(self):
        payment = self.credit_incoming()   # INDA: Deutsche Bank's vostro (2041) is debited 250
        today = timezone.localdate()
        url = reverse("payments:vostro_statement")
        self.login(self.finance)
        params = {"vostro": self.vostro.pk, "from_date": (today - timedelta(days=1)).isoformat(),
                  "to_date": today.isoformat()}
        res = self.client.get(url, params)
        self.assertEqual(res.context["preview"]["closing"], Decimal("-250.00"))
        self.assertEqual(len(res.context["preview"]["lines"]), 1)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(url, {**params, "action": "send"})
        msg = SwiftMessage.objects.get(direction="out", msg_type="camt.053")
        self.assertRedirects(res, reverse("payments:message", kwargs={"reference": msg.reference}))
        self.assertEqual((msg.counterparty_bic, msg.status), ("DEUTDEFF", SwiftMessage.Status.QUEUED))
        self.assertTrue((Path(OUTBOX) / msg.filename).exists())
        self.assertIn("<AppHdr", msg.xml)
        st = statements.parse(msg.xml.encode())
        self.assertEqual((st.account, st.currency, st.servicer_bic), ("DEUT-VOSTRO-1", "USD", "MAROBIBI"))
        self.assertEqual((st.balance("OPBD"), st.balance("CLBD")), (Decimal("0"), Decimal("-250.00")))
        e = st.entries[0]
        self.assertEqual((e.amount, e.credit, e.uetr, e.end_to_end_id), (Decimal("250.00"), False, payment.uetr,
                                                                         "INV-2026-77"))
        self.assertEqual(e.bank_code, "PMNT/ICDT/XBCT")
        self.assertTrue(AuditEvent.objects.filter(action="swift_message_queued", reference=msg.reference).exists())

    def test_vostro_statement_refused_when_gl_is_shared(self):
        CorrespondentAccount.objects.create(kind="vostro", bic="BNPAFRPP", bank_name="BNP", currency="USD",
                                            account_number="BNP-1", gl_code="2041", created_by=self.head_ops)
        today = timezone.localdate()
        with self.assertRaises(services.PaymentError):
            services.vostro_movements(self.vostro, today, today)
        with self.assertRaises(services.PaymentError):
            services.vostro_movements(self.nostro, today, today)

    def test_only_reconcilers_send_vostro_statements(self):
        self.login(self.dealer)
        self.assertEqual(self.client.get(reverse("payments:vostro_statement")).status_code, 403)

    def test_notice_to_receive_out(self):
        self.login(self.officer)
        self.assertEqual(self.client.get(reverse("payments:notice")).status_code, 403)
        self.login(self.dealer)
        value_date = timezone.localdate() + timedelta(days=1)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("payments:notice"), {
                "nostro": self.nostro.pk, "amount": "100000.00", "value_date": value_date.isoformat(),
                "debtor_agent_bic": "bnpafrpp", "uetr": "", "info": "FX deal 2026-117"})
        msg = SwiftMessage.objects.get(msg_type="camt.057")
        self.assertEqual(msg.counterparty_bic, "CITIUS33")
        n = notice.parse(msg.xml.encode())
        self.assertEqual((n.account, n.account_owner_bic, n.total), ("36001234", "MAROBIBI", Decimal("100000.00")))
        self.assertEqual((n.items[0].debtor_agent_bic, n.items[0].expected_value_date, n.items[0].info),
                         ("BNPAFRPP", value_date, "FX deal 2026-117"))
        with self.assertRaises(services.PaymentError):
            services.send_notice_to_receive(user=self.dealer, correspondent=self.vostro, amount=Decimal("1"),
                                            value_date=value_date, debtor_agent_bic="BNPAFRPP")

    def test_notice_to_receive_in(self):
        self.upload(camt057())
        msg = SwiftMessage.objects.get(msg_type="camt.057")
        self.assertEqual((msg.status, msg.counterparty_bic), (SwiftMessage.Status.NEEDS_ACTION, "DEUTDEFF"))
        payment = self.credit_incoming()
        self.upload(camt057(uetr=payment.uetr, msg_id="DEUT-057-2", amount="250.00"))
        linked = SwiftMessage.objects.get(message_id="DEUT-057-2")
        self.assertEqual((linked.status, linked.payment), (SwiftMessage.Status.PROCESSED, payment))
        title, sections = iso.translate_any(camt057())
        self.assertEqual(title.split(".")[0:2], ["camt", "057"])
        self.assertIn("5,000.00 USD", str(sections))

    def test_intraday_report_is_kept_for_information(self):
        self.upload(camt052())
        msg = SwiftMessage.objects.get(msg_type="camt.052")
        self.assertEqual(msg.status, SwiftMessage.Status.PROCESSED)
        self.assertIn("intraday", msg.summary)
        self.assertFalse(StatementEntry.objects.exists())
        self.assertIn("Intraday", str(iso.translate_any(camt052())[1]))
