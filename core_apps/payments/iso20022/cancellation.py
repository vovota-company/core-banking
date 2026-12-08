"""Cancellations: camt.056 (FI to FI payment cancellation request) and camt.029 (resolution of investigation).

camt.056.001.08 asks the receiving bank to stop or send back a payment. The answer is either a pacs.004
return (accepted) or a camt.029.001.09 with status RJCR (refused) or PDCR (pending).
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import XSD, IsoError, Reader, amount_text, detect, document, finish, money, sub
from .pacs008 import header_rows, when

NS_056 = XSD + "camt.056.001.08"
MSG_DEF_056 = "camt.056.001.08"
NS_029 = XSD + "camt.029.001.09"
MSG_DEF_029 = "camt.029.001.09"

CANCELLATION_REASONS = {
    "DUPL": "Duplicate payment",
    "FRAD": "Fraudulent origin",
    "TECH": "Technical problem",
    "CUST": "Requested by the customer",
    "AM09": "Wrong amount",
    "AC03": "Wrong beneficiary account",
    "UPAY": "Undue payment",
    "CUTA": "Cancelled on request: investigation fee",
}
RESOLUTIONS = {
    "CNCL": "Cancelled as requested (a return follows)",
    "RJCR": "Cancellation refused",
    "PDCR": "Cancellation pending",
}
REFUSAL_REASONS = {
    "ARDT": "Already returned",
    "AC04": "Account closed",
    "AM04": "Insufficient funds on the beneficiary account",
    "CUST": "The beneficiary refused to return the money",
    "LEGL": "Legal decision",
    "NOAS": "No answer from the beneficiary",
    "NOOR": "Original payment never received",
    "AGNT": "Agent decision",
}


def _assignment(parent, assignment_id, assigner_bic, assignee_bic, created_at):
    a = sub(parent, "Assgnmt")
    sub(a, "Id", assignment_id)
    sub(sub(sub(sub(a, "Assgnr"), "Agt"), "FinInstnId"), "BICFI", assigner_bic)
    sub(sub(sub(sub(a, "Assgne"), "Agt"), "FinInstnId"), "BICFI", assignee_bic)
    sub(a, "CreDtTm", created_at)


def _read_assignment(r, body):
    a = r.find(body, "Assgnmt")
    return {"id": r.text(a, "Id"), "assigner": r.bic(a, "Assgnr/Agt"), "assignee": r.bic(a, "Assgne/Agt"),
            "created_at": r.text(a, "CreDtTm")}


@dataclass
class CancelTx:
    cancellation_id: str = ""
    case_id: str = ""
    original_message_id: str = ""
    original_message_type: str = "pacs.008.001.08"
    original_instruction_id: str = ""
    original_end_to_end_id: str = ""
    original_uetr: str = ""
    original_amount: Decimal | None = None
    currency: str = ""
    original_settlement_date: date | None = None
    reason_code: str = ""
    reason_text: str = ""


@dataclass
class CancellationRequest:
    assignment_id: str = ""
    assigner_bic: str = ""
    assignee_bic: str = ""
    created_at: str = ""
    items: list = field(default_factory=list)
    header: dict = field(default_factory=dict)

    @property
    def message_id(self):
        return self.assignment_id


def build_056(req: CancellationRequest):
    doc, root = document(NS_056, "FIToFIPmtCxlReq")
    _assignment(root, req.assignment_id, req.assigner_bic, req.assignee_bic, req.created_at)
    und = sub(root, "Undrlyg")
    for it in req.items:
        t = sub(und, "TxInf")
        sub(t, "CxlId", it.cancellation_id)
        case = sub(t, "Case")
        sub(case, "Id", it.case_id or it.cancellation_id)
        sub(sub(sub(sub(case, "Cretr"), "Agt"), "FinInstnId"), "BICFI", req.assigner_bic)
        og = sub(t, "OrgnlGrpInf")
        sub(og, "OrgnlMsgId", it.original_message_id)
        sub(og, "OrgnlMsgNmId", it.original_message_type)
        if it.original_instruction_id:
            sub(t, "OrgnlInstrId", it.original_instruction_id)
        sub(t, "OrgnlEndToEndId", it.original_end_to_end_id or "NOTPROVIDED")
        if it.original_uetr:
            sub(t, "OrgnlUETR", it.original_uetr)
        if it.original_amount is not None:
            sub(t, "OrgnlIntrBkSttlmAmt", amount_text(it.original_amount), Ccy=it.currency)
        if it.original_settlement_date:
            sub(t, "OrgnlIntrBkSttlmDt", it.original_settlement_date.isoformat())
        rsn = sub(t, "CxlRsnInf")
        sub(sub(rsn, "Rsn"), "Cd", it.reason_code)
        if it.reason_text:
            sub(rsn, "AddtlInf", it.reason_text[:105])
    return finish(doc, NS_056)


def parse_056(data, detected=None) -> CancellationRequest:
    d = detected or detect(data)
    if d.name != "camt.056":
        raise IsoError(f"This is a {d.name} message, not a camt.056 cancellation request.")
    r, body = Reader(d.namespace), d.body
    a = _read_assignment(r, body)
    req = CancellationRequest(assignment_id=a["id"], assigner_bic=a["assigner"], assignee_bic=a["assignee"],
                              created_at=a["created_at"], header=d.header)
    if not req.assignment_id:
        raise IsoError("The cancellation request has no assignment identification (Assgnmt/Id).")
    for t in r.findall(body, "Undrlyg/TxInf"):
        amount, ccy = r.amount(t, "OrgnlIntrBkSttlmAmt")
        sd = r.text(t, "OrgnlIntrBkSttlmDt")
        try:
            settlement = date.fromisoformat(sd) if sd else None
        except ValueError:
            settlement = None
        req.items.append(CancelTx(
            cancellation_id=r.text(t, "CxlId"), case_id=r.text(t, "Case/Id"),
            original_message_id=r.text(t, "OrgnlGrpInf/OrgnlMsgId"),
            original_message_type=r.text(t, "OrgnlGrpInf/OrgnlMsgNmId"),
            original_instruction_id=r.text(t, "OrgnlInstrId"), original_end_to_end_id=r.text(t, "OrgnlEndToEndId"),
            original_uetr=r.text(t, "OrgnlUETR").lower(), original_amount=amount, currency=ccy,
            original_settlement_date=settlement,
            reason_code=r.text(t, "CxlRsnInf/Rsn/Cd") or r.text(t, "CxlRsnInf/Rsn/Prtry"),
            reason_text=" ".join((x.text or "").strip() for x in r.findall(t, "CxlRsnInf/AddtlInf"))))
    if not req.items:
        raise IsoError("The cancellation request names no payment (Undrlyg/TxInf).")
    return req


def translate_056(req: CancellationRequest) -> list[dict]:
    sections = [{"title": "Message", "rows": [
        ("Type", "camt.056", "Cancellation request: the sending bank asks to stop or send back a payment"),
        ("Assignment ID", req.assignment_id, ""),
        ("From bank", req.assigner_bic or "—", ""), ("To bank", req.assignee_bic or "—", ""),
        ("Created", when(req.created_at), ""), *header_rows(req.header)]}]
    for i, it in enumerate(req.items, start=1):
        sections.append({"title": f"Payment {i} to cancel" if len(req.items) > 1 else "Payment to cancel", "rows": [
            ("Reason", it.reason_code or "—", CANCELLATION_REASONS.get(it.reason_code, "")),
            ("Details", it.reason_text or "—", ""),
            ("Original amount", money(it.original_amount, it.currency), ""),
            ("Original UETR", it.original_uetr or "—", ""),
            ("Original end-to-end ID", it.original_end_to_end_id or "—", ""),
            ("Original message", f"{it.original_message_type} {it.original_message_id}", ""),
            ("Case ID", it.case_id or "—", "Quote it in every exchange about this case")]})
    return sections


@dataclass
class ResolutionTx:
    original_message_id: str = ""
    original_message_type: str = "pacs.008.001.08"
    original_instruction_id: str = ""
    original_end_to_end_id: str = ""
    original_uetr: str = ""
    status: str = ""             # CNCL / RJCR / PDCR
    reason_code: str = ""
    reason_text: str = ""


@dataclass
class Resolution:
    assignment_id: str = ""
    assigner_bic: str = ""
    assignee_bic: str = ""
    created_at: str = ""
    status: str = ""
    items: list = field(default_factory=list)
    header: dict = field(default_factory=dict)

    @property
    def message_id(self):
        return self.assignment_id


def build_029(res: Resolution):
    doc, root = document(NS_029, "RsltnOfInvstgtn")
    _assignment(root, res.assignment_id, res.assigner_bic, res.assignee_bic, res.created_at)
    sub(sub(root, "Sts"), "Conf", res.status)
    details = sub(root, "CxlDtls")
    for it in res.items:
        t = sub(details, "TxInfAndSts")
        og = sub(t, "OrgnlGrpInf")
        sub(og, "OrgnlMsgId", it.original_message_id)
        sub(og, "OrgnlMsgNmId", it.original_message_type)
        if it.original_instruction_id:
            sub(t, "OrgnlInstrId", it.original_instruction_id)
        sub(t, "OrgnlEndToEndId", it.original_end_to_end_id or "NOTPROVIDED")
        if it.original_uetr:
            sub(t, "OrgnlUETR", it.original_uetr)
        sub(t, "TxCxlSts", it.status)
        if it.reason_code:
            rsn = sub(t, "CxlStsRsnInf")
            sub(sub(rsn, "Rsn"), "Cd", it.reason_code)
            if it.reason_text:
                sub(rsn, "AddtlInf", it.reason_text[:105])
    return finish(doc, NS_029)


def parse_029(data, detected=None) -> Resolution:
    d = detected or detect(data)
    if d.name != "camt.029":
        raise IsoError(f"This is a {d.name} message, not a camt.029 resolution of investigation.")
    r, body = Reader(d.namespace), d.body
    a = _read_assignment(r, body)
    res = Resolution(assignment_id=a["id"], assigner_bic=a["assigner"], assignee_bic=a["assignee"],
                     created_at=a["created_at"], status=r.text(body, "Sts/Conf"), header=d.header)
    if not res.assignment_id:
        raise IsoError("The resolution has no assignment identification (Assgnmt/Id).")
    for t in r.findall(body, "CxlDtls/TxInfAndSts"):
        res.items.append(ResolutionTx(
            original_message_id=r.text(t, "OrgnlGrpInf/OrgnlMsgId"),
            original_message_type=r.text(t, "OrgnlGrpInf/OrgnlMsgNmId"),
            original_instruction_id=r.text(t, "OrgnlInstrId"), original_end_to_end_id=r.text(t, "OrgnlEndToEndId"),
            original_uetr=r.text(t, "OrgnlUETR").lower(), status=r.text(t, "TxCxlSts") or res.status,
            reason_code=r.text(t, "CxlStsRsnInf/Rsn/Cd") or r.text(t, "CxlStsRsnInf/Rsn/Prtry"),
            reason_text=" ".join((x.text or "").strip() for x in r.findall(t, "CxlStsRsnInf/AddtlInf"))))
    if not res.items:
        raise IsoError("The resolution names no payment (CxlDtls/TxInfAndSts).")
    return res


def translate_029(res: Resolution) -> list[dict]:
    sections = [{"title": "Message", "rows": [
        ("Type", "camt.029", "Resolution of investigation: the answer to a cancellation request"),
        ("Assignment ID", res.assignment_id, ""), ("From bank", res.assigner_bic or "—", ""),
        ("Overall answer", res.status or "—", RESOLUTIONS.get(res.status, "")),
        ("Created", when(res.created_at), ""), *header_rows(res.header)]}]
    for i, it in enumerate(res.items, start=1):
        sections.append({"title": f"Payment {i}" if len(res.items) > 1 else "Payment", "rows": [
            ("Answer", it.status or "—", RESOLUTIONS.get(it.status, "")),
            ("Reason", it.reason_code or "—", REFUSAL_REASONS.get(it.reason_code, "")),
            ("Details", it.reason_text or "—", ""),
            ("Original UETR", it.original_uetr or "—", ""),
            ("Original end-to-end ID", it.original_end_to_end_id or "—", "")]})
    return sections


class _Module:
    """Adapters so the package can dispatch by message name."""

    def __init__(self, parse, translate):
        self.parse, self.translate = parse, translate


camt056 = _Module(parse_056, translate_056)
camt029 = _Module(parse_029, translate_029)
