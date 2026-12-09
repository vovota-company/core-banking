"""Payments workflow (ISO 20022 over SWIFT).

Outgoing:  Payments Officer prepares a pacs.008  ->  Head of Operations releases it  ->  customer debited,
           ledger Dr customer deposits / Cr nostro, pacs.008 queued in the SWIFT outbox  ->  Payments Officer
           loads it into the SWIFT interface and records it as sent  ->  pacs.002 status reports from the other
           bank update it (credited, or rejected -> refund to the customer after approval).
Incoming:  Payments Officer imports the file  ->  requests the credit  ->  Head of Operations approves  ->
           customer credited, ledger Dr nostro / Cr deposits, pacs.002 ACCC queued back to the sender.
           Or the officer declines it with a reason code: pacs.002 RJCT queued back.

Every step writes an audit event; money moves only on approval by a different person (maker/checker).
"""

import hashlib
import uuid
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.ledger import services as ledger
from core_apps.ledger.models import Journal
from core_apps.transactions import services as money

from . import controls
from . import iso20022 as iso
from .iso20022 import cancellation, common, notice, pacs002, pacs004, pacs008, pacs009, statements
from .models import CorrespondentAccount, NostroStatement, Payment, StatementEntry, SwiftMessage

S = Payment.Status
M = SwiftMessage


class PaymentError(BankingError):
    default_detail = "The payment could not be processed."
    default_code = "payment_error"


class DuplicateSuspected(PaymentError):
    default_code = "duplicate_suspected"


def _sha(xml: str) -> str:
    return hashlib.sha256(xml.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return timezone.now().replace(microsecond=0).isoformat()


def new_message_id() -> str:
    return f"{settings.BANK_BIC[:8]}{timezone.now():%y%m%d}{uuid.uuid4().hex[:10].upper()}"[:35]


def find_account(identifier: str):
    """Our account for an account number or an IBAN that ends with one of our 10-digit account numbers."""
    ident = iso.normalise_iban(identifier)
    if ident.isdigit() and len(ident) == 10:
        return BankAccount.objects.select_related("customer").filter(account_number=ident).first()
    if iso.IBAN_RE.match(ident) and ident[-10:].isdigit():
        return BankAccount.objects.select_related("customer").filter(account_number=ident[-10:]).first()
    return None


# ------------------------------------------------------------------ settlement accounts
def correspondent_for(kind: str, bic: str, currency: str):
    """Active nostro/vostro with that bank (matched on the 8-character BIC) in that currency."""
    if not bic:
        return None
    return CorrespondentAccount.objects.filter(kind=kind, currency=currency, is_active=True,
                                               bic__startswith=bic[:8].upper()).first()


def outgoing_settlement(payment: Payment):
    """(correspondent, GL code) the money leaves through: our nostro at the bank we instruct (or the cover bank)."""
    acct = payment.correspondent or correspondent_for(CorrespondentAccount.Kind.NOSTRO, payment.instructed_agent_bic,
                                                      payment.currency)
    return acct, (acct.gl_code if acct else ledger.NOSTRO)


def incoming_settlement(payment: Payment):
    """(correspondent, GL code) the money arrived on, from the settlement method of the incoming message."""
    if payment.correspondent_id:
        return payment.correspondent, payment.correspondent.gl_code
    if payment.settlement_method == "CLRG":
        return None, "1020"
    if payment.settlement_method == "INDA":  # we debit the sending bank's account with us
        acct = correspondent_for(CorrespondentAccount.Kind.VOSTRO, payment.sender_bic, payment.currency)
        return acct, (acct.gl_code if acct else "2040")
    acct = correspondent_for(CorrespondentAccount.Kind.NOSTRO, payment.sender_bic, payment.currency)
    return acct, (acct.gl_code if acct else ledger.NOSTRO)


# ------------------------------------------------------------------ outbox
def _write_outbox(message: SwiftMessage) -> None:
    outbox = Path(settings.SWIFT_OUTBOX_DIR)
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / message.filename).write_text(message.xml, encoding="utf-8")


def queue_message(*, doc, msg_type: str, msg_def: str, message_id: str, to_bic: str, summary: str, user,
                  payment=None, request=None) -> SwiftMessage:
    """Wrap a Document in the SWIFT envelope (AppHdr) and put it in the outbox (file written on commit)."""
    header = common.app_header(from_bic=settings.BANK_BIC, to_bic=to_bic, biz_msg_id=message_id,
                               msg_def_id=msg_def, created_at=_now_iso())
    xml = common.envelope(doc, header, settings.SWIFT_FILE_FORMAT).decode("utf-8")
    message = SwiftMessage.objects.create(
        direction=M.Direction.OUTGOING, msg_type=msg_type, msg_definition=msg_def, message_id=message_id,
        counterparty_bic=to_bic, status=M.Status.QUEUED, summary=summary[:255], payment=payment, xml=xml,
        xml_sha256=_sha(xml), created_by=user)
    transaction.on_commit(lambda: _write_outbox(message))
    audit(request, "swift_message_queued", actor=user, object_type="swift_message", object_id=str(message.pk),
          reference=message.reference, detail=f"{msg_def} {message_id} to {to_bic}: {summary}")
    return message


@transaction.atomic
def mark_transmitted(message: SwiftMessage, *, user, swift_ack_ref: str, request=None) -> SwiftMessage:
    message = SwiftMessage.objects.select_for_update().get(pk=message.pk)
    if message.direction != M.Direction.OUTGOING or message.status != M.Status.QUEUED:
        raise PaymentError("Only a message waiting in the outbox can be recorded as sent.")
    message.status, message.transmitted_by, message.transmitted_at = M.Status.TRANSMITTED, user, timezone.now()
    message.swift_ack_ref = swift_ack_ref.strip()[:60]
    message.save()
    payment = message.payment
    sends_payment = message.msg_type == "pacs.008" or (message.msg_type == "pacs.009" and payment is not None
                                                        and payment.kind == Payment.Kind.BANK)
    if payment is not None and sends_payment and payment.status == S.RELEASED:
        payment.status, payment.transmitted_by, payment.transmitted_at = S.TRANSMITTED, user, message.transmitted_at
        payment.swift_ack_ref = message.swift_ack_ref
        payment.save()
    audit(request, "swift_message_transmitted", actor=user, object_type="swift_message", object_id=str(message.pk),
          reference=message.reference, detail=f"SWIFT ack {message.swift_ack_ref}")
    return message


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
    return iso.Pacs008(message_id=payment.message_id, created_at=created_at,
                       settlement_method=payment.settlement_method or "INDA", transactions=[tx])


@transaction.atomic
def prepare_outgoing(*, maker, account: BankAccount, amount: Decimal, creditor_name: str, creditor_account: str,
                     creditor_bic: str, creditor_country: str, creditor_address: str = "", correspondent_bic: str = "",
                     charge_bearer: str = "SHAR", remittance_info: str = "", end_to_end_id: str = "",
                     purpose: str = "", customer_instruction_ref: str = "", settlement: str = "INDA",
                     correspondent: CorrespondentAccount | None = None, allow_duplicate: bool = False,
                     request=None) -> Payment:
    """Maker step. Nothing is debited yet; the draft message is shown to the approver.

    settlement INDA (serial): the pacs.008 goes to our correspondent (if given) or straight to the beneficiary bank.
    settlement COVE: the pacs.008 goes straight to the beneficiary bank and a pacs.009 COV to our correspondent."""
    if correspondent is not None:
        if correspondent.kind != CorrespondentAccount.Kind.NOSTRO or correspondent.currency != account.currency:
            raise PaymentError(f"Choose one of our {account.currency} nostro accounts.")
        correspondent_bic = correspondent.bic
    if settlement == "COVE" and correspondent is None:
        raise PaymentError("A cover payment needs the nostro account that will send the cover.")
    if not allow_duplicate:
        since = timezone.now() - timedelta(hours=settings.PAYMENT_DUPLICATE_WINDOW_HOURS)
        twin = Payment.objects.filter(
            direction=Payment.Direction.OUTGOING, account=account, amount=amount,
            creditor_account__in={creditor_account, iso.normalise_iban(creditor_account)}, created_at__gte=since,
        ).exclude(status__in=[S.REJECTED, S.FAILED]).first()
        if twin is not None:
            raise DuplicateSuspected(f"Possible duplicate of {twin.reference} ({twin.created_at:%Y-%m-%d %H:%M}): same "
                                     "account, beneficiary account and amount. Confirm it is not a duplicate to go on.")
    if not account.is_active:
        raise PaymentError(f"Account {account.account_number} is {account.status}.")
    if account.balance < amount:
        raise PaymentError(f"Insufficient funds: the balance of {account.account_number} is "
                           f"{account.balance} {account.currency}.")
    payment = Payment(
        direction=Payment.Direction.OUTGOING, status=S.PENDING_RELEASE, message_id=new_message_id(),
        end_to_end_id=end_to_end_id or "NOTPROVIDED", uetr=str(uuid.uuid4()), amount=amount, currency=account.currency,
        charge_bearer=charge_bearer, debtor_name=account.customer.full_name, debtor_account=account.account_number,
        debtor_agent_bic=settings.BANK_BIC, creditor_name=creditor_name,
        creditor_account=iso.normalise_iban(creditor_account) if iso.is_iban(creditor_account) else creditor_account,
        creditor_agent_bic=creditor_bic,
        instructed_agent_bic=creditor_bic if settlement == "COVE" else (correspondent_bic or creditor_bic),
        instructing_agent_bic=settings.BANK_BIC, remittance_info=remittance_info, account=account,
        customer_instruction_ref=customer_instruction_ref, created_by=maker, settlement_method=settlement,
        correspondent=correspondent, creditor_country=creditor_country, debtor_country=account.customer.country or "",
    )
    payment.instruction_id = payment.reference
    extra = {"creditor_address": [l for l in creditor_address.splitlines() if l.strip()][:3],
             "creditor_country": creditor_country, "correspondent_bic": correspondent_bic, "purpose": purpose}
    msg = _outgoing_message(payment, debtor=account, created_at=_now_iso(), settlement_date=timezone.localdate(),
                            **extra)
    payment.xml = iso.build(msg).decode("utf-8")
    payment.xml_sha256 = _sha(payment.xml)
    payment.details = {"creditor_address": extra["creditor_address"], "correspondent_bic": correspondent_bic,
                       "purpose": purpose}
    payment.save()
    audit(request, "payment_prepared", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"out {amount} {account.currency} {account.account_number} -> "
                                              f"{creditor_bic} {payment.creditor_account}")
    if screen_payment(payment, request=request):
        payment.status = S.ON_HOLD
        payment.save(update_fields=["status", "updated_at"])
        return payment
    _request_release(payment, maker=maker, request=request)
    return payment


