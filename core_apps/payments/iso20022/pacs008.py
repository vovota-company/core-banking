"""pacs.008 – FI to FI Customer Credit Transfer (CBPR+ version pacs.008.001.08 on output; any 001.xx on input)."""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from .common import (XSD, IsoError, Party, Reader, account, agent, amount_text, detect, document, finish, load,
                     money, party, sub, to_bytes)

NS_PREFIX = XSD + "pacs.008.001."
VERSION = "08"
NAMESPACE = NS_PREFIX + VERSION
MSG_DEF = "pacs.008.001.08"

CHARGE_BEARERS = {
    "SHAR": "Shared (SHA): the sender pays our charges, the beneficiary pays the charges of their bank",
    "DEBT": "Sender pays all charges (OUR)",
    "CRED": "Beneficiary pays all charges (BEN)",
    "SLEV": "Charges follow the rules of the payment scheme",
}
SETTLEMENT_METHODS = {
    "INDA": "INDA: the receiving bank settles by debiting the account the sending bank holds with it (nostro)",
    "INGA": "INGA: the sending bank settles by crediting the account the receiving bank holds with it (vostro)",
    "COVE": "COVE: settled through a separate cover payment (pacs.009 COV) between correspondent banks",
    "CLRG": "CLRG: settled through a clearing system",
}

Pacs008Error = IsoError  # kept for callers written before the other message types existed


@dataclass
class CreditTransfer:
    instruction_id: str = ""
    end_to_end_id: str = ""
    transaction_id: str = ""
    uetr: str = ""
    amount: Decimal = Decimal("0")
    currency: str = ""
    settlement_date: date | None = None
    instructed_amount: Decimal | None = None
    instructed_currency: str = ""
    charge_bearer: str = ""
    instructing_agent_bic: str = ""
    instructed_agent_bic: str = ""
    intermediary_bics: list = field(default_factory=list)
    debtor: Party = field(default_factory=Party)
    creditor: Party = field(default_factory=Party)
    remittance_info: str = ""
    purpose: str = ""


@dataclass
class Pacs008:
    message_id: str = ""
    created_at: str = ""
    number_of_transactions: int = 0
    settlement_method: str = ""
    version: str = VERSION
    transactions: list = field(default_factory=list)
    header: dict = field(default_factory=dict)


def build_document(msg: Pacs008):
    doc, root = document(NAMESPACE, "FIToFICstmrCdtTrf")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", msg.message_id)
    sub(hdr, "CreDtTm", msg.created_at)
    sub(hdr, "NbOfTxs", len(msg.transactions))
    sub(sub(hdr, "SttlmInf"), "SttlmMtd", msg.settlement_method or "INDA")
    for tx in msg.transactions:
        t = sub(root, "CdtTrfTxInf")
        pid = sub(t, "PmtId")
        sub(pid, "InstrId", tx.instruction_id)
        sub(pid, "EndToEndId", tx.end_to_end_id or "NOTPROVIDED")
        if tx.transaction_id:
            sub(pid, "TxId", tx.transaction_id)
        sub(pid, "UETR", tx.uetr)
        sub(t, "IntrBkSttlmAmt", amount_text(tx.amount), Ccy=tx.currency)
        sub(t, "IntrBkSttlmDt", tx.settlement_date.isoformat())
        sub(t, "InstdAmt", amount_text(tx.instructed_amount or tx.amount), Ccy=tx.instructed_currency or tx.currency)
        sub(t, "ChrgBr", tx.charge_bearer or "SHAR")
        agent(t, "InstgAgt", tx.instructing_agent_bic)
        agent(t, "InstdAgt", tx.instructed_agent_bic)
        for i, bic in enumerate(tx.intermediary_bics[:3], start=1):
            agent(t, f"IntrmyAgt{i}", bic)
        party(t, "Dbtr", tx.debtor)
        account(t, "DbtrAcct", tx.debtor)
        agent(t, "DbtrAgt", tx.debtor.agent_bic, tx.debtor.agent_name)
        agent(t, "CdtrAgt", tx.creditor.agent_bic, tx.creditor.agent_name)
        party(t, "Cdtr", tx.creditor)
        account(t, "CdtrAcct", tx.creditor)
        if tx.purpose:
            sub(sub(t, "Purp"), "Cd", tx.purpose)
        if tx.remittance_info:
            sub(sub(t, "RmtInf"), "Ustrd", tx.remittance_info[:140])
    return finish(doc, NAMESPACE)


def build(msg: Pacs008) -> bytes:
    """The bare pacs.008.001.08 Document (UTF-8, with XML declaration)."""
    return to_bytes(build_document(msg))


