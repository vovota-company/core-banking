"""pacs.004 – Payment Return (pacs.004.001.09 on output, any 001.xx on input).

A return sends settled money back to the bank that sent it, e.g. the account is closed, the name does not
match, or the sender recalled the payment (camt.056) and we accepted.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import XSD, IsoError, Party, Reader, agent, amount_text, detect, document, finish, money, party, sub
from .pacs002 import REASONS
from .pacs008 import header_rows, when

NAMESPACE = XSD + "pacs.004.001.09"
MSG_DEF = "pacs.004.001.09"


@dataclass
class ReturnTx:
    return_id: str = ""
    original_message_id: str = ""
    original_message_type: str = "pacs.008.001.08"
    original_instruction_id: str = ""
    original_end_to_end_id: str = ""
    original_uetr: str = ""
    original_amount: Decimal | None = None
    returned_amount: Decimal = Decimal("0")
    currency: str = ""
    settlement_date: date | None = None
    charge_bearer: str = "CRED"
    instructing_agent_bic: str = ""
    instructed_agent_bic: str = ""
    original_debtor: Party = field(default_factory=Party)     # who paid originally (gets the money back)
    original_creditor: Party = field(default_factory=Party)
    reason_code: str = ""
    reason_text: str = ""


@dataclass
class PaymentReturn:
    message_id: str = ""
    created_at: str = ""
    settlement_method: str = "INDA"
    items: list = field(default_factory=list)
    header: dict = field(default_factory=dict)


def build_document(ret: PaymentReturn):
    doc, root = document(NAMESPACE, "PmtRtr")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", ret.message_id)
    sub(hdr, "CreDtTm", ret.created_at)
    sub(hdr, "NbOfTxs", len(ret.items))
    sub(sub(hdr, "SttlmInf"), "SttlmMtd", ret.settlement_method)
    for it in ret.items:
        t = sub(root, "TxInf")
        sub(t, "RtrId", it.return_id)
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
        sub(t, "RtrdIntrBkSttlmAmt", amount_text(it.returned_amount), Ccy=it.currency)
        sub(t, "IntrBkSttlmDt", it.settlement_date.isoformat())
        sub(t, "ChrgBr", it.charge_bearer)
        agent(t, "InstgAgt", it.instructing_agent_bic)
        agent(t, "InstdAgt", it.instructed_agent_bic)
        chain = sub(t, "RtrChain")
        dbtr = sub(chain, "Dbtr")
        party(dbtr, "Pty", it.original_debtor)
        if it.original_debtor.agent_bic:
            agent(chain, "DbtrAgt", it.original_debtor.agent_bic)
        if it.original_creditor.agent_bic:
            agent(chain, "CdtrAgt", it.original_creditor.agent_bic)
        cdtr = sub(chain, "Cdtr")
        party(cdtr, "Pty", it.original_creditor)
        rsn = sub(t, "RtrRsnInf")
        sub(sub(rsn, "Rsn"), "Cd", it.reason_code)
        if it.reason_text:
            sub(rsn, "AddtlInf", it.reason_text[:105])
    return finish(doc, NAMESPACE)


def parse(data, detected=None) -> PaymentReturn:
    d = detected or detect(data)
    if d.name != "pacs.004":
        raise IsoError(f"This is a {d.name} message, not a pacs.004 payment return.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    ret = PaymentReturn(message_id=r.text(hdr, "MsgId"), created_at=r.text(hdr, "CreDtTm"),
                        settlement_method=r.text(hdr, "SttlmInf/SttlmMtd"), header=d.header)
    if not ret.message_id:
        raise IsoError("The return has no message identification (MsgId).")
    for t in r.findall(body, "TxInf"):
        returned, ccy = r.amount(t, "RtrdIntrBkSttlmAmt")
        if returned is None or len(ccy) != 3:
            raise IsoError("A return has no returned amount with a currency (RtrdIntrBkSttlmAmt).")
        original, _ = r.amount(t, "OrgnlIntrBkSttlmAmt")
        sd = r.text(t, "IntrBkSttlmDt")
        try:
            settlement = date.fromisoformat(sd) if sd else None
        except ValueError:
            raise IsoError(f"Settlement date '{sd}' is not a valid date.")
        chain = r.find(t, "RtrChain")
        debtor, creditor = Party(), Party()
        if chain is not None:
            debtor.name = r.text(chain, "Dbtr/Pty/Nm")
            creditor.name = r.text(chain, "Cdtr/Pty/Nm")
            debtor.agent_bic, creditor.agent_bic = r.bic(chain, "DbtrAgt"), r.bic(chain, "CdtrAgt")
        ret.items.append(ReturnTx(
            return_id=r.text(t, "RtrId"), original_message_id=r.text(t, "OrgnlGrpInf/OrgnlMsgId"),
            original_message_type=r.text(t, "OrgnlGrpInf/OrgnlMsgNmId"),
            original_instruction_id=r.text(t, "OrgnlInstrId"), original_end_to_end_id=r.text(t, "OrgnlEndToEndId"),
            original_uetr=r.text(t, "OrgnlUETR").lower(), original_amount=original, returned_amount=returned,
            currency=ccy, settlement_date=settlement, charge_bearer=r.text(t, "ChrgBr"),
            instructing_agent_bic=r.bic(t, "InstgAgt"), instructed_agent_bic=r.bic(t, "InstdAgt"),
            original_debtor=debtor, original_creditor=creditor,
            reason_code=r.text(t, "RtrRsnInf/Rsn/Cd") or r.text(t, "RtrRsnInf/Rsn/Prtry"),
            reason_text=" ".join((a.text or "").strip() for a in r.findall(t, "RtrRsnInf/AddtlInf"))))
    if not ret.items:
        raise IsoError("The return holds no transaction (TxInf).")
    return ret


def translate(ret: PaymentReturn) -> list[dict]:
    sections = [{"title": "Message", "rows": [
        ("Type", "pacs.004", "Payment return: money sent back to the bank that paid it"),
        ("Message ID (MsgId)", ret.message_id, ""),
        ("Created", when(ret.created_at), ""),
        *header_rows(ret.header),
    ]}]
    for i, it in enumerate(ret.items, start=1):
        sections.append({"title": f"Return {i}" if len(ret.items) > 1 else "Return", "rows": [
            ("Amount returned", money(it.returned_amount, it.currency), "May be less than the original after charges"),
            ("Original amount", money(it.original_amount, it.currency), ""),
            ("Reason", it.reason_code or "—", REASONS.get(it.reason_code, "")),
            ("Details", it.reason_text or "—", ""),
            ("Value date", it.settlement_date.isoformat() if it.settlement_date else "—", ""),
            ("Original UETR", it.original_uetr or "—", "Tracking reference of the payment being returned"),
            ("Original end-to-end ID", it.original_end_to_end_id or "—", ""),
            ("Original payer", it.original_debtor.name or "—", it.original_debtor.agent_bic),
            ("Original beneficiary", it.original_creditor.name or "—", it.original_creditor.agent_bic),
            ("Returned by bank", it.instructing_agent_bic or "—", ""),
        ]})
    return sections
