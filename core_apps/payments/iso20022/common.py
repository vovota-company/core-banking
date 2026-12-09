"""Shared ISO 20022 helpers: safe XML loading, message detection, building blocks and the SWIFT envelope.

Incoming files are parsed with defusedxml (no DTDs, no entities, no external references). Outgoing files are
written as a SWIFT `RequestPayload` holding the Business Application Header (head.001.001.02, as CBPR+
requires) followed by the message `Document`, or as the bare Document when SWIFT_FILE_FORMAT=document.
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as safe_fromstring

XSD = "urn:iso:std:iso:20022:tech:xsd:"
HEAD_NS = XSD + "head.001.001.02"
CBPR_SERVICE = "swift.cbprplus.02"

BIC_RE = re.compile(r"^[A-Z0-9]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")
IBAN_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")
CCY_RE = re.compile(r"^[A-Z]{3}$")
# ISO 20022 restricted character set used on SWIFT (FIN-X compatible).
SWIFT_TEXT_RE = re.compile(r"^[A-Za-z0-9/\-?:().,'+ ]*$")

# Document root element -> message name. Used to recognise an uploaded file.
BODIES = {
    "FIToFICstmrCdtTrf": "pacs.008",
    "FIToFIPmtStsRpt": "pacs.002",
    "PmtRtr": "pacs.004",
    "FICdtTrf": "pacs.009",
    "FIToFIPmtCxlReq": "camt.056",
    "NtfctnToRcv": "camt.057",
    "RsltnOfInvstgtn": "camt.029",
    "BkToCstmrAcctRpt": "camt.052",
    "BkToCstmrStmt": "camt.053",
    "BkToCstmrDbtCdtNtfctn": "camt.054",
}
DESCRIPTIONS = {
    "pacs.008": "Customer credit transfer: one bank tells another to pay money to a customer",
    "pacs.002": "Payment status report: accepted, settled, credited or rejected",
    "pacs.004": "Payment return: money sent back after settlement",
    "pacs.009": "Financial institution credit transfer: bank-to-bank payment, or the cover for a customer payment",
    "camt.056": "Cancellation request: the sender asks to stop or recall a payment",
    "camt.029": "Resolution of investigation: the answer to a cancellation request",
    "camt.052": "Intraday account report: bookings on an account so far today (for information)",
    "camt.057": "Notice to receive: a bank tells the account-holding bank that money is coming to the account",
    "camt.053": "Account statement: end-of-day statement of an account (e.g. our nostro)",
    "camt.054": "Debit/credit notification: one or more bookings on an account (e.g. our nostro)",
}


class IsoError(ValueError):
    """The file is not an ISO 20022 message this bank can read. The text says why, for a person."""


@dataclass
class Party:
    name: str = ""
    address_lines: list = field(default_factory=list)
    country: str = ""
    account: str = ""          # IBAN or other account identifier
    account_is_iban: bool = False
    agent_bic: str = ""        # the party's bank
    agent_name: str = ""


# ------------------------------------------------------------------ validation
def is_bic(value: str) -> bool:
    return bool(BIC_RE.match((value or "").strip().upper()))


def normalise_iban(value: str) -> str:
    return re.sub(r"\s+", "", value or "").upper()


def is_iban(value: str) -> bool:
    """Format check plus the ISO 13616 mod-97 checksum."""
    iban = normalise_iban(value)
    if not IBAN_RE.match(iban):
        return False
    digits = "".join(str(int(ch, 36)) for ch in iban[4:] + iban[:4])
    return int(digits) % 97 == 1


# ------------------------------------------------------------------ building
def sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, tag, attrs)
    if text is not None:
        el.text = str(text)
    return el


def agent(parent, tag, bic, name=""):
    fin = sub(sub(parent, tag), "FinInstnId")
    sub(fin, "BICFI", bic)
    if name:
        sub(fin, "Nm", name[:140])


def party(parent, tag, p: Party):
    el = sub(parent, tag)
    sub(el, "Nm", (p.name or "NOTPROVIDED")[:140])
    if p.address_lines or p.country:
        adr = sub(el, "PstlAdr")
        if p.country:
            sub(adr, "Ctry", p.country)
        for line in p.address_lines[:3]:
            sub(adr, "AdrLine", line[:70])


def account(parent, tag, p: Party):
    ident = sub(sub(parent, tag), "Id")
    if p.account_is_iban:
        sub(ident, "IBAN", normalise_iban(p.account))
    else:
        sub(sub(ident, "Othr"), "Id", p.account[:34])


def amount_text(value) -> str:
    return f"{Decimal(value):.2f}"


def document(namespace: str, body_tag: str):
    """(Document element, body element). Children are added unqualified; call `finish()` to qualify them."""
    doc = ET.Element(f"{{{namespace}}}Document")
    return doc, ET.SubElement(doc, f"{{{namespace}}}{body_tag}")


def _qualify(root, namespace):
    for el in root.iter():
        if not el.tag.startswith("{"):
            el.tag = f"{{{namespace}}}{el.tag}"


def finish(doc, namespace: str) -> ET.Element:
    _qualify(doc, namespace)
    return doc


def _ns_of(el) -> str:
    return el.tag[1:].split("}", 1)[0] if el.tag.startswith("{") else ""


def _plain_copy(el):
    copy = ET.Element(local(el.tag), dict(el.attrib))
    copy.text, copy.tail = el.text, el.tail
    for child in el:
        copy.append(_plain_copy(child))
    return copy


def _fragment(el, level=0) -> str:
    """One element serialised with its namespace as the default xmlns (no ns0: prefixes, thread-safe)."""
    copy = _plain_copy(el)
    if _ns_of(el):
        copy.set("xmlns", _ns_of(el))
    ET.indent(copy, space="  ", level=level)
    return ET.tostring(copy, encoding="unicode")


def to_bytes(doc) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + _fragment(doc) + "\n").encode("utf-8")


def app_header(*, from_bic, to_bic, biz_msg_id, msg_def_id, created_at, related=None):
    """Business Application Header (head.001.001.02) as CBPR+ requires it."""
    hdr = ET.Element(f"{{{HEAD_NS}}}AppHdr")
    sub(sub(sub(sub(hdr, "Fr"), "FIId"), "FinInstnId"), "BICFI", from_bic)
    sub(sub(sub(sub(hdr, "To"), "FIId"), "FinInstnId"), "BICFI", to_bic)
    sub(hdr, "BizMsgIdr", biz_msg_id[:35])
    sub(hdr, "MsgDefIdr", msg_def_id)
    sub(hdr, "BizSvc", CBPR_SERVICE)
    sub(hdr, "CreDt", created_at)
    if related:  # e.g. the header of the message this one answers
        rltd = sub(hdr, "Rltd")
        sub(sub(sub(sub(rltd, "Fr"), "FIId"), "FinInstnId"), "BICFI", related["from_bic"])
        sub(sub(sub(sub(rltd, "To"), "FIId"), "FinInstnId"), "BICFI", related["to_bic"])
        sub(rltd, "BizMsgIdr", related["biz_msg_id"][:35])
        sub(rltd, "MsgDefIdr", related["msg_def_id"])
        sub(rltd, "CreDt", related.get("created_at", created_at))
    _qualify(hdr, HEAD_NS)
    return hdr


def envelope(doc, header, file_format: str = "requestpayload") -> bytes:
    """The file the SWIFT interface (Alliance Access / Lite2) picks up."""
    if file_format == "document" or header is None:
        return to_bytes(doc)
    body = "\n  ".join([_fragment(header, 1), _fragment(doc, 1)])
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<RequestPayload>\n  {body}\n</RequestPayload>\n'.encode("utf-8")


# ------------------------------------------------------------------ reading
def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def load(data: bytes | str):
    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        return safe_fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        raise IsoError("The file contains a DTD or entity declarations, which are refused for security.")
    except ET.ParseError as exc:
        raise IsoError(f"The file is not well-formed XML ({exc}).")


@dataclass
class Detected:
    name: str            # e.g. "pacs.008"
    version: str         # e.g. "001.08"
    namespace: str
    body: ET.Element
    header: dict

    @property
    def message_definition(self) -> str:
        return f"{self.name}.{self.version}"


def detect(data: bytes | str, root=None) -> Detected:
    """Recognise which ISO 20022 message a file holds (also inside a SWIFT envelope with an AppHdr)."""
    root = load(data) if root is None else root
    body = next((el for el in root.iter() if local(el.tag) in BODIES), None)
    if body is None:
        raise IsoError("This file holds no ISO 20022 message the bank handles (" + ", ".join(
            sorted(set(BODIES.values()))) + ").")
    name = BODIES[local(body.tag)]
    ns = body.tag[1:].split("}", 1)[0] if body.tag.startswith("{") else ""
    prefix = XSD + name + "."
    if not ns.startswith(prefix):
        raise IsoError(f"Unexpected namespace '{ns or 'none'}' for {name}: expected {prefix}xxx.xx.")
    return Detected(name=name, version=ns[len(prefix):], namespace=ns, body=body, header=read_header(root))


def read_header(root) -> dict:
    hdr = next((el for el in root.iter() if local(el.tag) == "AppHdr"), None)
    if hdr is None:
        return {}
    ns = hdr.tag[1:].split("}", 1)[0] if hdr.tag.startswith("{") else ""
    r = Reader(ns)
    return {"from_bic": r.text(hdr, "Fr/FIId/FinInstnId/BICFI"), "to_bic": r.text(hdr, "To/FIId/FinInstnId/BICFI"),
            "biz_msg_id": r.text(hdr, "BizMsgIdr"), "msg_def_id": r.text(hdr, "MsgDefIdr"),
            "service": r.text(hdr, "BizSvc"), "created_at": r.text(hdr, "CreDt")}


class Reader:
    """Namespace-aware lookups with short paths such as 'GrpHdr/MsgId'."""

    def __init__(self, ns: str):
        self.ns = ns

    def path(self, p: str) -> str:
        if not self.ns:
            return p
        return "/".join(f"{{{self.ns}}}{part}" for part in p.split("/"))

    def find(self, el, p):
        return None if el is None else el.find(self.path(p))

    def findall(self, el, p):
        return [] if el is None else el.findall(self.path(p))

    def text(self, el, p) -> str:
        found = self.find(el, p)
        return (found.text or "").strip() if found is not None else ""

    def amount(self, el, p, *, allow_zero=False):
        found = self.find(el, p)
        if found is None:
            return None, ""
        try:
            value = Decimal((found.text or "").strip())
        except InvalidOperation:
            raise IsoError(f"{local(found.tag)} is not a valid amount.")
        if value < 0 or (value == 0 and not allow_zero):
            raise IsoError(f"{local(found.tag)} must be greater than zero.")
        return value, (found.get("Ccy") or "").strip().upper()

    def bic(self, el, p) -> str:
        return (self.text(el, p + "/FinInstnId/BICFI") or self.text(el, p + "/FinInstnId/BIC")).upper()

    def party(self, tx, party_tag, account_tag, agent_tag) -> Party:
        p = Party()
        node = self.find(tx, party_tag)
        if node is not None:
            p.name = self.text(node, "Nm")
            adr = self.find(node, "PstlAdr")
            if adr is not None:
                p.country = self.text(adr, "Ctry")
                p.address_lines = [(a.text or "").strip() for a in self.findall(adr, "AdrLine")]
                if not p.address_lines:  # structured address
                    line = " ".join(x for x in (self.text(adr, k) for k in ("StrtNm", "BldgNb", "PstCd", "TwnNm")) if x)
                    p.address_lines = [line] if line else []
        iban = self.text(tx, account_tag + "/Id/IBAN")
        p.account, p.account_is_iban = (iban, True) if iban else (self.text(tx, account_tag + "/Id/Othr/Id"), False)
        p.agent_bic = self.bic(tx, agent_tag)
        p.agent_name = self.text(tx, agent_tag + "/FinInstnId/Nm")
        return p


def money(value, ccy) -> str:
    return f"{value:,.2f} {ccy}" if value is not None else "—"
