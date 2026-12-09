"""camt.053 (bank to customer statement) and camt.054 (debit/credit notification), read on input.

Our correspondents send these for our nostro accounts: they are what reconciliation compares with our books.
Both versions 001.xx are read; entries carry the references (UETR, end-to-end ID, instruction ID) used to
match them with our payments.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import IsoError, Reader, detect, money
from .pacs008 import header_rows, when

BALANCE_TYPES = {"OPBD": "Opening booked", "CLBD": "Closing booked", "CLAV": "Closing available",
                 "PRCD": "Previous closing booked", "ITBD": "Interim booked"}


@dataclass
class Entry:
    amount: Decimal = Decimal("0")
    currency: str = ""
    credit: bool = True            # CRDT: money came in to the account
    status: str = "BOOK"
    booking_date: date | None = None
    value_date: date | None = None
    servicer_ref: str = ""         # AcctSvcrRef
    entry_ref: str = ""
    uetr: str = ""
    end_to_end_id: str = ""
    instruction_id: str = ""
    message_id: str = ""
    transaction_id: str = ""
    bank_code: str = ""            # BkTxCd domain/family/sub-family or proprietary
    info: str = ""                 # remittance / additional entry information
    reversal: bool = False


@dataclass
class Statement:
    kind: str = "camt.053"         # camt.053 or camt.054
    message_id: str = ""
    created_at: str = ""
    statement_id: str = ""
    sequence: str = ""
    account: str = ""
    currency: str = ""
    servicer_bic: str = ""
    from_date: date | None = None
    to_date: date | None = None
    balances: list = field(default_factory=list)   # (type, amount signed, date)
    entries: list = field(default_factory=list)
    header: dict = field(default_factory=dict)

    def balance(self, code):
        return next((amt for tp, amt, _ in self.balances if tp == code), None)


def _date(r, el, path):
    value = r.text(el, path + "/Dt") or r.text(el, path + "/DtTm")[:10]
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def parse(data, detected=None) -> Statement:
    d = detected or detect(data)
    if d.name not in ("camt.053", "camt.054"):
        raise IsoError(f"This is a {d.name} message, not a camt.053 statement or camt.054 notification.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    block = "Stmt" if d.name == "camt.053" else "Ntfctn"
    nodes = r.findall(body, block)
    if not nodes:
        raise IsoError(f"The {d.name} holds no {block}.")
    if len(nodes) > 1:
        raise IsoError(f"The file holds {len(nodes)} accounts; import one account per file.")
    s = nodes[0]
    st = Statement(kind=d.name, message_id=r.text(hdr, "MsgId"), created_at=r.text(hdr, "CreDtTm"),
                   statement_id=r.text(s, "Id"), sequence=r.text(s, "ElctrncSeqNb"), header=d.header,
                   account=r.text(s, "Acct/Id/Othr/Id") or r.text(s, "Acct/Id/IBAN"),
                   currency=r.text(s, "Acct/Ccy").upper(), servicer_bic=r.bic(s, "Acct/Svcr"))
    if not st.message_id:
        raise IsoError("The statement has no message identification (MsgId).")
    fr, to = r.text(s, "FrToDt/FrDtTm"), r.text(s, "FrToDt/ToDtTm")
    try:
        st.from_date = date.fromisoformat(fr[:10]) if fr else None
        st.to_date = date.fromisoformat(to[:10]) if to else None
    except ValueError:
        raise IsoError("The statement period is not a valid date.")
    for b in r.findall(s, "Bal"):
        amount, ccy = r.amount(b, "Amt", allow_zero=True)
        sign = -1 if r.text(b, "CdtDbtInd") == "DBIT" else 1
        st.balances.append((r.text(b, "Tp/CdOrPrtry/Cd") or r.text(b, "Tp/CdOrPrtry/Prtry"), sign * (amount or 0),
                            _date(r, b, "Dt")))
        st.currency = st.currency or ccy
    for n in r.findall(s, "Ntry"):
        amount, ccy = r.amount(n, "Amt")
        if amount is None:
            raise IsoError("An entry has no amount.")
        tx = r.find(n, "NtryDtls/TxDtls")
        e = Entry(amount=amount, currency=ccy or st.currency, credit=r.text(n, "CdtDbtInd") == "CRDT",
                  status=r.text(n, "Sts/Cd") or r.text(n, "Sts") or "BOOK", booking_date=_date(r, n, "BookgDt"),
                  value_date=_date(r, n, "ValDt"), servicer_ref=r.text(n, "AcctSvcrRef"), entry_ref=r.text(n, "NtryRef"),
                  reversal=r.text(n, "RvslInd").lower() == "true",
                  bank_code="/".join(x for x in (r.text(n, "BkTxCd/Domn/Cd"), r.text(n, "BkTxCd/Domn/Fmly/Cd"),
                                                 r.text(n, "BkTxCd/Domn/Fmly/SubFmlyCd")) if x)
                  or r.text(n, "BkTxCd/Prtry/Cd"),
                  info=" ".join(x for x in [r.text(n, "AddtlNtryInf")] if x))
        if tx is not None:
            e.uetr = r.text(tx, "Refs/UETR").lower()
            e.end_to_end_id = r.text(tx, "Refs/EndToEndId")
            e.instruction_id = r.text(tx, "Refs/InstrId")
            e.message_id = r.text(tx, "Refs/MsgId")
            e.transaction_id = r.text(tx, "Refs/TxId")
            remit = " ".join((u.text or "").strip() for u in r.findall(tx, "RmtInf/Ustrd"))
            e.info = " ".join(x for x in [e.info, remit, r.text(tx, "AddtlTxInf")] if x)
        st.entries.append(e)
    return st


def translate(st: Statement) -> list[dict]:
    rows = [
        ("Type", st.kind, "Account statement" if st.kind == "camt.053" else "Debit/credit notification"),
        ("Message ID", st.message_id, ""), ("Created", when(st.created_at), ""),
        ("Account", st.account or "—", f"{st.currency} at {st.servicer_bic or 'unknown bank'}"),
        ("Statement", f"{st.statement_id} {('#' + st.sequence) if st.sequence else ''}".strip(), ""),
        ("Period", f"{st.from_date or '—'} to {st.to_date or '—'}", ""), *header_rows(st.header)]
    rows += [(BALANCE_TYPES.get(tp, tp) + " balance", money(amt, st.currency), str(dt or "")) for tp, amt, dt in st.balances]
    sections = [{"title": "Statement", "rows": rows}]
    entries = [(f"{'+' if e.credit else '−'} {money(e.amount, e.currency)}",
                f"{e.booking_date or ''} · {e.status}{' · REVERSAL' if e.reversal else ''}",
                " · ".join(x for x in [e.uetr and f"UETR {e.uetr}", e.end_to_end_id and f"E2E {e.end_to_end_id}",
                                       e.servicer_ref and f"Ref {e.servicer_ref}", e.info] if x)) for e in st.entries]
    sections.append({"title": f"Entries ({len(st.entries)})", "rows": entries or [("—", "No entries", "")]})
    return sections
