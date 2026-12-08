"""Payments workflow (ISO 20022 pacs.008 over SWIFT).

Outgoing:  Payments Officer prepares  ->  Head of Operations approves the release  ->  customer debited,
           ledger posted (Dr customer deposits / Cr nostro), pacs.008 written to the SWIFT outbox  ->
           Payments Officer loads it into the SWIFT interface and records it as transmitted.
Incoming:  Payments Officer imports the pacs.008 file  ->  checks the beneficiary account and requests the
           credit  ->  Head of Operations approves  ->  customer credited, ledger posted (Dr nostro / Cr deposits).

Every step writes an audit event; money moves only on approval by a different person (maker/checker).
"""

import hashlib
import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.transactions import services as money

from . import iso20022 as iso
from .models import Payment

S = Payment.Status


class PaymentError(BankingError):
    default_detail = "The payment could not be processed."
    default_code = "payment_error"


def _sha(xml: str) -> str:
    return hashlib.sha256(xml.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return timezone.now().replace(microsecond=0).isoformat()


def find_account(identifier: str):
    """Our account for an account number or an IBAN that ends with one of our 10-digit account numbers."""
    ident = iso.normalise_iban(identifier)
    if ident.isdigit() and len(ident) == 10:
        return BankAccount.objects.select_related("customer").filter(account_number=ident).first()
    if iso.IBAN_RE.match(ident) and ident[-10:].isdigit():
        return BankAccount.objects.select_related("customer").filter(account_number=ident[-10:]).first()
    return None


# ------------------------------------------------------------------ outgoing
def _outgoing_message(payment: Payment, *, debtor: BankAccount, creditor_address: list, creditor_country: str,
                      correspondent_bic: str, purpose: str, created_at: str, settlement_date) -> iso.Pacs008:
    tx = iso.CreditTransfer(
        instruction_id=payment.reference, end_to_end_id=payment.end_to_end_id, transaction_id=payment.reference,
        uetr=payment.uetr, amount=payment.amount, currency=payment.currency, settlement_date=settlement_date,
        charge_bearer=payment.charge_bearer, instructing_agent_bic=settings.BANK_BIC,
        instructed_agent_bic=payment.instructed_agent_bic, remittance_info=payment.remittance_info, purpose=purpose,
        debtor=iso.Party(name=debtor.customer.full_name, country=debtor.customer.country or settings.BANK_COUNTRY,
                         account=debtor.account_number, agent_bic=settings.BANK_BIC, agent_name=settings.BANK_NAME),
        creditor=iso.Party(name=payment.creditor_name, address_lines=creditor_address, country=creditor_country,
                           account=payment.creditor_account, account_is_iban=iso.is_iban(payment.creditor_account),
                           agent_bic=payment.creditor_agent_bic),
    )
    return iso.Pacs008(message_id=payment.message_id, created_at=created_at, settlement_method="INDA",
                       transactions=[tx])


def _new_message_id() -> str:
    return f"{settings.BANK_BIC[:8]}{timezone.now():%y%m%d}{uuid.uuid4().hex[:10].upper()}"[:35]


@transaction.atomic
def prepare_outgoing(*, maker, account: BankAccount, amount: Decimal, creditor_name: str, creditor_account: str,
                     creditor_bic: str, creditor_country: str, creditor_address: str = "", correspondent_bic: str = "",
                     charge_bearer: str = "SHAR", remittance_info: str = "", end_to_end_id: str = "",
                     purpose: str = "", customer_instruction_ref: str = "", request=None) -> Payment:
    """Maker step. Nothing is debited yet; the draft message is shown to the approver."""
    if not account.is_active:
        raise PaymentError(f"Account {account.account_number} is {account.status}.")
    if account.balance < amount:
        raise PaymentError(f"Insufficient funds: the balance of {account.account_number} is "
                           f"{account.balance} {account.currency}.")
    payment = Payment(
        direction=Payment.Direction.OUTGOING, status=S.PENDING_RELEASE, message_id=_new_message_id(),
        end_to_end_id=end_to_end_id or "NOTPROVIDED", uetr=str(uuid.uuid4()), amount=amount, currency=account.currency,
        charge_bearer=charge_bearer, debtor_name=account.customer.full_name, debtor_account=account.account_number,
        debtor_agent_bic=settings.BANK_BIC, creditor_name=creditor_name,
        creditor_account=iso.normalise_iban(creditor_account) if iso.is_iban(creditor_account) else creditor_account,
        creditor_agent_bic=creditor_bic, instructed_agent_bic=correspondent_bic or creditor_bic,
        remittance_info=remittance_info, account=account, customer_instruction_ref=customer_instruction_ref,
        created_by=maker,
    )
    payment.instruction_id = payment.reference
    extra = {"creditor_address": [l for l in creditor_address.splitlines() if l.strip()][:3],
             "creditor_country": creditor_country, "correspondent_bic": correspondent_bic, "purpose": purpose}
    msg = _outgoing_message(payment, debtor=account, created_at=_now_iso(), settlement_date=timezone.localdate(),
                            **extra)
    payment.xml = iso.build(msg).decode("utf-8")
    payment.xml_sha256 = _sha(payment.xml)
    payment.save()
    req = approvals.create_request(
        kind="swift_release", maker=maker, request=request, amount=amount, currency=account.currency,
        summary=f"SWIFT pacs.008 {amount} {account.currency} from {account.account_number} to {creditor_name} "
                f"({creditor_bic})",
        payload={"payment": payment.reference, "from_account": account.account_number,
                 "payer": account.customer.full_name, "beneficiary": creditor_name,
                 "beneficiary_account": payment.creditor_account, "beneficiary_bank": creditor_bic,
                 "sent_to_bank": payment.instructed_agent_bic, "charges": charge_bearer,
                 "message_to_beneficiary": remittance_info, "customer_instruction": customer_instruction_ref,
                 "uetr": payment.uetr, **extra},
    )
    payment.approval_reference = req.reference
    payment.save(update_fields=["approval_reference", "updated_at"])
    audit(request, "payment_prepared", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"out {amount} {account.currency} {account.account_number} -> "
                                              f"{creditor_bic} {payment.creditor_account}; {req.reference}")
    return payment


def _write_outbox(payment: Payment) -> None:
    outbox = Path(settings.SWIFT_OUTBOX_DIR)
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / payment.outbox_filename).write_text(payment.xml, encoding="utf-8")


