"""ISO 20022 pacs.008 (FI to FI Customer Credit Transfer): build, read and "translate".

* `build()` writes a pacs.008.001.08 document (the version SWIFT CBPR+ uses for cross-border payments).
* `parse()` reads any pacs.008.001.xx document, also when it is wrapped in a SWIFT envelope or a
  Business Application Header, and returns plain Python objects. It never resolves DTDs or entities.
* `translate()` turns a parsed message into labelled, plain-language sections for the staff portal and PDF.

Only the elements the bank uses are read or written; anything else in an incoming message is kept in the
stored original XML, which is always what gets downloaded.
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as safe_fromstring

NS_PREFIX = "urn:iso:std:iso:20022:tech:xsd:pacs.008.001."
VERSION = "08"
NAMESPACE = NS_PREFIX + VERSION

BIC_RE = re.compile(r"^[A-Z0-9]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")
IBAN_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")
CCY_RE = re.compile(r"^[A-Z]{3}$")
# ISO 20022 "restricted" character set for SWIFT (FIN-X): what the counterparty's systems will accept.
SWIFT_TEXT_RE = re.compile(r"^[A-Za-z0-9/\-?:().,'+ ]*$")

CHARGE_BEARERS = {
    "SHAR": "Shared (SHA): the sender pays our charges, the beneficiary pays the charges of their bank",
    "DEBT": "Sender pays all charges (OUR)",
    "CRED": "Beneficiary pays all charges (BEN)",
    "SLEV": "Charges follow the rules of the payment scheme",
}
SETTLEMENT_METHODS = {
    "INDA": "INDA: the receiving bank settles by debiting the account the sending bank holds with it (nostro)",
    "INGA": "INGA: the sending bank settles by crediting the account the receiving bank holds with it (vostro)",
    "COVE": "COVE: settled through a separate cover payment (pacs.009) between correspondent banks",
    "CLRG": "CLRG: settled through a clearing system",
}


class Pacs008Error(ValueError):
    """The file is not a pacs.008 message this bank can read."""


@dataclass
class Party:
    name: str = ""
    address_lines: list = field(default_factory=list)
    country: str = ""
    account: str = ""          # IBAN or other account identifier
    account_is_iban: bool = False
    agent_bic: str = ""        # the party's bank
    agent_name: str = ""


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


# ------------------------------------------------------------------ validation helpers
def is_bic(value: str) -> bool:
    return bool(BIC_RE.match((value or "").strip().upper()))


def normalise_iban(value: str) -> str:
    return re.sub(r"\s+", "", value or "").upper()


def is_iban(value: str) -> bool:
    """Format check plus the ISO 13616 mod-97 checksum."""
    iban = normalise_iban(value)
    if not IBAN_RE.match(iban):
        return False
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


# ------------------------------------------------------------------ build
def _sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, tag, attrs)
    if text is not None:
        el.text = str(text)
    return el


def _agent(parent, tag, bic, name=""):
    fin = _sub(_sub(parent, tag), "FinInstnId")
    _sub(fin, "BICFI", bic)
    if name:
        _sub(fin, "Nm", name[:140])


def _party(parent, tag, p: Party):
    el = _sub(parent, tag)
    _sub(el, "Nm", p.name[:140])
    if p.address_lines or p.country:
        adr = _sub(el, "PstlAdr")
        if p.country:
            _sub(adr, "Ctry", p.country)
        for line in p.address_lines[:3]:
            _sub(adr, "AdrLine", line[:70])


def _account(parent, tag, p: Party):
    ident = _sub(_sub(parent, tag), "Id")
    if p.account_is_iban:
        _sub(ident, "IBAN", normalise_iban(p.account))
    else:
        _sub(_sub(ident, "Othr"), "Id", p.account[:34])


def _amount(value: Decimal) -> str:
    return f"{Decimal(value):.2f}"


def build(msg: Pacs008) -> bytes:
    """Serialise one pacs.008.001.08 document (UTF-8, with XML declaration)."""
    ET.register_namespace("", NAMESPACE)
    q = lambda tag: f"{{{NAMESPACE}}}{tag}"  # noqa: E731
    doc = ET.Element(q("Document"))
    root = _sub(doc, q("FIToFICstmrCdtTrf"))
    # ElementTree needs qualified names on every element; build unqualified, then qualify in one pass.
    hdr = _sub(root, "GrpHdr")
    _sub(hdr, "MsgId", msg.message_id)
    _sub(hdr, "CreDtTm", msg.created_at)
    _sub(hdr, "NbOfTxs", len(msg.transactions))
    _sub(_sub(hdr, "SttlmInf"), "SttlmMtd", msg.settlement_method or "INDA")
    for tx in msg.transactions:
        t = _sub(root, "CdtTrfTxInf")
        pid = _sub(t, "PmtId")
        _sub(pid, "InstrId", tx.instruction_id)
        _sub(pid, "EndToEndId", tx.end_to_end_id or "NOTPROVIDED")
        if tx.transaction_id:
            _sub(pid, "TxId", tx.transaction_id)
        _sub(pid, "UETR", tx.uetr)
        _sub(t, "IntrBkSttlmAmt", _amount(tx.amount), Ccy=tx.currency)
        _sub(t, "IntrBkSttlmDt", tx.settlement_date.isoformat())
        _sub(t, "InstdAmt", _amount(tx.instructed_amount or tx.amount), Ccy=tx.instructed_currency or tx.currency)
        _sub(t, "ChrgBr", tx.charge_bearer or "SHAR")
        _agent(t, "InstgAgt", tx.instructing_agent_bic)
        _agent(t, "InstdAgt", tx.instructed_agent_bic)
        for i, bic in enumerate(tx.intermediary_bics[:3], start=1):
            _agent(t, f"IntrmyAgt{i}", bic)
        _party(t, "Dbtr", tx.debtor)
        _account(t, "DbtrAcct", tx.debtor)
        _agent(t, "DbtrAgt", tx.debtor.agent_bic, tx.debtor.agent_name)
        _agent(t, "CdtrAgt", tx.creditor.agent_bic, tx.creditor.agent_name)
        _party(t, "Cdtr", tx.creditor)
        _account(t, "CdtrAcct", tx.creditor)
        if tx.purpose:
            _sub(_sub(t, "Purp"), "Cd", tx.purpose)
        if tx.remittance_info:
            _sub(_sub(t, "RmtInf"), "Ustrd", tx.remittance_info[:140])
    for el in root.iter():
        if not el.tag.startswith("{"):
            el.tag = q(el.tag)
    ET.indent(doc, space="  ")
    return ET.tostring(doc, encoding="utf-8", xml_declaration=True)


# ------------------------------------------------------------------ parse
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Reader:
    def __init__(self, ns: str):
        self.ns = ns

    def path(self, p: str) -> str:
        return "/".join(f"{{{self.ns}}}{part}" for part in p.split("/"))

    def find(self, el, p):
        return None if el is None else el.find(self.path(p))

    def text(self, el, p) -> str:
        found = self.find(el, p)
        return (found.text or "").strip() if found is not None else ""

    def amount(self, el, p):
        found = self.find(el, p)
        if found is None:
            return None, ""
        try:
            value = Decimal((found.text or "").strip())
        except InvalidOperation:
            raise Pacs008Error(f"{_local(found.tag)} is not a valid amount.")
        if value <= 0:
            raise Pacs008Error(f"{_local(found.tag)} must be greater than zero.")
        return value, (found.get("Ccy") or "").strip().upper()

    def bic(self, el, p) -> str:
        return self.text(el, p + "/FinInstnId/BICFI") or self.text(el, p + "/FinInstnId/BIC")

    def party(self, tx, party_tag, account_tag, agent_tag) -> Party:
        p = Party()
        node = self.find(tx, party_tag)
        if node is not None:
            p.name = self.text(node, "Nm")
            adr = self.find(node, "PstlAdr")
            if adr is not None:
                p.country = self.text(adr, "Ctry")
                p.address_lines = [(a.text or "").strip() for a in adr.findall(self.path("AdrLine"))]
                if not p.address_lines:  # structured address
                    parts = [self.text(adr, k) for k in ("StrtNm", "BldgNb", "PstCd", "TwnNm")]
                    line = " ".join(x for x in parts if x)
                    p.address_lines = [line] if line else []
        iban = self.text(tx, account_tag + "/Id/IBAN")
        p.account, p.account_is_iban = (iban, True) if iban else (self.text(tx, account_tag + "/Id/Othr/Id"), False)
        p.agent_bic = self.bic(tx, agent_tag)
        p.agent_name = self.text(tx, agent_tag + "/FinInstnId/Nm")
        return p


def parse(data: bytes | str) -> Pacs008:
    """Read a pacs.008 document. Raises Pacs008Error with a reason a person can act on."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        root = safe_fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        raise Pacs008Error("The file contains a DTD or entity declarations, which are refused for security.")
    except ET.ParseError as exc:
        raise Pacs008Error(f"The file is not well-formed XML ({exc}).")
    body = next((el for el in root.iter() if _local(el.tag) == "FIToFICstmrCdtTrf"), None)
    if body is None:
        raise Pacs008Error("This is not a pacs.008 (FI to FI customer credit transfer) message.")
    ns = body.tag[1:].split("}", 1)[0] if body.tag.startswith("{") else ""
    if not ns.startswith(NS_PREFIX):
        raise Pacs008Error(f"Unexpected namespace '{ns or 'none'}': expected {NS_PREFIX}xx.")
    r = _Reader(ns)
    msg = Pacs008(version=ns[len(NS_PREFIX):])
    hdr = r.find(body, "GrpHdr")
    msg.message_id = r.text(hdr, "MsgId")
    msg.created_at = r.text(hdr, "CreDtTm")
    msg.settlement_method = r.text(hdr, "SttlmInf/SttlmMtd")
    if not msg.message_id:
        raise Pacs008Error("The group header has no message identification (MsgId).")
    nb = r.text(hdr, "NbOfTxs")
    for tx_el in body.findall(r.path("CdtTrfTxInf")):
        tx = CreditTransfer()
        tx.instruction_id = r.text(tx_el, "PmtId/InstrId")
        tx.end_to_end_id = r.text(tx_el, "PmtId/EndToEndId")
        tx.transaction_id = r.text(tx_el, "PmtId/TxId")
        tx.uetr = r.text(tx_el, "PmtId/UETR").lower()
        amount, ccy = r.amount(tx_el, "IntrBkSttlmAmt")
        if amount is None or not CCY_RE.match(ccy):
            raise Pacs008Error("A transaction has no interbank settlement amount with a currency.")
        tx.amount, tx.currency = amount, ccy
        tx.instructed_amount, tx.instructed_currency = r.amount(tx_el, "InstdAmt")
        sd = r.text(tx_el, "IntrBkSttlmDt")
        if sd:
            try:
                tx.settlement_date = date.fromisoformat(sd)
            except ValueError:
                raise Pacs008Error(f"Settlement date '{sd}' is not a valid date.")
        tx.charge_bearer = r.text(tx_el, "ChrgBr")
        tx.instructing_agent_bic = r.bic(tx_el, "InstgAgt") or r.bic(hdr, "InstgAgt")
        tx.instructed_agent_bic = r.bic(tx_el, "InstdAgt") or r.bic(hdr, "InstdAgt")
        tx.intermediary_bics = [b for b in (r.bic(tx_el, f"IntrmyAgt{i}") for i in (1, 2, 3)) if b]
        tx.debtor = r.party(tx_el, "Dbtr", "DbtrAcct", "DbtrAgt")
        tx.creditor = r.party(tx_el, "Cdtr", "CdtrAcct", "CdtrAgt")
        tx.remittance_info = " ".join(
            (u.text or "").strip() for u in tx_el.findall(r.path("RmtInf/Ustrd")) if (u.text or "").strip())
        tx.purpose = r.text(tx_el, "Purp/Cd") or r.text(tx_el, "Purp/Prtry")
        msg.transactions.append(tx)
    if not msg.transactions:
        raise Pacs008Error("The message holds no credit transfer (CdtTrfTxInf).")
    msg.number_of_transactions = len(msg.transactions)
    if nb and nb != str(len(msg.transactions)):
        raise Pacs008Error(f"The header announces {nb} transaction(s) but the message holds {len(msg.transactions)}.")
    return msg


