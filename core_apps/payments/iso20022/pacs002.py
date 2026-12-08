"""pacs.002 – FI to FI Payment Status Report (pacs.002.001.10 on output, any 001.xx on input)."""

from dataclasses import dataclass, field

from .common import XSD, IsoError, Reader, agent, detect, document, finish, sub
from .pacs008 import header_rows, when

NAMESPACE = XSD + "pacs.002.001.10"
MSG_DEF = "pacs.002.001.10"

STATUSES = {
    "ACTC": "Accepted after technical validation",
    "ACCP": "Accepted after customer profile check",
    "ACSP": "Accepted, settlement in progress",
    "ACSC": "Accepted, settlement completed (debtor side)",
    "ACCC": "Accepted, credited to the beneficiary's account",
    "ACWC": "Accepted with change",
    "PDNG": "Pending: further checks before it is accepted or rejected",
    "RJCT": "Rejected: the payment will not be executed",
}
FINAL_OK = {"ACCC", "ACSC"}

# ISO external status / return / cancellation reason codes most used on SWIFT.
REASONS = {
    "AC01": "Incorrect account number",
    "AC03": "Invalid creditor account number",
    "AC04": "Account closed",
    "AC06": "Account blocked",
    "AC07": "Creditor account closed",
    "AG01": "Transaction forbidden on this type of account",
    "AG02": "Invalid bank operation code",
    "AM02": "Amount exceeds the allowed maximum",
    "AM04": "Insufficient funds",
    "AM05": "Duplicate payment",
    "AM09": "Wrong amount",
    "BE01": "Beneficiary name does not match the account",
    "BE04": "Missing or incorrect creditor address",
    "CURR": "Incorrect currency",
    "CUST": "Requested by the customer",
    "DUPL": "Duplicate payment",
    "FF01": "Invalid file format",
    "FOCR": "Following a cancellation request",
    "FRAD": "Fraudulent origin",
    "LEGL": "Legal decision",
    "MS02": "Reason not specified (customer)",
    "MS03": "Reason not specified (agent)",
    "NARR": "See the narrative",
    "RC01": "Bank identifier (BIC) incorrect",
    "RR01": "Missing debtor account or identification (regulatory)",
    "RR02": "Missing debtor name or address (regulatory)",
    "RR03": "Missing creditor name or address (regulatory)",
    "RR04": "Regulatory reason (e.g. sanctions)",
    "TECH": "Technical problem",
    "UPAY": "Undue payment",
}


@dataclass
class TxStatus:
    original_message_id: str = ""
    original_message_type: str = ""
    original_instruction_id: str = ""
    original_end_to_end_id: str = ""
    original_uetr: str = ""
    status: str = ""
    reason_code: str = ""
    reason_text: str = ""
    instructing_agent_bic: str = ""
    instructed_agent_bic: str = ""


@dataclass
class StatusReport:
    message_id: str = ""
    created_at: str = ""
    items: list = field(default_factory=list)
    header: dict = field(default_factory=dict)


def build_document(rep: StatusReport):
    doc, root = document(NAMESPACE, "FIToFIPmtStsRpt")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", rep.message_id)
    sub(hdr, "CreDtTm", rep.created_at)
    for it in rep.items:
        t = sub(root, "TxInfAndSts")
        og = sub(t, "OrgnlGrpInf")
        sub(og, "OrgnlMsgId", it.original_message_id)
        sub(og, "OrgnlMsgNmId", it.original_message_type)
        if it.original_instruction_id:
            sub(t, "OrgnlInstrId", it.original_instruction_id)
        sub(t, "OrgnlEndToEndId", it.original_end_to_end_id or "NOTPROVIDED")
        if it.original_uetr:
            sub(t, "OrgnlUETR", it.original_uetr)
        sub(t, "TxSts", it.status)
        if it.reason_code or it.reason_text:
            sri = sub(t, "StsRsnInf")
            if it.reason_code:
                sub(sub(sri, "Rsn"), "Cd", it.reason_code)
            if it.reason_text:
                sub(sri, "AddtlInf", it.reason_text[:105])
        agent(t, "InstgAgt", it.instructing_agent_bic)
        agent(t, "InstdAgt", it.instructed_agent_bic)
    return finish(doc, NAMESPACE)


def parse(data, detected=None) -> StatusReport:
    d = detected or detect(data)
    if d.name != "pacs.002":
        raise IsoError(f"This is a {d.name} message, not a pacs.002 status report.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    rep = StatusReport(message_id=r.text(hdr, "MsgId"), created_at=r.text(hdr, "CreDtTm"), header=d.header)
    if not rep.message_id:
        raise IsoError("The status report has no message identification (MsgId).")
    group = r.find(body, "OrgnlGrpInfAndSts")
    for t in r.findall(body, "TxInfAndSts"):
        rep.items.append(TxStatus(
            original_message_id=r.text(t, "OrgnlGrpInf/OrgnlMsgId") or r.text(group, "OrgnlMsgId"),
            original_message_type=r.text(t, "OrgnlGrpInf/OrgnlMsgNmId") or r.text(group, "OrgnlMsgNmId"),
            original_instruction_id=r.text(t, "OrgnlInstrId"),
            original_end_to_end_id=r.text(t, "OrgnlEndToEndId"),
            original_uetr=r.text(t, "OrgnlUETR").lower(),
            status=r.text(t, "TxSts") or r.text(group, "GrpSts"),
            reason_code=r.text(t, "StsRsnInf/Rsn/Cd") or r.text(t, "StsRsnInf/Rsn/Prtry"),
            reason_text=" ".join((a.text or "").strip() for a in r.findall(t, "StsRsnInf/AddtlInf")),
            instructing_agent_bic=r.bic(t, "InstgAgt"),
            instructed_agent_bic=r.bic(t, "InstdAgt"),
        ))
    if not rep.items:
        raise IsoError("The status report holds no transaction status (TxInfAndSts).")
    return rep


def translate(rep: StatusReport) -> list[dict]:
    sections = [{"title": "Message", "rows": [
        ("Type", "pacs.002", "Payment status report: what happened to a payment that was sent"),
        ("Message ID (MsgId)", rep.message_id, ""),
        ("Created", when(rep.created_at), ""),
        *header_rows(rep.header),
    ]}]
    for i, it in enumerate(rep.items, start=1):
        sections.append({"title": f"Status {i}" if len(rep.items) > 1 else "Status", "rows": [
            ("Status", it.status, STATUSES.get(it.status, "")),
            ("Reason", it.reason_code or "—", REASONS.get(it.reason_code, "")),
            ("Details", it.reason_text or "—", ""),
            ("About message", f"{it.original_message_type} {it.original_message_id}".strip() or "—", ""),
            ("Original UETR", it.original_uetr or "—", "Tracking reference of the payment this report is about"),
            ("Original end-to-end ID", it.original_end_to_end_id or "—", ""),
            ("Original instruction ID", it.original_instruction_id or "—", ""),
            ("Sent by bank", it.instructing_agent_bic or "—", ""),
        ]})
    return sections