def execute_release(req, checker, request):
    """Checker step (runs inside the approval's transaction): debit, post, finalise the XML, queue it."""
    payment = Payment.objects.select_for_update().select_related("account__customer").get(
        reference=req.payload["payment"])
    if payment.status != S.PENDING_RELEASE:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    txn = money.swift_debit(
        account_id=payment.account_id, amount=payment.amount, currency=payment.currency, actor=req.maker,
        approved_by=checker,
        description=f"SWIFT payment to {payment.creditor_name}, {payment.creditor_account} "
                    f"({payment.creditor_agent_bic}) {payment.remittance_info}".strip(),
    )
    # Re-issue the message with today's value date and creation time; identifiers (MsgId, UETR) are unchanged.
    msg = iso.parse(payment.xml)
    tx = replace(msg.transactions[0], settlement_date=timezone.localdate())
    payment.xml = iso.build(replace(msg, created_at=_now_iso(), transactions=[tx])).decode("utf-8")
    payment.xml_sha256 = _sha(payment.xml)
    payment.settlement_date = tx.settlement_date
    payment.status, payment.transaction = S.RELEASED, txn
    payment.approved_by, payment.approved_at = checker, timezone.now()
    payment.save()
    transaction.on_commit(lambda: _write_outbox(payment))
    audit(request, "payment_released", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{txn.reference} debited; pacs.008 {payment.message_id} to outbox")
    return txn.reference


@transaction.atomic
def mark_transmitted(payment: Payment, *, user, swift_ack_ref: str, request=None) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.OUTGOING or payment.status != S.RELEASED:
        raise PaymentError("Only a released outgoing payment can be recorded as sent.")
    payment.status, payment.transmitted_by, payment.transmitted_at = S.TRANSMITTED, user, timezone.now()
    payment.swift_ack_ref = swift_ack_ref[:60]
    payment.save()
    audit(request, "payment_transmitted", actor=user, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"SWIFT ack {payment.swift_ack_ref}")
    return payment


# ------------------------------------------------------------------ incoming
@transaction.atomic
def import_incoming(*, maker, data: bytes, filename: str = "", request=None) -> tuple[list, list]:
    """Store each credit transfer of an incoming pacs.008 as a payment to be credited.

    Returns (created payments, skipped duplicates as text). Raises iso.Pacs008Error for a bad file.
    """
    msg = iso.parse(data)
    xml = data.decode("utf-8", errors="replace")
    for tx in msg.transactions:
        if tx.creditor.agent_bic.upper() != settings.BANK_BIC and tx.instructed_agent_bic.upper() != settings.BANK_BIC:
            raise iso.Pacs008Error(
                f"Payment {tx.end_to_end_id or tx.uetr} is for bank {tx.creditor.agent_bic or '?'}, not for us "
                f"({settings.BANK_BIC}). Nothing was imported.")
        if tx.amount != tx.amount.quantize(Decimal("0.01")):
            raise iso.Pacs008Error(f"Amount {tx.amount} has more than two decimals. Nothing was imported.")
    created, skipped = [], []
    for tx in msg.transactions:
        account = find_account(tx.creditor.account)
        note = ""
        if account is None:
            note = "No account of ours matches the beneficiary account: choose the account before crediting."
        elif account.currency != tx.currency:
            note = f"Currency {tx.currency} differs from account currency {account.currency}."
        fields = dict(
            direction=Payment.Direction.INCOMING, status=S.RECEIVED, message_id=msg.message_id[:35],
            end_to_end_id=tx.end_to_end_id[:35], instruction_id=tx.instruction_id[:35], uetr=tx.uetr[:36],
            amount=tx.amount, currency=tx.currency, settlement_date=tx.settlement_date,
            charge_bearer=tx.charge_bearer[:4], debtor_name=tx.debtor.name[:140], debtor_account=tx.debtor.account[:34],
            debtor_agent_bic=tx.debtor.agent_bic[:11], creditor_name=tx.creditor.name[:140],
            creditor_account=tx.creditor.account[:34], creditor_agent_bic=tx.creditor.agent_bic[:11],
            instructed_agent_bic=tx.instructed_agent_bic[:11], remittance_info=tx.remittance_info[:140],
            account=account, xml=xml, xml_sha256=_sha(xml), source_filename=filename[:120], created_by=maker,
            note=note,
        )
        label = f"{tx.end_to_end_id or tx.uetr} ({tx.amount} {tx.currency})"
        try:
            with transaction.atomic():
                payment = Payment.objects.create(**fields)
        except IntegrityError:
            skipped.append(label)
            audit(request, "payment_import_duplicate", actor=maker, success=False, object_type="payment",
                  reference=msg.message_id[:40], failure_reason=f"Already imported: {label}")
            continue
        created.append(payment)
        audit(request, "payment_imported", actor=maker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"in {label} from {payment.debtor_agent_bic}; MsgId {msg.message_id}")
    return created, skipped


@transaction.atomic
def request_credit(payment: Payment, *, maker, account: BankAccount, request=None) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.INCOMING or payment.status not in (S.RECEIVED, S.FAILED):
        raise PaymentError("This payment is not waiting to be credited.")
    if account.currency != payment.currency:
        raise PaymentError(f"Account {account.account_number} is in {account.currency}; the payment is in "
                           f"{payment.currency}.")
    if not account.is_active:
        raise PaymentError(f"Account {account.account_number} is {account.status}.")
    req = approvals.create_request(
        kind="swift_credit", maker=maker, request=request, amount=payment.amount, currency=payment.currency,
        summary=f"Credit incoming SWIFT {payment.amount} {payment.currency} from {payment.debtor_name} to "
                f"{account.account_number} ({account.customer.full_name})",
        payload={"payment": payment.reference, "to_account": account.account_number,
                 "account_holder": account.customer.full_name, "beneficiary_in_message": payment.creditor_name,
                 "beneficiary_account_in_message": payment.creditor_account, "payer": payment.debtor_name,
                 "payer_bank": payment.debtor_agent_bic, "uetr": payment.uetr,
                 "message_to_beneficiary": payment.remittance_info},
    )
    payment.account, payment.status, payment.approval_reference, payment.note = account, S.PENDING_CREDIT, req.reference, ""
    payment.save()
    audit(request, "payment_credit_requested", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"to {account.account_number}; {req.reference}")
    return payment


def execute_credit(req, checker, request):
    payment = Payment.objects.select_for_update().get(reference=req.payload["payment"])
    if payment.status != S.PENDING_CREDIT or payment.account_id is None:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    txn = money.swift_credit(
        account_id=payment.account_id, amount=payment.amount, currency=payment.currency, actor=req.maker,
        approved_by=checker,
        description=f"SWIFT payment from {payment.debtor_name} ({payment.debtor_agent_bic}) "
                    f"{payment.remittance_info}".strip(),
    )
    payment.status, payment.transaction = S.CREDITED, txn
    payment.approved_by, payment.approved_at = checker, timezone.now()
    payment.save()
    audit(request, "payment_credited", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{txn.reference} credited to {payment.account.account_number}")
    return txn.reference


def on_not_executed(req) -> None:
    """Approval rejected, or approved but rolled back: record that on the payment."""
    payment = Payment.objects.filter(reference=req.payload.get("payment")).first()
    if payment is None or payment.status not in (S.PENDING_RELEASE, S.PENDING_CREDIT):
        return
    rejected = req.status == req.Status.REJECTED
    payment.status = S.REJECTED if rejected else S.FAILED
    payment.note = (f"Rejected by approver: {req.decision_comment}" if rejected
                    else f"Could not be posted: {req.failure_reason}")[:255]
    payment.save(update_fields=["status", "note", "updated_at"])