def _request_release(payment: Payment, *, maker, request=None):
    extra = payment.details or {}
    settlement = payment.settlement_method or "INDA"
    req = approvals.create_request(
        kind="swift_release", maker=maker, request=request, amount=payment.amount, currency=payment.currency,
        summary=f"SWIFT pacs.008 {payment.amount} {payment.currency} from {payment.debtor_account} to "
                f"{payment.creditor_name} ({payment.creditor_agent_bic})",
        payload={"payment": payment.reference, "from_account": payment.debtor_account, "payer": payment.debtor_name,
                 "beneficiary": payment.creditor_name, "beneficiary_account": payment.creditor_account,
                 "beneficiary_bank": payment.creditor_agent_bic, "beneficiary_country": payment.creditor_country,
                 "sent_to_bank": payment.instructed_agent_bic, "charges": payment.charge_bearer,
                 "settlement": settlement + (f" (cover via {payment.correspondent.bic})" if settlement == "COVE" else ""),
                 "message_to_beneficiary": payment.remittance_info,
                 "customer_instruction": payment.customer_instruction_ref, "uetr": payment.uetr,
                 "sanctions_screening": payment.get_screening_status_display(), **extra},
    )
    payment.approval_reference = req.reference
    payment.save(update_fields=["approval_reference", "updated_at"])
    return req


# ------------------------------------------------------------------ sanctions screening
def screen_payment(payment: Payment, *, request=None) -> bool:
    """Screen the other party; True if the payment must wait for compliance."""
    if payment.direction == Payment.Direction.OUTGOING:
        names = [payment.creditor_name]
        countries = [payment.creditor_country, payment.creditor_agent_bic[4:6]]
    else:
        names = [payment.debtor_name]
        countries = [payment.debtor_country, payment.debtor_agent_bic[4:6], payment.instructing_agent_bic[4:6]]
    hits = controls.screen(names, countries)
    payment.screening_hits = hits
    payment.screening_status = Payment.Screening.HIT if hits else Payment.Screening.CLEAR
    payment.save(update_fields=["screening_hits", "screening_status", "updated_at"])
    if hits:
        audit(request, "payment_screening_hit", object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail="; ".join(
                  f"{h['value']} ~ {h.get('listed', '')} ({h['list']}, {h['score']})" for h in hits)[:255])
    return bool(hits)


def require_screening_ok(payment: Payment) -> None:
    if payment.screening_status == Payment.Screening.HIT:
        raise PaymentError("This payment is held: a possible sanctions match is waiting for compliance review.")
    if payment.screening_status == Payment.Screening.BLOCKED:
        raise PaymentError("Compliance blocked this payment (sanctions match). It cannot be released or credited.")


