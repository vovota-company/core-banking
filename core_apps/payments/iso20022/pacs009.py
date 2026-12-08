"""pacs.009 – Financial Institution Credit Transfer (pacs.009.001.08 on output, any 001.xx on input).

Two uses on SWIFT CBPR+:
* "core": a bank pays another bank (treasury, funding a nostro, interbank settlement);
* "COV": the cover for a customer payment (pacs.008 sent with settlement method COVE) – it carries the
  underlying customer credit transfer (UndrlygCstmrCdtTrf) and the same UETR.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import (XSD, IsoError, Party, Reader, account, agent, amount_text, detect, document, finish, money,
                     party, sub)
from .pacs008 import header_rows, party_rows, when

NAMESPACE = XSD + "pacs.009.001.08"
MSG_DEF = "pacs.009.001.08"


@dataclass
class Underlying:
    """The customer payment a cover (COV) settles."""
    debtor: Party = field(default_factory=Party)
    creditor: Party = field(default_factory=Party)
    remittance_info: str = ""
    instructed_amount: Decimal | None = None
    currency: str = ""


@dataclass
class FITransfer:
    instruction_id: str = ""
    end_to_end_id: str = ""
    uetr: str = ""
    amount: Decimal = Decimal("0")
    currency: str = ""
    settlement_date: date | None = None
    instructing_agent_bic: str = ""
    instructed_agent_bic: str = ""
    intermediary_bics: list = field(default_factory=list)
    debtor_bic: str = ""            # the paying bank
    debtor_account: str = ""
    creditor_bic: str = ""          # the bank receiving the money
    creditor_account: str = ""
    creditor_agent_bic: str = ""    # where the creditor bank is paid, if not directly
    remittance_info: str = ""
    underlying: Underlying | None = None

    @property
    def is_cover(self) -> bool:
        return self.underlying is not None


@dataclass
class Pacs009:
    message_id: str = ""
    created_at: str = ""
    settlement_method: str = "INDA"
    transactions: list = field(default_factory=list)
    header: dict = field(default_factory=dict)


def _fi(parent, tag, bic):
    sub(sub(sub(parent, tag), "FinInstnId"), "BICFI", bic)


def _acct(parent, tag, number):
    if number:
        sub(sub(sub(sub(parent, tag), "Id"), "Othr"), "Id", number[:34])


def build_document(msg: Pacs009):
    doc, root = document(NAMESPACE, "FICdtTrf")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", msg.message_id)
    sub(hdr, "CreDtTm", msg.created_at)
    sub(hdr, "NbOfTxs", len(msg.transactions))
    sub(sub(hdr, "SttlmInf"), "SttlmMtd", msg.settlement_method)
    for tx in msg.transactions:
        t = sub(root, "CdtTrfTxInf")
        pid = sub(t, "PmtId")
        sub(pid, "InstrId", tx.instruction_id)
        sub(pid, "EndToEndId", tx.end_to_end_id or "NOTPROVIDED")
        sub(pid, "UETR", tx.uetr)
        sub(t, "IntrBkSttlmAmt", amount_text(tx.amount), Ccy=tx.currency)
        sub(t, "IntrBkSttlmDt", tx.settlement_date.isoformat())
        agent(t, "InstgAgt", tx.instructing_agent_bic)
        agent(t, "InstdAgt", tx.instructed_agent_bic)
        for i, bic in enumerate(tx.intermediary_bics[:3], start=1):
            agent(t, f"IntrmyAgt{i}", bic)
        _fi(t, "Dbtr", tx.debtor_bic)
        _acct(t, "DbtrAcct", tx.debtor_account)
        if tx.creditor_agent_bic:
            agent(t, "CdtrAgt", tx.creditor_agent_bic)
        _fi(t, "Cdtr", tx.creditor_bic)
        _acct(t, "CdtrAcct", tx.creditor_account)
        if tx.remittance_info and not tx.underlying:
            sub(sub(t, "RmtInf"), "Ustrd", tx.remittance_info[:140])
        if tx.underlying:
            u = sub(t, "UndrlygCstmrCdtTrf")
            party(u, "Dbtr", tx.underlying.debtor)
            account(u, "DbtrAcct", tx.underlying.debtor)
            agent(u, "DbtrAgt", tx.underlying.debtor.agent_bic)
            agent(u, "CdtrAgt", tx.underlying.creditor.agent_bic)
            party(u, "Cdtr", tx.underlying.creditor)
            account(u, "CdtrAcct", tx.underlying.creditor)
            if tx.underlying.remittance_info:
                sub(sub(u, "RmtInf"), "Ustrd", tx.underlying.remittance_info[:140])
            if tx.underlying.instructed_amount is not None:
                sub(u, "InstdAmt", amount_text(tx.underlying.instructed_amount),
                    Ccy=tx.underlying.currency or tx.currency)
    return finish(doc, NAMESPACE)


def parse(data, detected=None) -> Pacs009:
    d = detected or detect(data)
    if d.name != "pacs.009":
        raise IsoError(f"This is a {d.name} message, not a pacs.009 financial institution credit transfer.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    msg = Pacs009(message_id=r.text(hdr, "MsgId"), created_at=r.text(hdr, "CreDtTm"),
                  settlement_method=r.text(hdr, "SttlmInf/SttlmMtd"), header=d.header)
    if not msg.message_id:
        raise IsoError("The group header has no message identification (MsgId).")
    for t in r.findall(body, "CdtTrfTxInf"):
        amount, ccy = r.amount(t, "IntrBkSttlmAmt")
        if amount is None or len(ccy) != 3:
            raise IsoError("A transfer has no interbank settlement amount with a currency.")
        sd = r.text(t, "IntrBkSttlmDt")
        try:
            settlement = date.fromisoformat(sd) if sd else None
        except ValueError:
            raise IsoError(f"Settlement date '{sd}' is not a valid date.")
        tx = FITransfer(
            instruction_id=r.text(t, "PmtId/InstrId"), end_to_end_id=r.text(t, "PmtId/EndToEndId"),
            uetr=r.text(t, "PmtId/UETR").lower(), amount=amount, currency=ccy, settlement_date=settlement,
            instructing_agent_bic=r.bic(t, "InstgAgt"), instructed_agent_bic=r.bic(t, "InstdAgt"),
            intermediary_bics=[b for b in (r.bic(t, f"IntrmyAgt{i}") for i in (1, 2, 3)) if b],
            debtor_bic=r.bic(t, "Dbtr"), debtor_account=r.text(t, "DbtrAcct/Id/Othr/Id") or r.text(t, "DbtrAcct/Id/IBAN"),
            creditor_bic=r.bic(t, "Cdtr"),
            creditor_account=r.text(t, "CdtrAcct/Id/Othr/Id") or r.text(t, "CdtrAcct/Id/IBAN"),
            creditor_agent_bic=r.bic(t, "CdtrAgt"),
            remittance_info=" ".join((u.text or "").strip() for u in r.findall(t, "RmtInf/Ustrd")))
        u = r.find(t, "UndrlygCstmrCdtTrf")
        if u is not None:
            inst, inst_ccy = r.amount(u, "InstdAmt")
            tx.underlying = Underlying(
                debtor=r.party(u, "Dbtr", "DbtrAcct", "DbtrAgt"), creditor=r.party(u, "Cdtr", "CdtrAcct", "CdtrAgt"),
                remittance_info=" ".join((x.text or "").strip() for x in r.findall(u, "RmtInf/Ustrd")),
                instructed_amount=inst, currency=inst_ccy)
        msg.transactions.append(tx)
    if not msg.transactions:
        raise IsoError("The message holds no transfer (CdtTrfTxInf).")
    return msg


def translate(msg: Pacs009) -> list[dict]:
    sections = [{"title": "Message", "rows": [
        ("Type", "pacs.009", "Bank-to-bank payment (financial institution credit transfer)"),
        ("Message ID (MsgId)", msg.message_id, ""),
        ("Created", when(msg.created_at), ""),
        ("Settlement method", msg.settlement_method or "—", ""),
        *header_rows(msg.header),
    ]}]
    for i, tx in enumerate(msg.transactions, start=1):
        title = f"Transfer {i}" if len(msg.transactions) > 1 else "Transfer"
        kind = "Cover (COV) for a customer payment" if tx.is_cover else "Bank-to-bank transfer (core)"
        sections.append({"title": f"{title}: {kind}", "rows": [
            ("Amount", money(tx.amount, tx.currency), "Interbank settlement amount"),
            ("Value date", tx.settlement_date.isoformat() if tx.settlement_date else "—", ""),
            ("UETR", tx.uetr or "—", "Same UETR as the customer payment, for a cover"),
            ("Paying bank (Dbtr)", tx.debtor_bic or "—", tx.debtor_account),
            ("Receiving bank (Cdtr)", tx.creditor_bic or "—", tx.creditor_account),
            ("Receiving bank's correspondent (CdtrAgt)", tx.creditor_agent_bic or "—", ""),
            ("Sent by bank (InstgAgt)", tx.instructing_agent_bic or "—", ""),
            ("Sent to bank (InstdAgt)", tx.instructed_agent_bic or "—", ""),
            ("Details", tx.remittance_info or "—", ""),
        ]})
        if tx.underlying:
            sections.append({"title": f"{title}: the customer payment it covers", "rows": [
                *party_rows("Payer", tx.underlying.debtor), *party_rows("Beneficiary", tx.underlying.creditor),
                ("Message to beneficiary", tx.underlying.remittance_info or "—", "")]})
    return sections