# ------------------------------------------------------------------ translate
def _money(value, ccy):
    return f"{value:,.2f} {ccy}" if value is not None else "—"


def _party_rows(label, p: Party):
    addr = ", ".join(x for x in [*p.address_lines, p.country] if x)
    return [
        (f"{label} name", p.name or "—", ""),
        (f"{label} address", addr or "—", ""),
        (f"{label} account", p.account or "—", "IBAN" if p.account_is_iban else "Account number (not an IBAN)"),
        (f"{label}'s bank (BIC)", p.agent_bic or "—", p.agent_name),
    ]


def translate(msg: Pacs008) -> list[dict]:
    """Plain-language view: a list of sections, each {"title", "rows": [(label, value, explanation)]}."""
    created = msg.created_at
    try:
        created = datetime.fromisoformat(msg.created_at.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M %Z").strip()
    except ValueError:
        pass
    sections = [{"title": "Message", "rows": [
        ("Type", f"pacs.008.001.{msg.version}", "FI to FI Customer Credit Transfer: one bank tells another to "
                                                 "pay money to a customer"),
        ("Message ID (MsgId)", msg.message_id, "Unique reference the sending bank gave this message"),
        ("Created", created, ""),
        ("Number of payments", str(msg.number_of_transactions), ""),
        ("Settlement method", msg.settlement_method or "—", SETTLEMENT_METHODS.get(msg.settlement_method, "")),
    ]}]
    for i, tx in enumerate(msg.transactions, start=1):
        title = f"Payment {i}" if len(msg.transactions) > 1 else "Payment"
        rows = [
            ("Amount to settle", _money(tx.amount, tx.currency), "Interbank settlement amount (IntrBkSttlmAmt)"),
            ("Amount instructed by the customer", _money(tx.instructed_amount, tx.instructed_currency),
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
        sections.append({"title": f"{title}: who pays (debtor)", "rows": _party_rows("Payer", tx.debtor)})
        sections.append({"title": f"{title}: who receives (creditor)", "rows": _party_rows("Beneficiary", tx.creditor)})
        route = [
            ("Sent by bank (InstgAgt)", tx.instructing_agent_bic or "—", "The bank that sent this message"),
            ("Sent to bank (InstdAgt)", tx.instructed_agent_bic or "—", "The bank that must act on this message"),
        ]
        route += [(f"Intermediary bank {n}", bic, "") for n, bic in enumerate(tx.intermediary_bics, start=1)]
        sections.append({"title": f"{title}: route through the banks", "rows": route})
    return sections