@transaction.atomic
def decide_screening(payment: Payment, *, user, clear: bool, note: str, request=None) -> Payment:
    """Compliance decision on a possible match. Clear: the payment continues. Block: it stops and an AML alert
    is opened for the MLRO."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.screening_status != Payment.Screening.HIT:
        raise PaymentError("This payment is not waiting for a screening decision.")
    if payment.created_by_id == user.pk:
        raise PaymentError("You prepared or imported this payment: another person must decide (segregation of duties).")
    if not note.strip():
        raise PaymentError("Write the reason for your decision.")
    payment.screening_decided_by, payment.screening_decided_at = user, timezone.now()
    payment.screening_note = note.strip()[:255]
    if clear:
        payment.screening_status = Payment.Screening.CLEARED
        payment.save()
        if payment.status == S.ON_HOLD:
            payment.status = S.PENDING_RELEASE
            payment.save(update_fields=["status", "updated_at"])
            _request_release(payment, maker=payment.created_by, request=request)
    else:
        from core_apps.aml.models import AMLAlert

        payment.screening_status = Payment.Screening.BLOCKED
        if payment.status == S.ON_HOLD:
            payment.status, payment.note = S.REJECTED, "Blocked by compliance: sanctions match. Nothing was debited."
        else:
            payment.note = "Blocked by compliance: do not credit. Decline or return it (reason RR04)."
        payment.save()
        alert = AMLAlert.objects.create(
            scenario="sanctions_match", risk_score=95,
            summary=f"Sanctions match on {payment.get_direction_display().lower()} payment {payment.reference}"[:255],
            details={"payment": payment.reference, "amount": str(payment.amount), "currency": payment.currency,
                     "hits": payment.screening_hits, "decision": payment.screening_note})
        payment.note = (payment.note + f" AML alert {alert.reference}.")[:255]
        payment.save(update_fields=["note", "updated_at"])
    audit(request, "payment_screening_decided", actor=user, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{'cleared' if clear else 'blocked'}: {payment.screening_note}")
    return payment


def execute_release(req, checker, request):
    """Checker step (runs inside the approval's transaction): debit/post, finalise the XML, queue it."""
    payment = Payment.objects.select_for_update().select_related("account__customer", "correspondent").get(
        reference=req.payload["payment"])
    if payment.status != S.PENDING_RELEASE:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    require_screening_ok(payment)
    correspondent, gl = outgoing_settlement(payment)
    if payment.kind == Payment.Kind.BANK:
        return _release_bank_transfer(payment, req, checker, request, gl)
    txn = money.swift_debit(
        account_id=payment.account_id, amount=payment.amount, currency=payment.currency, actor=req.maker,
        approved_by=checker, counter_gl=gl,
        description=f"SWIFT payment to {payment.creditor_name}, {payment.creditor_account} "
                    f"({payment.creditor_agent_bic}) {payment.remittance_info}".strip(),
    )
    # Re-issue with today's value date and creation time; the identifiers (MsgId, UETR) are unchanged.
    msg = iso.parse(payment.xml)
    final = replace(msg, created_at=_now_iso(), transactions=[
        replace(msg.transactions[0], settlement_date=controls.value_date(payment.currency))])
    payment.xml = iso.build(final).decode("utf-8")
    payment.xml_sha256 = _sha(payment.xml)
    payment.settlement_date = final.transactions[0].settlement_date
    payment.status, payment.transaction, payment.correspondent = S.RELEASED, txn, correspondent
    payment.approved_by, payment.approved_at = checker, timezone.now()
    payment.save()
    queue_message(doc=pacs008.build_document(final), msg_type="pacs.008", msg_def=pacs008.MSG_DEF,
                  message_id=payment.message_id, to_bic=payment.instructed_agent_bic, user=checker, payment=payment,
                  summary=f"{payment.amount} {payment.currency} to {payment.creditor_name}", request=request)
    if payment.settlement_method == "COVE":
        tx = final.transactions[0]
        cover_id = new_message_id()
        cover = pacs009.Pacs009(message_id=cover_id, created_at=_now_iso(), transactions=[pacs009.FITransfer(
            instruction_id=payment.reference + "C", end_to_end_id=payment.end_to_end_id, uetr=payment.uetr,
            amount=payment.amount, currency=payment.currency, settlement_date=payment.settlement_date,
            instructing_agent_bic=settings.BANK_BIC, instructed_agent_bic=correspondent.bic,
            debtor_bic=settings.BANK_BIC, debtor_account=correspondent.account_number,
            creditor_bic=payment.creditor_agent_bic,
            underlying=pacs009.Underlying(debtor=tx.debtor, creditor=tx.creditor,
                                          remittance_info=payment.remittance_info,
                                          instructed_amount=payment.amount, currency=payment.currency))])
        queue_message(doc=pacs009.build_document(cover), msg_type="pacs.009", msg_def=pacs009.MSG_DEF,
                      message_id=cover_id, to_bic=correspondent.bic, user=checker, payment=payment, request=request,
                      summary=f"Cover (COV) for {payment.reference}")
    audit(request, "payment_released", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{txn.reference} debited; pacs.008 {payment.message_id} to outbox")
    return txn.reference


def _release_bank_transfer(payment, req, checker, request, nostro_gl):
    journal = ledger.post_journal(
        source=Journal.Source.PAYMENT_OUT, currency=payment.currency, created_by=req.maker, approved_by=checker,
        source_ref=payment.reference, description=f"pacs.009 to {payment.creditor_agent_bic} {payment.remittance_info}"[:255],
        lines=[(payment.gl_account, payment.amount, 0, f"Bank transfer {payment.reference}"),
               (nostro_gl, 0, payment.amount, f"Nostro {payment.instructed_agent_bic}")])
    msg_id = payment.message_id
    payment.settlement_date = controls.value_date(payment.currency)
    doc = pacs009.build_document(pacs009.Pacs009(message_id=msg_id, created_at=_now_iso(), transactions=[
        pacs009.FITransfer(instruction_id=payment.reference, end_to_end_id=payment.end_to_end_id, uetr=payment.uetr,
                           amount=payment.amount, currency=payment.currency, settlement_date=payment.settlement_date,
                           instructing_agent_bic=settings.BANK_BIC, instructed_agent_bic=payment.instructed_agent_bic,
                           debtor_bic=settings.BANK_BIC,
                           debtor_account=payment.correspondent.account_number if payment.correspondent else "",
                           creditor_bic=payment.creditor_agent_bic, creditor_account=payment.creditor_account,
                           remittance_info=payment.remittance_info)]))
    message = queue_message(doc=doc, msg_type="pacs.009", msg_def=pacs009.MSG_DEF, message_id=msg_id,
                            to_bic=payment.instructed_agent_bic, user=checker, payment=payment, request=request,
                            summary=f"{payment.amount} {payment.currency} to bank {payment.creditor_agent_bic}")
    payment.xml, payment.xml_sha256 = message.xml, message.xml_sha256
    payment.status, payment.approved_by, payment.approved_at = S.RELEASED, checker, timezone.now()
    payment.save()
    audit(request, "payment_released", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{journal.reference}; pacs.009 {msg_id} to outbox")
    return journal.reference


@transaction.atomic
def prepare_bank_transfer(*, maker, correspondent: CorrespondentAccount, amount: Decimal, creditor_bic: str,
                          creditor_account: str = "", gl_account: str, remittance_info: str = "",
                          document_ref: str = "", request=None) -> Payment:
    """Maker step for a bank-to-bank payment (pacs.009) out of one of our nostro accounts."""
    if correspondent.kind != CorrespondentAccount.Kind.NOSTRO or not correspondent.is_active:
        raise PaymentError("Choose one of our active nostro accounts.")
    ledger.ensure_default_chart()
    from core_apps.ledger.models import ChartAccount
    if gl_account == ledger.DEPOSITS or not ChartAccount.objects.filter(code=gl_account, is_active=True).exists():
        raise PaymentError("Choose an active GL account other than customer deposits.")
    payment = Payment(
        direction=Payment.Direction.OUTGOING, kind=Payment.Kind.BANK, status=S.PENDING_RELEASE,
        message_id=new_message_id(), end_to_end_id="NOTPROVIDED", uetr=str(uuid.uuid4()), amount=amount,
        currency=correspondent.currency, debtor_name=settings.BANK_NAME, debtor_agent_bic=settings.BANK_BIC,
        debtor_account=correspondent.account_number, creditor_name=creditor_bic, creditor_account=creditor_account,
        creditor_agent_bic=creditor_bic, instructed_agent_bic=correspondent.bic, instructing_agent_bic=settings.BANK_BIC,
        remittance_info=remittance_info, correspondent=correspondent, gl_account=gl_account, settlement_method="INDA",
        customer_instruction_ref=document_ref, created_by=maker, xml="", xml_sha256="")
    payment.instruction_id = payment.reference
    payment.save()
    req = approvals.create_request(
        kind="swift_release", maker=maker, request=request, amount=amount, currency=correspondent.currency,
        summary=f"Bank transfer pacs.009 {amount} {correspondent.currency} from nostro {correspondent.bic} to "
                f"{creditor_bic}",
        payload={"payment": payment.reference, "from_nostro": str(correspondent), "to_bank": creditor_bic,
                 "to_account": creditor_account, "debit_gl": gl_account, "details": remittance_info,
                 "supporting_document": document_ref,
                 "uetr": payment.uetr})
    payment.approval_reference = req.reference
    payment.save(update_fields=["approval_reference", "updated_at"])
    audit(request, "payment_prepared", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"pacs.009 {amount} {correspondent.currency} -> {creditor_bic}; {req.reference}")
    return payment


@transaction.atomic
def request_refund(payment: Payment, *, maker, request=None) -> Payment:
    """After the receiving bank rejected our payment, give the money back to the customer (maker step)."""
    payment = Payment.objects.select_for_update().select_related("account__customer").get(pk=payment.pk)
    if payment.direction != Payment.Direction.OUTGOING or payment.status not in (S.REJECTED_REMOTE, S.RETURNED_REMOTE):
        raise PaymentError("Only a payment rejected or returned by the receiving bank can be refunded.")
    refund_amount = payment.return_amount or payment.amount
    req = approvals.create_request(
        kind="swift_refund", maker=maker, request=request, amount=refund_amount, currency=payment.currency,
        summary=f"Refund SWIFT payment {payment.reference} {refund_amount} {payment.currency} to "
                f"{payment.account.account_number} ({payment.get_status_display().lower()})",
        payload={"payment": payment.reference, "to_account": payment.account.account_number,
                 "account_holder": payment.account.customer.full_name,
                 "reason": (payment.return_reason or f"{payment.last_status_code} {payment.last_status_reason}").strip(),
                 "original_amount": str(payment.amount)})
    payment.status, payment.approval_reference = S.REFUND_PENDING, req.reference
    payment.save()
    audit(request, "payment_refund_requested", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=req.reference)
    return payment


def execute_refund(req, checker, request):
    payment = Payment.objects.select_for_update().get(reference=req.payload["payment"])
    if payment.status != S.REFUND_PENDING:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    how = "returned" if payment.return_amount else "rejected"
    _, gl = outgoing_settlement(payment)
    txn = money.swift_credit(
        account_id=payment.account_id, amount=payment.return_amount or payment.amount, currency=payment.currency,
        actor=req.maker, approved_by=checker, counter_gl=gl,
        description=f"Refund: SWIFT payment to {payment.creditor_name} was {how} by the receiving bank "
                    f"({payment.return_reason or payment.last_status_reason or payment.last_status_code})")
    payment.status = S.REFUNDED
    payment.note = f"Refunded as {txn.reference}"
    payment.save()
    _close_inbound_messages(payment)
    audit(request, "payment_refunded", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=txn.reference)
    return txn.reference


# ------------------------------------------------------------------ incoming files
@dataclass
class ImportResult:
    message: SwiftMessage | None = None
    payments: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    lines: list = field(default_factory=list)   # what happened, for the person who imported it


def _store_incoming(*, d, message_id, counterparty, data, filename, maker, summary, request) -> SwiftMessage:
    xml = data.decode("utf-8", errors="replace")
    try:
        with transaction.atomic():
            return SwiftMessage.objects.create(
                direction=M.Direction.INCOMING, msg_type=d.name, msg_definition=d.message_definition,
                message_id=message_id[:35], counterparty_bic=counterparty[:11], status=M.Status.PROCESSED,
                summary=summary[:255], xml=xml, xml_sha256=_sha(xml), source_filename=filename[:120],
                created_by=maker)
    except IntegrityError:
        audit(request, "swift_message_duplicate", actor=maker, success=False, object_type="swift_message",
              reference=message_id[:40], failure_reason=f"{d.name} {message_id} from {counterparty} already imported")
        raise iso.IsoError(f"This {d.name} ({message_id} from {counterparty or 'unknown bank'}) was already "
                           "imported. Nothing was done.")


@transaction.atomic
def import_message(*, maker, data: bytes, filename: str = "", request=None) -> ImportResult:
    """Read any supported incoming ISO 20022 file and act on it. Raises iso.IsoError with a reason."""
    d = iso.detect(data)
    if d.name == "pacs.008":
        return _import_pacs008(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "pacs.002":
        return _import_pacs002(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "pacs.009":
        return _import_pacs009(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "pacs.004":
        return _import_pacs004(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "camt.056":
        return _import_camt056(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "camt.052":
        return _import_intraday(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "camt.057":
        return _import_notice(d, maker=maker, data=data, filename=filename, request=request)
    if d.name in ("camt.053", "camt.054"):
        return _import_statement(d, maker=maker, data=data, filename=filename, request=request)
    if d.name == "camt.029":
        return _import_camt029(d, maker=maker, data=data, filename=filename, request=request)
    raise iso.IsoError(f"{d.name} ({iso.DESCRIPTIONS.get(d.name, '')}) can be translated but not imported yet.")


def import_incoming(*, maker, data: bytes, filename: str = "", request=None) -> tuple[list, list]:
    """pacs.008 only (kept for callers that expect (created, skipped))."""
    result = import_message(maker=maker, data=data, filename=filename, request=request)
    return result.payments, result.skipped


def _import_pacs008(d, *, maker, data, filename, request) -> ImportResult:
    msg = pacs008.parse(data, detected=d)
    for tx in msg.transactions:
        if tx.creditor.agent_bic.upper() != settings.BANK_BIC and tx.instructed_agent_bic.upper() != settings.BANK_BIC:
            raise iso.IsoError(
                f"Payment {tx.end_to_end_id or tx.uetr} is for bank {tx.creditor.agent_bic or '?'}, not for us "
                f"({settings.BANK_BIC}). Nothing was imported.")
        if tx.amount != tx.amount.quantize(Decimal("0.01")):
            raise iso.IsoError(f"Amount {tx.amount} has more than two decimals. Nothing was imported.")
    first = msg.transactions[0]
    sender = (msg.header.get("from_bic") or first.instructing_agent_bic or first.debtor.agent_bic).upper()
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=msg.message_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=f"{len(msg.transactions)} incoming payment(s)")
    xml = result.message.xml
    for tx in msg.transactions:
        account = find_account(tx.creditor.account)
        note = ""
        if account is None:
            note = "No account of ours matches the beneficiary account: choose the account before crediting."
        elif account.currency != tx.currency:
            note = f"Currency {tx.currency} differs from account currency {account.currency}."
        label = f"{tx.end_to_end_id or tx.uetr} ({tx.amount} {tx.currency})"
        try:
            with transaction.atomic():
                payment = Payment.objects.create(
                    direction=Payment.Direction.INCOMING, status=S.RECEIVED, message_id=msg.message_id[:35],
                    end_to_end_id=tx.end_to_end_id[:35], instruction_id=tx.instruction_id[:35], uetr=tx.uetr[:36],
                    amount=tx.amount, currency=tx.currency, settlement_date=tx.settlement_date,
                    charge_bearer=tx.charge_bearer[:4], debtor_name=tx.debtor.name[:140],
                    debtor_account=tx.debtor.account[:34], debtor_agent_bic=tx.debtor.agent_bic[:11],
                    creditor_name=tx.creditor.name[:140], creditor_account=tx.creditor.account[:34],
                    creditor_agent_bic=tx.creditor.agent_bic[:11], instructed_agent_bic=tx.instructed_agent_bic[:11],
                    instructing_agent_bic=(tx.instructing_agent_bic or sender)[:11],
                    remittance_info=tx.remittance_info[:140], account=account, xml=xml, xml_sha256=_sha(xml),
                    source_filename=filename[:120], created_by=maker, note=note, received_in=result.message,
                    settlement_method=(msg.settlement_method or "")[:4])
        except IntegrityError:
            result.skipped.append(label)
            audit(request, "payment_import_duplicate", actor=maker, success=False, object_type="payment",
                  reference=msg.message_id[:40], failure_reason=f"Already imported: {label}")
            continue
        payment.debtor_country = (tx.debtor.country or "")[:2]
        payment.save(update_fields=["debtor_country"])
        if screen_payment(payment, request=request):
            payment.note = ("Possible sanctions match: a compliance officer must review it before crediting. "
                            + payment.note).strip()[:255]
            payment.save(update_fields=["note"])
        if payment.settlement_method == "COVE":
            _match_waiting_cover(payment, request=request, maker=maker)
        result.payments.append(payment)
        result.lines.append(f"Payment {payment.reference}: {label} from {payment.debtor_name}"
                            + (f". {note}" if note else "")
                            + (". Settled by cover: credit it once the pacs.009 cover has arrived."
                               if payment.settlement_method == "COVE" and not payment.cover_received else ""))
        audit(request, "payment_imported", actor=maker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"in {label} from {payment.debtor_agent_bic}; MsgId {msg.message_id}")
    if len(result.payments) == 1:
        result.message.payment = result.payments[0]
    if any(p.note for p in result.payments) or result.payments:
        result.message.status = M.Status.NEEDS_ACTION  # every new incoming payment waits for a credit request
    result.message.save()
    return result


def _find_payment(direction, item):
    """Our payment an answer refers to: by UETR, then our instruction id, then message id + end-to-end id."""
    qs = Payment.objects.select_for_update().filter(direction=direction)
    if item.original_uetr:
        found = qs.filter(uetr=item.original_uetr).first()
        if found:
            return found
    if direction == Payment.Direction.OUTGOING and item.original_instruction_id:
        found = qs.filter(reference=item.original_instruction_id).first()
        if found:
            return found
    if item.original_message_id and item.original_end_to_end_id:
        return qs.filter(message_id=item.original_message_id, end_to_end_id=item.original_end_to_end_id).first()
    return None


def _find_outgoing(item):
    return _find_payment(Payment.Direction.OUTGOING, item)


def _import_pacs002(d, *, maker, data, filename, request) -> ImportResult:
    rep = pacs002.parse(data, detected=d)
    sender = (rep.header.get("from_bic") or rep.items[0].instructing_agent_bic).upper()
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=rep.message_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=", ".join(f"{i.status} {i.reason_code}".strip() for i in rep.items))
    unmatched = False
    for item in rep.items:
        payment = _find_outgoing(item)
        reason = (pacs002.REASONS.get(item.reason_code, "") + (" " + item.reason_text if item.reason_text else "")).strip()
        if payment is None:
            unmatched = True
            result.lines.append(f"{item.status} for UETR {item.original_uetr or '?'}: no outgoing payment of ours "
                                "matches. Investigate with the sending bank.")
            continue
        payment.last_status_code, payment.last_status_reason = item.status[:4], (item.reason_code + " " + reason).strip()[:140]
        line = f"{payment.reference}: {item.status} ({pacs002.STATUSES.get(item.status, 'unknown status')})"
        if item.status == "RJCT" and payment.status in (S.RELEASED, S.TRANSMITTED):
            payment.status = S.REJECTED_REMOTE
            payment.note = f"Rejected by {sender}: {item.reason_code} {reason}. Refund the customer."[:255]
            result.message.status = M.Status.NEEDS_ACTION
            line += ". The customer must be refunded: open the payment and request the refund."
        elif item.status == "ACCC" and payment.status in (S.RELEASED, S.TRANSMITTED):
            payment.status = S.COMPLETED
        payment.save()
        if len(rep.items) == 1:
            result.message.payment = payment
        result.payments.append(payment)
        result.lines.append(line)
        audit(request, "payment_status_received", actor=maker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"pacs.002 {item.status} {item.reason_code} from {sender}")
    if unmatched:
        result.message.status = M.Status.NEEDS_ACTION
    result.message.save()
    return result


OPEN_INCOMING = (S.RECEIVED, S.FAILED, S.REJECTED, S.PENDING_CREDIT)


def _close_inbound_messages(payment: Payment) -> None:
    """Mark incoming files about this payment as processed once nothing is left to do on them."""
    if payment.received_in_id:
        msg = payment.received_in
        if not msg.received_payments.filter(status__in=OPEN_INCOMING).exists():
            SwiftMessage.objects.filter(pk=msg.pk).update(status=M.Status.PROCESSED)
    if payment.status in (S.REFUNDED, S.COMPLETED):
        payment.messages.filter(direction=M.Direction.INCOMING, status=M.Status.NEEDS_ACTION).update(
            status=M.Status.PROCESSED)


# ------------------------------------------------------------------ incoming pacs.009 (covers and bank transfers)
def _apply_cover(payment: Payment, *, cover_from_bic: str, message: SwiftMessage, maker, request=None) -> None:
    payment.cover_received = True
    payment.correspondent = correspondent_for(CorrespondentAccount.Kind.NOSTRO, cover_from_bic, payment.currency)
    if payment.note.startswith("Waiting for the cover"):
        payment.note = ""
    payment.save()
    SwiftMessage.objects.filter(pk=message.pk).update(status=M.Status.PROCESSED, payment=payment)
    audit(request, "payment_cover_received", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"pacs.009 COV {message.message_id} from {cover_from_bic}")


def _match_waiting_cover(payment: Payment, *, maker, request=None) -> None:
    """A cover can arrive before its pacs.008: look for one already imported with the same UETR."""
    if not payment.uetr:
        return
    for message in SwiftMessage.objects.filter(direction=M.Direction.INCOMING, msg_type="pacs.009",
                                               status=M.Status.NEEDS_ACTION, payment__isnull=True,
                                               xml__contains=payment.uetr):
        for tx in pacs009.parse(message.xml).transactions:
            if tx.is_cover and tx.uetr == payment.uetr and tx.amount == payment.amount:
                _apply_cover(payment, cover_from_bic=tx.instructing_agent_bic or message.counterparty_bic,
                             message=message, maker=maker, request=request)
                return
    payment.note = "Waiting for the cover (pacs.009): the money is not on our nostro yet."
    payment.save(update_fields=["note", "updated_at"])


def _import_pacs009(d, *, maker, data, filename, request) -> ImportResult:
    msg = pacs009.parse(data, detected=d)
    first = msg.transactions[0]
    sender = (msg.header.get("from_bic") or first.instructing_agent_bic).upper()
    for tx in msg.transactions:
        ours = settings.BANK_BIC[:8]
        if not (tx.creditor_bic[:8] == ours or tx.instructed_agent_bic[:8] == ours):
            raise iso.IsoError(f"Transfer {tx.uetr or tx.instruction_id} is for bank {tx.creditor_bic}, not for us "
                               f"({settings.BANK_BIC}). Nothing was imported.")
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=msg.message_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=", ".join(("cover " if t.is_cover else "bank transfer ")
                                                       + f"{t.amount} {t.currency}" for t in msg.transactions))
    result.message.status = M.Status.NEEDS_ACTION
    result.message.save()
    xml = result.message.xml
    for tx in msg.transactions:
        if tx.is_cover:
            payment = Payment.objects.select_for_update().filter(
                direction=Payment.Direction.INCOMING, kind=Payment.Kind.CUSTOMER, uetr=tx.uetr).first()
            if payment is None:
                result.lines.append(f"Cover {tx.amount} {tx.currency} (UETR {tx.uetr}) arrived before its pacs.008: "
                                    "it will be matched when the customer payment is imported.")
                continue
            if payment.amount != tx.amount or payment.currency != tx.currency:
                result.lines.append(f"Cover {tx.amount} {tx.currency} does not match {payment.reference} "
                                    f"({payment.amount} {payment.currency}). Investigate.")
                continue
            _apply_cover(payment, cover_from_bic=tx.instructing_agent_bic or sender, message=result.message,
                         maker=maker, request=request)
            result.message.refresh_from_db()
            result.payments.append(payment)
            result.lines.append(f"Cover received for {payment.reference}: it can now be credited.")
            continue
        try:
            with transaction.atomic():
                payment = Payment.objects.create(
                    direction=Payment.Direction.INCOMING, kind=Payment.Kind.BANK, status=S.RECEIVED,
                    message_id=msg.message_id[:35], end_to_end_id=tx.end_to_end_id[:35],
                    instruction_id=tx.instruction_id[:35], uetr=tx.uetr[:36], amount=tx.amount, currency=tx.currency,
                    settlement_date=tx.settlement_date, debtor_name=tx.debtor_bic, debtor_agent_bic=tx.debtor_bic[:11],
                    debtor_account=tx.debtor_account[:34], creditor_name=settings.BANK_NAME,
                    creditor_agent_bic=tx.creditor_bic[:11], creditor_account=tx.creditor_account[:34],
                    instructed_agent_bic=tx.instructed_agent_bic[:11],
                    instructing_agent_bic=(tx.instructing_agent_bic or sender)[:11],
                    remittance_info=tx.remittance_info[:140], xml=xml, xml_sha256=_sha(xml),
                    source_filename=filename[:120], created_by=maker, received_in=result.message,
                    settlement_method=(msg.settlement_method or "")[:4],
                    note="Bank-to-bank transfer: choose the GL account to book it to.")
        except IntegrityError:
            result.skipped.append(f"{tx.uetr} ({tx.amount} {tx.currency})")
            continue
        result.payments.append(payment)
        result.lines.append(f"Bank transfer {payment.reference}: {tx.amount} {tx.currency} from {tx.debtor_bic}. "
                            "Open it and request the booking.")
        audit(request, "payment_imported", actor=maker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"pacs.009 {tx.amount} {tx.currency} from {tx.debtor_bic}")
    if len(result.payments) == 1 and result.message.payment_id is None:
        result.message.payment = result.payments[0]
        result.message.save()
    return result


# ------------------------------------------------------------------ incoming payments
@transaction.atomic
def request_booking(payment: Payment, *, maker, gl_account: str, request=None) -> Payment:
    """Incoming bank-to-bank transfer (pacs.009): book it to a GL account (maker step)."""
    from core_apps.ledger.models import ChartAccount

    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.kind != Payment.Kind.BANK or payment.direction != Payment.Direction.INCOMING \
            or payment.status not in (S.RECEIVED, S.FAILED, S.REJECTED):
        raise PaymentError("This transfer is not waiting to be booked.")
    if gl_account == ledger.DEPOSITS or not ChartAccount.objects.filter(code=gl_account, is_active=True).exists():
        raise PaymentError("Choose an active GL account other than customer deposits.")
    require_screening_ok(payment)
    _, settlement_gl = incoming_settlement(payment)
    req = approvals.create_request(
        kind="swift_credit", maker=maker, request=request, amount=payment.amount, currency=payment.currency,
        summary=f"Book incoming bank transfer {payment.amount} {payment.currency} from {payment.debtor_agent_bic} "
                f"to GL {gl_account}",
        payload={"payment": payment.reference, "from_bank": payment.debtor_agent_bic, "credit_gl": gl_account,
                 "debit_gl": settlement_gl, "details": payment.remittance_info, "uetr": payment.uetr})
    payment.gl_account, payment.status, payment.approval_reference, payment.note = gl_account, S.PENDING_CREDIT, req.reference, ""
    payment.save()
    audit(request, "payment_credit_requested", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"GL {gl_account}; {req.reference}")
    return payment


@transaction.atomic
def request_credit(payment: Payment, *, maker, account: BankAccount, request=None) -> Payment:
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.INCOMING or payment.kind != Payment.Kind.CUSTOMER \
            or payment.status not in (S.RECEIVED, S.FAILED, S.REJECTED):
        raise PaymentError("This payment is not waiting to be credited.")
    require_screening_ok(payment)
    if payment.settlement_method == "COVE" and not payment.cover_received:
        raise PaymentError("This payment is settled by cover and the pacs.009 cover has not arrived: the money is "
                           "not on our nostro yet. Import the cover first.")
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


def _status_report_for(payment: Payment, *, status: str, user, reason_code: str = "", reason_text: str = "",
                       request=None) -> SwiftMessage:
    msg_id = new_message_id()
    rep = pacs002.StatusReport(message_id=msg_id, created_at=_now_iso(), items=[pacs002.TxStatus(
        original_message_id=payment.message_id, original_message_type="pacs.008.001.08",
        original_instruction_id=payment.instruction_id, original_end_to_end_id=payment.end_to_end_id,
        original_uetr=payment.uetr, status=status, reason_code=reason_code, reason_text=reason_text,
        instructing_agent_bic=settings.BANK_BIC, instructed_agent_bic=payment.sender_bic)])
    return queue_message(doc=pacs002.build_document(rep), msg_type="pacs.002", msg_def=pacs002.MSG_DEF,
                         message_id=msg_id, to_bic=payment.sender_bic, user=user, payment=payment, request=request,
                         summary=f"{status} {reason_code} for {payment.reference}".replace("  ", " "))


def execute_credit(req, checker, request):
    payment = Payment.objects.select_for_update().get(reference=req.payload["payment"])
    require_screening_ok(payment)
    correspondent, settlement_gl = incoming_settlement(payment)
    if payment.kind == Payment.Kind.BANK and payment.status == S.PENDING_CREDIT:
        journal = ledger.post_journal(
            source=Journal.Source.PAYMENT_IN, currency=payment.currency, created_by=req.maker, approved_by=checker,
            source_ref=payment.reference,
            description=f"pacs.009 from {payment.debtor_agent_bic} {payment.remittance_info}"[:255],
            lines=[(settlement_gl, payment.amount, 0, f"From {payment.debtor_agent_bic}"),
                   (payment.gl_account, 0, payment.amount, f"Bank transfer {payment.reference}")])
        payment.status, payment.correspondent = S.CREDITED, correspondent
        payment.approved_by, payment.approved_at = checker, timezone.now()
        payment.save()
        _close_inbound_messages(payment)
        audit(request, "payment_credited", actor=checker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"{journal.reference} booked to GL {payment.gl_account}")
        return journal.reference
    if payment.status != S.PENDING_CREDIT or payment.account_id is None:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    payment.correspondent = correspondent
    txn = money.swift_credit(
        account_id=payment.account_id, amount=payment.amount, currency=payment.currency, actor=req.maker,
        approved_by=checker, counter_gl=settlement_gl,
        description=f"SWIFT payment from {payment.debtor_name} ({payment.debtor_agent_bic}) "
                    f"{payment.remittance_info}".strip(),
    )
    payment.status, payment.transaction = S.CREDITED, txn
    payment.approved_by, payment.approved_at = checker, timezone.now()
    payment.save()
    _close_inbound_messages(payment)
    if settings.SWIFT_SEND_ACCC:
        _status_report_for(payment, status="ACCC", user=checker, request=request)
    audit(request, "payment_credited", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{txn.reference} credited to {payment.account.account_number}")
    return txn.reference


@transaction.atomic
def decline_incoming(payment: Payment, *, user, reason_code: str, reason_text: str = "", request=None) -> Payment:
    """Refuse an incoming payment that was not credited: a pacs.002 RJCT goes back to the sending bank.

    Use this before the funds are settled to us. Once they are on our nostro, send a return (pacs.004) instead.
    """
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.INCOMING or payment.status not in (S.RECEIVED, S.FAILED, S.REJECTED):
        raise PaymentError("Only an incoming payment that was not credited can be declined.")
    if reason_code not in pacs002.REASONS:
        raise PaymentError("Choose a reason code.")
    _status_report_for(payment, status="RJCT", reason_code=reason_code, reason_text=reason_text, user=user,
                       request=request)
    payment.status = S.DECLINED
    payment.note = f"Declined: {reason_code} {pacs002.REASONS[reason_code]} {reason_text}".strip()[:255]
    payment.save()
    _close_inbound_messages(payment)
    audit(request, "payment_declined", actor=user, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=payment.note)
    return payment


def on_not_executed(req) -> None:
    """Approval rejected, or approved but rolled back: record that on the payment."""
    payment = Payment.objects.filter(reference=req.payload.get("payment")).first()
    if payment is None:
        return
    rejected = req.status == req.Status.REJECTED
    why = (f"Rejected by approver: {req.decision_comment}" if rejected
           else f"Could not be posted: {req.failure_reason}")[:255]
    if payment.status in (S.PENDING_RELEASE, S.PENDING_CREDIT):
        payment.status = S.REJECTED if rejected else S.FAILED
    elif payment.status == S.REFUND_PENDING:  # the refund can be requested again
        payment.status = S.RETURNED_REMOTE if payment.return_amount else S.REJECTED_REMOTE
    elif payment.status == S.RETURN_PENDING:  # the return can be requested again
        payment.status = S.CREDITED if payment.transaction_id else S.RECEIVED
    else:
        return
    payment.note = why
    payment.save(update_fields=["status", "note", "updated_at"])


# ------------------------------------------------------------------ returns (pacs.004)
RETURNABLE = (S.RECEIVED, S.FAILED, S.REJECTED, S.CREDITED)


@transaction.atomic
def request_return(payment: Payment, *, maker, reason_code: str, reason_text: str = "", request=None) -> Payment:
    """Send an incoming payment back to the bank that sent it (maker step, a Head of Operations approves).

    If the customer was already credited, the return debits the customer again."""
    payment = Payment.objects.select_for_update().select_related("account").get(pk=payment.pk)
    if payment.direction != Payment.Direction.INCOMING or payment.kind != Payment.Kind.CUSTOMER \
            or payment.status not in RETURNABLE:
        raise PaymentError("Only an incoming customer payment that was not returned or declined can be returned.")
    if reason_code not in pacs002.REASONS:
        raise PaymentError("Choose a return reason code.")
    credited = payment.status == S.CREDITED
    if credited and payment.account.balance < payment.amount:
        raise PaymentError(f"The customer's balance ({payment.account.balance} {payment.account.currency}) is "
                           "lower than the amount: the return cannot be taken from the account.")
    req = approvals.create_request(
        kind="swift_return", maker=maker, request=request, amount=payment.amount, currency=payment.currency,
        summary=f"Return incoming SWIFT {payment.reference} {payment.amount} {payment.currency} to "
                f"{payment.sender_bic} ({reason_code})" + (f", debiting {payment.account.account_number}" if credited else ""),
        payload={"payment": payment.reference, "return_to_bank": payment.sender_bic, "payer": payment.debtor_name,
                 "reason": f"{reason_code} {pacs002.REASONS[reason_code]}", "details": reason_text,
                 "reason_code": reason_code, "debit_customer_account": payment.account.account_number if credited else "",
                 "uetr": payment.uetr})
    payment.status, payment.approval_reference = S.RETURN_PENDING, req.reference
    payment.return_reason = f"{reason_code} {reason_text}".strip()[:140]
    payment.save()
    audit(request, "payment_return_requested", actor=maker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"{reason_code}; {req.reference}")
    return payment


def execute_return(req, checker, request):
    payment = Payment.objects.select_for_update().get(reference=req.payload["payment"])
    if payment.status != S.RETURN_PENDING:
        raise PaymentError(f"Payment {payment.reference} is {payment.get_status_display().lower()}.")
    result = "no customer posting"
    if payment.transaction_id:  # the customer had been credited: take it back (Dr deposits / Cr nostro)
        txn = money.swift_debit(
            account_id=payment.account_id, amount=payment.amount, currency=payment.currency, actor=req.maker,
            approved_by=checker, counter_gl=incoming_settlement(payment)[1],
            description=f"Return of SWIFT payment from {payment.debtor_name} ({req.payload['reason']})")
        result = txn.reference
    msg_id = new_message_id()
    ret = pacs004.PaymentReturn(message_id=msg_id, created_at=_now_iso(), items=[pacs004.ReturnTx(
        return_id=payment.reference, original_message_id=payment.message_id,
        original_instruction_id=payment.instruction_id, original_end_to_end_id=payment.end_to_end_id,
        original_uetr=payment.uetr, original_amount=payment.amount, returned_amount=payment.amount,
        currency=payment.currency, settlement_date=timezone.localdate(), charge_bearer="CRED",
        instructing_agent_bic=settings.BANK_BIC, instructed_agent_bic=payment.sender_bic,
        original_debtor=iso.Party(name=payment.debtor_name, agent_bic=payment.debtor_agent_bic),
        original_creditor=iso.Party(name=payment.creditor_name, agent_bic=settings.BANK_BIC),
        reason_code=req.payload["reason_code"], reason_text=req.payload.get("details", ""))])
    queue_message(doc=pacs004.build_document(ret), msg_type="pacs.004", msg_def=pacs004.MSG_DEF, message_id=msg_id,
                  to_bic=payment.sender_bic, user=checker, payment=payment, request=request,
                  summary=f"Return {payment.amount} {payment.currency} ({req.payload['reason_code']})")
    payment.status = S.RETURNED
    payment.return_amount = payment.amount
    if payment.cancellation_status == Payment.Cancellation.RECEIVED:
        payment.cancellation_status = Payment.Cancellation.ACCEPTED
    payment.save()
    _close_inbound_messages(payment)
    payment.messages.filter(direction=M.Direction.INCOMING, status=M.Status.NEEDS_ACTION).update(
        status=M.Status.PROCESSED)
    audit(request, "payment_returned", actor=checker, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=f"pacs.004 {msg_id}; {result}")
    return result if result != "no customer posting" else msg_id


def _import_pacs004(d, *, maker, data, filename, request) -> ImportResult:
    ret = pacs004.parse(data, detected=d)
    sender = (ret.header.get("from_bic") or ret.items[0].instructing_agent_bic).upper()
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=ret.message_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=", ".join(f"return {i.returned_amount} {i.currency} {i.reason_code}"
                                                       for i in ret.items))
    result.message.status = M.Status.NEEDS_ACTION
    for item in ret.items:
        payment = _find_outgoing(item)
        if payment is None:
            result.lines.append(f"Return of {item.returned_amount} {item.currency} (UETR {item.original_uetr or '?'}): "
                                "no outgoing payment of ours matches. Investigate with the sending bank.")
            continue
        if payment.status not in (S.RELEASED, S.TRANSMITTED, S.COMPLETED, S.REJECTED_REMOTE):
            result.lines.append(f"{payment.reference} is {payment.get_status_display().lower()}: return not applied.")
            continue
        if item.currency != payment.currency or item.returned_amount > payment.amount:
            result.lines.append(f"{payment.reference}: returned {item.returned_amount} {item.currency} does not fit "
                                f"the payment ({payment.amount} {payment.currency}). Investigate.")
            continue
        payment.status, payment.return_amount = S.RETURNED_REMOTE, item.returned_amount
        payment.return_reason = f"{item.reason_code} {pacs002.REASONS.get(item.reason_code, '')} {item.reason_text}".strip()[:140]
        payment.note = f"Returned by {sender}: refund {item.returned_amount} {item.currency} to the customer."
        if payment.cancellation_status in (Payment.Cancellation.REQUESTED, Payment.Cancellation.PENDING):
            payment.cancellation_status = Payment.Cancellation.ACCEPTED
        payment.save()
        if len(ret.items) == 1:
            result.message.payment = payment
        result.payments.append(payment)
        result.lines.append(f"{payment.reference}: returned {item.returned_amount} {item.currency}. "
                            "Open the payment and request the refund to the customer.")
        audit(request, "payment_return_received", actor=maker, object_type="payment", object_id=str(payment.pk),
              reference=payment.reference, detail=f"pacs.004 {ret.message_id} {item.returned_amount} {item.reason_code}")
    result.message.save()
    return result


# ------------------------------------------------------------------ cancellations (camt.056 / camt.029)
@transaction.atomic
def request_cancellation(payment: Payment, *, user, reason_code: str, reason_text: str = "", request=None) -> Payment:
    """Ask the receiving bank to stop or send back one of our outgoing payments (camt.056). No money moves:
    if they agree, a pacs.004 return comes back and the customer is refunded from it."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.OUTGOING or payment.status not in (S.TRANSMITTED, S.COMPLETED):
        raise PaymentError("Only an outgoing payment already sent through SWIFT can be recalled.")
    if payment.cancellation_status in (Payment.Cancellation.REQUESTED, Payment.Cancellation.PENDING):
        raise PaymentError("A cancellation request is already open for this payment.")
    if reason_code not in cancellation.CANCELLATION_REASONS:
        raise PaymentError("Choose a cancellation reason.")
    case_id = new_message_id()
    req = cancellation.CancellationRequest(
        assignment_id=case_id, assigner_bic=settings.BANK_BIC, assignee_bic=payment.instructed_agent_bic,
        created_at=_now_iso(), items=[cancellation.CancelTx(
            cancellation_id=payment.reference, case_id=case_id, original_message_id=payment.message_id,
            original_instruction_id=payment.instruction_id, original_end_to_end_id=payment.end_to_end_id,
            original_uetr=payment.uetr, original_amount=payment.amount, currency=payment.currency,
            original_settlement_date=payment.settlement_date, reason_code=reason_code, reason_text=reason_text)])
    queue_message(doc=cancellation.build_056(req), msg_type="camt.056", msg_def=cancellation.MSG_DEF_056,
                  message_id=case_id, to_bic=payment.instructed_agent_bic, user=user, payment=payment, request=request,
                  summary=f"Recall {payment.reference} ({reason_code})")
    payment.cancellation_status, payment.cancellation_case_id = Payment.Cancellation.REQUESTED, case_id
    payment.cancellation_reason = f"{reason_code} {cancellation.CANCELLATION_REASONS[reason_code]} {reason_text}".strip()[:140]
    payment.save()
    audit(request, "payment_cancellation_requested", actor=user, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=payment.cancellation_reason)
    return payment


def _import_camt056(d, *, maker, data, filename, request) -> ImportResult:
    req = cancellation.parse_056(data, detected=d)
    sender = (req.header.get("from_bic") or req.assigner_bic).upper()
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=req.assignment_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=", ".join(f"recall {i.reason_code}" for i in req.items))
    result.message.status = M.Status.NEEDS_ACTION
    for item in req.items:
        payment = _find_payment(Payment.Direction.INCOMING, item)
        if payment is None:
            result.lines.append(f"Recall for UETR {item.original_uetr or '?'}: no incoming payment of ours matches. "
                                "Answer with a camt.029 refusal (NOOR) from the message page if needed.")
            continue
        payment.cancellation_status = Payment.Cancellation.RECEIVED
        payment.cancellation_case_id = (item.case_id or req.assignment_id)[:35]
        payment.cancellation_reason = (f"{item.reason_code} {cancellation.CANCELLATION_REASONS.get(item.reason_code, '')} "
                                       f"{item.reason_text}").strip()[:140]
        payment.note = f"{sender} asks to cancel this payment: accept (return it) or refuse."
        payment.save()
        if len(req.items) == 1:
            result.message.payment = payment
        result.payments.append(payment)
        result.lines.append(f"{payment.reference}: the sending bank asks to cancel ({item.reason_code}). "
                            "Open the payment to accept (return) or refuse.")
        audit(request, "payment_cancellation_received", actor=maker, object_type="payment",
              object_id=str(payment.pk), reference=payment.reference, detail=payment.cancellation_reason)
    result.message.save()
    return result


@transaction.atomic
def refuse_cancellation(payment: Payment, *, user, reason_code: str, reason_text: str = "", request=None) -> Payment:
    """Answer a camt.056 we received with a camt.029 RJCR (the money stays where it is)."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.direction != Payment.Direction.INCOMING or payment.cancellation_status != Payment.Cancellation.RECEIVED:
        raise PaymentError("There is no open cancellation request on this payment.")
    if reason_code not in cancellation.REFUSAL_REASONS:
        raise PaymentError("Choose a refusal reason.")
    res = cancellation.Resolution(
        assignment_id=new_message_id(), assigner_bic=settings.BANK_BIC, assignee_bic=payment.sender_bic,
        created_at=_now_iso(), status="RJCR", items=[cancellation.ResolutionTx(
            original_message_id=payment.message_id, original_instruction_id=payment.instruction_id,
            original_end_to_end_id=payment.end_to_end_id, original_uetr=payment.uetr, status="RJCR",
            reason_code=reason_code, reason_text=reason_text)])
    queue_message(doc=cancellation.build_029(res), msg_type="camt.029", msg_def=cancellation.MSG_DEF_029,
                  message_id=res.assignment_id, to_bic=payment.sender_bic, user=user, payment=payment,
                  request=request, summary=f"Refuse recall of {payment.reference} ({reason_code})")
    payment.cancellation_status = Payment.Cancellation.REFUSED
    payment.note = f"Recall refused: {reason_code} {cancellation.REFUSAL_REASONS[reason_code]} {reason_text}".strip()[:255]
    payment.save()
    payment.messages.filter(direction=M.Direction.INCOMING, msg_type="camt.056",
                            status=M.Status.NEEDS_ACTION).update(status=M.Status.PROCESSED)
    audit(request, "payment_cancellation_refused", actor=user, object_type="payment", object_id=str(payment.pk),
          reference=payment.reference, detail=payment.note)
    return payment


def _import_camt029(d, *, maker, data, filename, request) -> ImportResult:
    res = cancellation.parse_029(data, detected=d)
    sender = (res.header.get("from_bic") or res.assigner_bic).upper()
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=res.assignment_id, counterparty=sender, data=data,
                                     filename=filename, maker=maker, request=request,
                                     summary=", ".join(f"{i.status} {i.reason_code}".strip() for i in res.items))
    mapping = {"RJCR": Payment.Cancellation.REFUSED, "PDCR": Payment.Cancellation.PENDING,
               "CNCL": Payment.Cancellation.ACCEPTED}
    for item in res.items:
        payment = _find_outgoing(item)
        if payment is None:
            result.message.status = M.Status.NEEDS_ACTION
            result.lines.append(f"Answer {item.status} for UETR {item.original_uetr or '?'}: no payment of ours matches.")
            continue
        if item.status in mapping and payment.cancellation_status != Payment.Cancellation.ACCEPTED:
            payment.cancellation_status = mapping[item.status]
        reason = cancellation.REFUSAL_REASONS.get(item.reason_code, "")
        payment.note = (f"Recall answer from {sender}: {cancellation.RESOLUTIONS.get(item.status, item.status)}"
                        f"{' – ' + item.reason_code + ' ' + reason if item.reason_code else ''}")[:255]
        payment.save()
        if len(res.items) == 1:
            result.message.payment = payment
        result.payments.append(payment)
        result.lines.append(f"{payment.reference}: {payment.note}")
        audit(request, "payment_cancellation_answered", actor=maker, object_type="payment",
              object_id=str(payment.pk), reference=payment.reference, detail=payment.note)
    result.message.save()
    return result



# ------------------------------------------------------------------ nostro statements and reconciliation
OUT_ON_NOSTRO = (S.RELEASED, S.TRANSMITTED, S.COMPLETED, S.REJECTED_REMOTE, S.RETURNED_REMOTE, S.REFUND_PENDING,
                 S.REFUNDED)
RETURN_BACK = (S.RETURNED_REMOTE, S.REFUND_PENDING, S.REFUNDED)


def _statement_account(st, sender):
    qs = CorrespondentAccount.objects.filter(kind=CorrespondentAccount.Kind.NOSTRO, account_number=st.account)
    if st.currency:
        qs = qs.filter(currency=st.currency)
    bic = (st.servicer_bic or sender or "")[:8]
    return (qs.filter(bic__startswith=bic).first() if bic else None) or (qs.first() if qs.count() == 1 else None)


def _candidates(corr: CorrespondentAccount, entry: StatementEntry):
    taken = StatementEntry.objects.filter(match_status__in=[StatementEntry.Match.AUTO, StatementEntry.Match.MANUAL],
                                          payment__isnull=False).values("payment_id")
    base = Payment.objects.filter(currency=entry.currency).exclude(pk__in=taken)
    via = Q(correspondent=corr) | Q(instructed_agent_bic__startswith=corr.bic[:8]) | Q(
        instructing_agent_bic__startswith=corr.bic[:8])
    if entry.is_credit:
        return [(p, p.amount) for p in base.filter(via, direction=Payment.Direction.INCOMING,
                                                   status__in=[S.RECEIVED, S.PENDING_CREDIT, S.CREDITED])] + \
               [(p, p.return_amount) for p in base.filter(via, direction=Payment.Direction.OUTGOING,
                                                         status__in=RETURN_BACK)]
    return [(p, p.amount) for p in base.filter(via, direction=Payment.Direction.OUTGOING, status__in=OUT_ON_NOSTRO)] + \
           [(p, p.return_amount) for p in base.filter(via, direction=Payment.Direction.INCOMING, status=S.RETURNED)]


def auto_match(entry: StatementEntry, corr: CorrespondentAccount) -> bool:
    """Match on the references the correspondent echoed back, and the exact amount."""
    for payment, amount in _candidates(corr, entry):
        if amount != entry.amount:
            continue
        refs = (entry.uetr and entry.uetr == payment.uetr) \
            or (entry.instruction_id and entry.instruction_id in (payment.reference, payment.instruction_id)) \
            or (entry.end_to_end_id and entry.end_to_end_id not in ("", "NOTPROVIDED")
                and entry.end_to_end_id == payment.end_to_end_id)
        if refs:
            entry.payment, entry.match_status, entry.matched_at = payment, StatementEntry.Match.AUTO, timezone.now()
            entry.save()
            return True
    return False


def _import_statement(d, *, maker, data, filename, request) -> ImportResult:
    st = statements.parse(data, detected=d)
    sender = (st.header.get("from_bic") or st.servicer_bic).upper()
    corr = _statement_account(st, sender)
    if corr is None:
        raise iso.IsoError(f"No nostro account {st.account} ({st.currency}) at {st.servicer_bic or sender or '?'} is set "
                           "up under Correspondent accounts. Add it, then import the statement again.")
    result = ImportResult()
    result.message = _store_incoming(d=d, message_id=st.message_id, counterparty=sender, data=data, filename=filename,
                                     maker=maker, request=request,
                                     summary=f"{d.name} {corr.bic} {corr.currency} {len(st.entries)} entries")
    stmt = NostroStatement.objects.create(
        message=result.message, kind=d.name, correspondent=corr, statement_id=st.statement_id[:35],
        from_date=st.from_date, to_date=st.to_date, opening_balance=st.balance("OPBD") or st.balance("PRCD"),
        closing_balance=st.balance("CLBD"))
    matched = 0
    for e in st.entries:
        if e.status not in ("BOOK", ""):
            continue  # pending / information entries are not reconciled
        entry = StatementEntry.objects.create(
            statement=stmt, amount=e.amount, currency=e.currency or corr.currency, is_credit=e.credit,
            booking_date=e.booking_date, value_date=e.value_date, servicer_ref=e.servicer_ref[:35], uetr=e.uetr[:36],
            end_to_end_id=e.end_to_end_id[:35], instruction_id=e.instruction_id[:35], info=e.info[:255])
        matched += auto_match(entry, corr)
    open_count = stmt.entries.filter(match_status=StatementEntry.Match.UNMATCHED).count()
    result.message.status = M.Status.NEEDS_ACTION if open_count else M.Status.PROCESSED
    result.message.save()
    result.lines.append(f"{d.name} for {corr}: {stmt.entries.count()} entries, {matched} matched automatically, "
                        f"{open_count} to reconcile.")
    audit(request, "nostro_statement_imported", actor=maker, object_type="statement", object_id=str(stmt.pk),
          reference=st.message_id[:40], detail=result.lines[-1])
    return result


def _refresh_statement_message(entry: StatementEntry) -> None:
    stmt = entry.statement
    if not stmt.entries.filter(match_status=StatementEntry.Match.UNMATCHED).exists():
        SwiftMessage.objects.filter(pk=stmt.message_id).update(status=M.Status.PROCESSED)


@transaction.atomic
def match_entry(entry: StatementEntry, *, payment_reference: str, user, request=None) -> StatementEntry:
    entry = StatementEntry.objects.select_for_update().select_related("statement__correspondent").get(pk=entry.pk)
    if entry.match_status != StatementEntry.Match.UNMATCHED:
        raise PaymentError("This entry is already reconciled.")
    choices = {p.reference: amount for p, amount in _candidates(entry.statement.correspondent, entry)}
    if payment_reference not in choices:
        raise PaymentError("That payment cannot be matched with this entry (other account, direction or already "
                           "matched).")
    if choices[payment_reference] != entry.amount:
        raise PaymentError(f"Amounts differ ({choices[payment_reference]} vs {entry.amount}): book the difference "
                           "(e.g. charges) separately, or explain the entry.")
    entry.payment = Payment.objects.get(reference=payment_reference)
    entry.match_status, entry.matched_by, entry.matched_at = StatementEntry.Match.MANUAL, user, timezone.now()
    entry.save()
    _refresh_statement_message(entry)
    audit(request, "nostro_entry_matched", actor=user, object_type="statement_entry", object_id=str(entry.pk),
          reference=payment_reference, detail=f"{entry.signed} {entry.currency}")
    return entry


@transaction.atomic
def explain_entry(entry: StatementEntry, *, user, explanation: str, book_to_gl: str = "", request=None) -> StatementEntry:
    """Close an entry that is not a payment. With book_to_gl, a manual journal (nostro against that GL account)
    is sent for approval, e.g. correspondent charges (5020) or interest received (4020)."""
    entry = StatementEntry.objects.select_for_update().select_related("statement__correspondent").get(pk=entry.pk)
    if entry.match_status != StatementEntry.Match.UNMATCHED:
        raise PaymentError("This entry is already reconciled.")
    if not explanation.strip():
        raise PaymentError("Say what this entry is.")
    corr = entry.statement.correspondent
    note = explanation.strip()
    if book_to_gl:
        if book_to_gl == corr.gl_code:
            raise PaymentError("Choose the other side of the booking, not the nostro itself.")
        nostro_line = {"account": corr.gl_code, "debit": str(entry.amount) if entry.is_credit else "",
                       "credit": "" if entry.is_credit else str(entry.amount), "memo": f"Nostro {corr.bic}"}
        other_line = {"account": book_to_gl, "debit": "" if entry.is_credit else str(entry.amount),
                      "credit": str(entry.amount) if entry.is_credit else "", "memo": note[:120]}
        req = approvals.create_request(
            kind="manual_journal", maker=user, request=request, amount=entry.amount, currency=entry.currency,
            summary=f"Nostro {corr.bic} statement entry: {note}"[:255],
            payload={"description": f"Nostro {corr.bic} {entry.booking_date}: {note}"[:200],
                     "currency": entry.currency, "document_ref": entry.servicer_ref or f"STMT-ENTRY-{entry.pk}",
                     "lines": [nostro_line, other_line]})
        note = f"{note} (journal {req.reference} for approval)"
    entry.match_status, entry.explanation = StatementEntry.Match.EXPLAINED, note[:255]
    entry.matched_by, entry.matched_at = user, timezone.now()
    entry.save()
    _refresh_statement_message(entry)
    audit(request, "nostro_entry_explained", actor=user, object_type="statement_entry", object_id=str(entry.pk),
          detail=note)
    return entry


def reconciliation(corr: CorrespondentAccount) -> dict:
    """What a person needs to reconcile one nostro: open statement entries, our postings the bank has not shown
    yet, and the statement closing balance against our GL."""
    from django.db.models import Sum

    from core_apps.ledger.models import JournalLine

    latest = corr.statements.exclude(closing_balance=None).order_by("-to_date", "-created_at").first()
    gl = JournalLine.objects.filter(account__code=corr.gl_code, journal__currency=corr.currency)
    if latest and latest.to_date:
        gl = gl.filter(journal__posting_date__lte=latest.to_date)
    totals = gl.aggregate(d=Sum("debit"), c=Sum("credit"))
    gl_balance = (totals["d"] or Decimal("0")) - (totals["c"] or Decimal("0"))
    matched_ids = StatementEntry.objects.filter(payment__isnull=False).values("payment_id")
    via = Q(correspondent=corr) | Q(instructed_agent_bic__startswith=corr.bic[:8])
    not_on_statement = Payment.objects.filter(via, currency=corr.currency, direction=Payment.Direction.OUTGOING,
                                              status__in=OUT_ON_NOSTRO).exclude(pk__in=matched_ids)
    return {
        "open_entries": StatementEntry.objects.filter(statement__correspondent=corr,
                                                      match_status=StatementEntry.Match.UNMATCHED)
        .select_related("statement"),
        "not_on_statement": not_on_statement,
        "latest": latest, "gl_balance": gl_balance,
        "difference": (latest.closing_balance - gl_balance) if latest else None,
    }


# ------------------------------------------------------------------ intraday reports and notices to receive
def _import_intraday(d, *, maker, data, filename, request) -> ImportResult:
    """camt.052: kept for information; reconciliation is done on the end-of-day camt.053."""
    st = statements.parse(data, detected=d)
    sender = (st.header.get("from_bic") or st.servicer_bic).upper()
    corr = _statement_account(st, sender)
    result = ImportResult()
    where = str(corr) if corr else f"account {st.account} {st.currency} at {st.servicer_bic or sender or '?'}"
    booked = [e for e in st.entries if e.status in ("BOOK", "")]
    credits = sum((e.amount for e in booked if e.credit), Decimal("0"))
    debits = sum((e.amount for e in booked if not e.credit), Decimal("0"))
    balance = st.balance("ITBD") or st.balance("CLBD") or st.balance("CLAV")
    line = (f"camt.052 intraday report for {where}: {len(st.entries)} entries (in {credits:,.2f}, out {debits:,.2f})"
            + (f", balance {balance:,.2f} {st.currency}" if balance is not None else "")
            + ". For information: reconcile on the end-of-day statement (camt.053).")
    result.message = _store_incoming(d=d, message_id=st.message_id, counterparty=sender, data=data, filename=filename,
                                     maker=maker, request=request, summary=line)
    result.lines.append(line)
    audit(request, "intraday_report_imported", actor=maker, object_type="swift_message",
          object_id=str(result.message.pk), reference=st.message_id[:40], detail=line)
    return result


def _import_notice(d, *, maker, data, filename, request) -> ImportResult:
    """camt.057 from another bank: money is announced. Linked to the payment when it has already arrived."""
    n = notice.parse(data, detected=d)
    sender = (n.header.get("from_bic") or n.account_owner_bic or "").upper()
    result = ImportResult()
    found = None
    for item in n.items:
        if item.uetr:
            found = Payment.objects.filter(uetr=item.uetr, direction=Payment.Direction.INCOMING).first() or found
    summary = (f"camt.057 notice to receive {n.total:,.2f} {n.currency} from {sender or '?'}, expected "
               f"{min((i.expected_value_date for i in n.items if i.expected_value_date), default='—')}")
    result.message = _store_incoming(d=d, message_id=n.message_id, counterparty=sender, data=data, filename=filename,
                                     maker=maker, request=request, summary=summary)
    if found is not None:
        result.message.payment = found
        result.lines.append(f"{summary}. It matches incoming payment {found.reference}.")
    else:
        result.message.status = M.Status.NEEDS_ACTION
        result.lines.append(f"{summary}. No payment has arrived for it yet; watch for the pacs.008 / pacs.009 and "
                            "the statement.")
    result.message.save()
    audit(request, "notice_to_receive_imported", actor=maker, object_type="swift_message",
          object_id=str(result.message.pk), reference=n.message_id[:40], detail=result.lines[-1])
    return result


@transaction.atomic
def send_notice_to_receive(*, user, correspondent: CorrespondentAccount, amount: Decimal, value_date,
                           debtor_agent_bic: str, uetr: str = "", info: str = "", request=None) -> SwiftMessage:
    """camt.057 to the bank that holds our nostro: funds are coming to our account with them."""
    if correspondent.kind != CorrespondentAccount.Kind.NOSTRO or not correspondent.is_active:
        raise PaymentError("A notice to receive is sent to the bank holding one of our active nostro accounts.")
    if amount is None or amount <= 0:
        raise PaymentError("The amount must be greater than zero.")
    debtor_agent_bic = (debtor_agent_bic or "").strip().upper()
    if not common.is_bic(debtor_agent_bic):
        raise PaymentError("Give the BIC of the bank the money comes from.")
    if value_date < timezone.localdate():
        raise PaymentError("The expected value date is in the past.")
    message_id = new_message_id()
    n = notice.Notice(message_id=message_id, created_at=_now_iso(), notification_id=message_id,
                      account=correspondent.account_number, currency=correspondent.currency,
                      account_owner_bic=settings.BANK_BIC, account_servicer_bic=correspondent.bic,
                      items=[notice.NoticeItem(item_id=message_id, uetr=(uetr or "").strip().lower(), amount=amount,
                                               currency=correspondent.currency, expected_value_date=value_date,
                                               debtor_agent_bic=debtor_agent_bic, info=(info or "").strip())])
    return queue_message(doc=notice.build_document(n), msg_type="camt.057", msg_def=notice.MSG_DEF,
                         message_id=message_id, to_bic=correspondent.bic, user=user, request=request,
                         summary=f"Notice to receive {amount:,.2f} {correspondent.currency} on {value_date} "
                                 f"from {debtor_agent_bic}")


# ------------------------------------------------------------------ vostro statements (camt.053 out)
def _vostro_entry(line, payments: dict):
    j = line.journal
    credit = line.credit > 0
    p = payments.get(j.source_ref)
    e = statements.Entry(amount=line.credit if credit else line.debit, currency=j.currency, credit=credit,
                         booking_date=j.posting_date, value_date=j.value_date, servicer_ref=j.reference,
                         entry_ref=j.reference, info=(line.memo or j.description)[:140])
    if p is not None:
        bank = p.kind == Payment.Kind.BANK
        if credit:
            e.bank_code = "/".join(statements.BTC_FI_RECEIVED if bank else statements.BTC_RECEIVED_XB)
        else:
            e.bank_code = "/".join(statements.BTC_FI_ISSUED if bank else statements.BTC_ISSUED_XB)
        e.uetr, e.end_to_end_id, e.instruction_id = p.uetr, p.end_to_end_id, p.instruction_id
        e.message_id = p.message_id
        e.info = (p.remittance_info or e.info)[:140]
    e.reversal = j.source == Journal.Source.REVERSAL
    return e


def vostro_movements(corr: CorrespondentAccount, from_date, to_date):
    """(opening balance, lines, closing balance) of a vostro from the GL, from the holder's point of view:
    positive = we owe them (credit balance on our 'due to banks' account)."""
    from django.db.models import Sum

    from core_apps.ledger.models import JournalLine

    if corr.kind != CorrespondentAccount.Kind.VOSTRO:
        raise PaymentError("Statements are produced for vostro accounts (accounts other banks hold with us).")
    if from_date > to_date:
        raise PaymentError("The period starts after it ends.")
    shared = CorrespondentAccount.objects.filter(kind=CorrespondentAccount.Kind.VOSTRO, gl_code=corr.gl_code,
                                                 currency=corr.currency).exclude(pk=corr.pk)
    if shared.exists():
        raise PaymentError(f"GL {corr.gl_code} also mirrors the vostro of {shared.first().bic}: give each vostro its "
                           "own GL account, or the statement would mix two banks' money.")
    base = JournalLine.objects.filter(account__code=corr.gl_code, journal__currency=corr.currency)
    before = base.filter(journal__posting_date__lt=from_date).aggregate(d=Sum("debit"), c=Sum("credit"))
    opening = (before["c"] or Decimal("0")) - (before["d"] or Decimal("0"))
    lines = list(base.filter(journal__posting_date__gte=from_date, journal__posting_date__lte=to_date)
                 .select_related("journal").order_by("journal__posting_date", "journal__created_at", "pk"))
    closing = opening + sum((l.credit - l.debit for l in lines), Decimal("0"))
    return opening, lines, closing


@transaction.atomic
def send_vostro_statement(*, user, correspondent: CorrespondentAccount, from_date, to_date, request=None) -> SwiftMessage:
    """camt.053 of a vostro account to the bank that owns it, built from our ledger."""
    corr = correspondent
    opening, lines, closing = vostro_movements(corr, from_date, to_date)
    refs = {l.journal.source_ref for l in lines if l.journal.source_ref}
    payments = {}
    for p in Payment.objects.filter(Q(reference__in=refs) | Q(transaction__reference__in=refs)).select_related(
            "transaction"):
        payments[p.reference] = p
        if p.transaction_id:
            payments[p.transaction.reference] = p
    sequence = SwiftMessage.objects.filter(direction=M.Direction.OUTGOING, msg_type="camt.053",
                                           counterparty_bic=corr.bic).count() + 1
    message_id = new_message_id()
    st = statements.Statement(
        kind="camt.053", message_id=message_id, created_at=_now_iso(),
        statement_id=f"{corr.currency}{to_date:%Y%m%d}{sequence:04d}", sequence=str(sequence),
        account=corr.account_number, currency=corr.currency, servicer_bic=settings.BANK_BIC,
        from_date=from_date, to_date=to_date,
        balances=[("OPBD", opening, from_date), ("CLBD", closing, to_date)],
        entries=[_vostro_entry(l, payments) for l in lines])
    return queue_message(doc=statements.build_053(st), msg_type="camt.053", msg_def=statements.MSG_DEF_053,
                         message_id=message_id, to_bic=corr.bic, user=user, request=request,
                         summary=f"Vostro statement {corr.currency} {from_date} to {to_date}: {len(lines)} entries, "
                                 f"closing {closing:,.2f}")