def parse(data: bytes | str, detected=None) -> Pacs008:
    d = detected or detect(data)
    if d.name != "pacs.008":
        raise IsoError(f"This is a {d.name} message, not a pacs.008 (FI to FI customer credit transfer).")
    body, r = d.body, Reader(d.namespace)
    msg = Pacs008(version=d.version.split(".")[-1], header=d.header)
    hdr = r.find(body, "GrpHdr")
    msg.message_id = r.text(hdr, "MsgId")
    msg.created_at = r.text(hdr, "CreDtTm")
    msg.settlement_method = r.text(hdr, "SttlmInf/SttlmMtd")
    if not msg.message_id:
        raise IsoError("The group header has no message identification (MsgId).")
    nb = r.text(hdr, "NbOfTxs")
    for tx_el in r.findall(body, "CdtTrfTxInf"):
        tx = CreditTransfer()
        tx.instruction_id = r.text(tx_el, "PmtId/InstrId")
        tx.end_to_end_id = r.text(tx_el, "PmtId/EndToEndId")
        tx.transaction_id = r.text(tx_el, "PmtId/TxId")
        tx.uetr = r.text(tx_el, "PmtId/UETR").lower()
        amount, ccy = r.amount(tx_el, "IntrBkSttlmAmt")
        if amount is None or len(ccy) != 3:
            raise IsoError("A transaction has no interbank settlement amount with a currency.")
        tx.amount, tx.currency = amount, ccy
        tx.instructed_amount, tx.instructed_currency = r.amount(tx_el, "InstdAmt")
        sd = r.text(tx_el, "IntrBkSttlmDt")
        if sd:
            try:
                tx.settlement_date = date.fromisoformat(sd)
            except ValueError:
                raise IsoError(f"Settlement date '{sd}' is not a valid date.")
        tx.charge_bearer = r.text(tx_el, "ChrgBr")
        tx.instructing_agent_bic = r.bic(tx_el, "InstgAgt") or r.bic(hdr, "InstgAgt")
        tx.instructed_agent_bic = r.bic(tx_el, "InstdAgt") or r.bic(hdr, "InstdAgt")
        tx.intermediary_bics = [b for b in (r.bic(tx_el, f"IntrmyAgt{i}") for i in (1, 2, 3)) if b]
        tx.debtor = r.party(tx_el, "Dbtr", "DbtrAcct", "DbtrAgt")
        tx.creditor = r.party(tx_el, "Cdtr", "CdtrAcct", "CdtrAgt")
        tx.remittance_info = " ".join(
            (u.text or "").strip() for u in r.findall(tx_el, "RmtInf/Ustrd") if (u.text or "").strip())
        tx.purpose = r.text(tx_el, "Purp/Cd") or r.text(tx_el, "Purp/Prtry")
        msg.transactions.append(tx)
    if not msg.transactions:
        raise IsoError("The message holds no credit transfer (CdtTrfTxInf).")
    msg.number_of_transactions = len(msg.transactions)
    if nb and nb != str(len(msg.transactions)):
        raise IsoError(f"The header announces {nb} transaction(s) but the message holds {len(msg.transactions)}.")
    return msg


# ------------------------------------------------------------------ translate
def when(value: str) -> str:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M %Z").strip()
    except (ValueError, AttributeError):
        return value or "—"


def party_rows(label, p: Party):
    addr = ", ".join(x for x in [*p.address_lines, p.country] if x)
    return [
        (f"{label} name", p.name or "—", ""),
        (f"{label} address", addr or "—", ""),
        (f"{label} account", p.account or "—", "IBAN" if p.account_is_iban else "Account number (not an IBAN)"),
        (f"{label}'s bank (BIC)", p.agent_bic or "—", p.agent_name),
    ]


def header_rows(header: dict):
    if not header:
        return []
    return [("SWIFT header (AppHdr)", f"{header.get('from_bic')} → {header.get('to_bic')}",
             f"Business message {header.get('biz_msg_id')} · {header.get('service') or 'no service'}")]


def translate(msg: Pacs008) -> list[dict]:
    """Plain-language view: a list of sections, each {"title", "rows": [(label, value, explanation)]}."""
    sections = [{"title": "Message", "rows": [
        ("Type", f"pacs.008.001.{msg.version}", "FI to FI Customer Credit Transfer: one bank tells another to "
                                                 "pay money to a customer"),
        ("Message ID (MsgId)", msg.message_id, "Unique reference the sending bank gave this message"),
        ("Created", when(msg.created_at), ""),
        ("Number of payments", str(msg.number_of_transactions), ""),
        ("Settlement method", msg.settlement_method or "—", SETTLEMENT_METHODS.get(msg.settlement_method, "")),
        *header_rows(msg.header),
    ]}]
    for i, tx in enumerate(msg.transactions, start=1):
        title = f"Payment {i}" if len(msg.transactions) > 1 else "Payment"
        rows = [
            ("Amount to settle", money(tx.amount, tx.currency), "Interbank settlement amount (IntrBkSttlmAmt)"),
            ("Amount instructed by the customer", money(tx.instructed_amount, tx.instructed_currency),
             "Before any charges were deducted (InstdAmt)"),
            ("Value date", tx.settlement_date.isoformat() if tx.settlement_date else "—",
             "Interbank settlement date (IntrBkSttlmDt)"),
            ("Charges", tx.charge_bearer or "—", CHARGE_BEARERS.get(tx.charge_bearer, "")),
            ("UETR", tx.uetr or "—", "Unique end-to-end transaction reference: tracks the payment through SWIFT gpi"),
            ("End-to-end ID", tx.end_to_end_id or "—", "The customer's own reference, passed unchanged to the beneficiary"),
            ("Instruction ID", tx.instruction_id or "—", "Reference between the two banks"),
            ("Purpose", tx.purpose or "—", "Purpose code"),
            ("Message to beneficiary", tx.remittance_info or "—", "Remittance information"),
        ]
        sections.append({"title": f"{title}: amount and references", "rows": rows})
        sections.append({"title": f"{title}: who pays (debtor)", "rows": party_rows("Payer", tx.debtor)})
        sections.append({"title": f"{title}: who receives (creditor)", "rows": party_rows("Beneficiary", tx.creditor)})
        route = [
            ("Sent by bank (InstgAgt)", tx.instructing_agent_bic or "—", "The bank that sent this message"),
            ("Sent to bank (InstdAgt)", tx.instructed_agent_bic or "—", "The bank that must act on this message"),
        ]
        route += [(f"Intermediary bank {n}", bic, "") for n, bic in enumerate(tx.intermediary_bics, start=1)]
        sections.append({"title": f"{title}: route through the banks", "rows": route})
    return sections


__all__ = ["CreditTransfer", "Pacs008", "build", "build_document", "parse", "translate", "load"]
