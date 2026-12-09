"""camt.052 (intraday account report), camt.053 (statement) and camt.054 (debit/credit notification).

In: our correspondents send these for our nostro accounts; camt.053/054 are what reconciliation compares with
our books, camt.052 is for information during the day. Any version 001.xx is read; entries carry the references
(UETR, end-to-end ID, instruction ID) used to match them with our payments.

Out: we send camt.053.001.08 statements of the vostro accounts other banks hold with us (`build_053`).
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import XSD, IsoError, Reader, agent, amount_text, detect, document, finish, money, sub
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


NAMESPACE_053 = XSD + "camt.053.001.08"
MSG_DEF_053 = "camt.053.001.08"
KINDS = {"camt.052": ("Rpt", "Intraday account report"), "camt.053": ("Stmt", "Account statement"),
         "camt.054": ("Ntfctn", "Debit/credit notification")}


@dataclass
class Statement:
    kind: str = "camt.053"         # camt.052, camt.053 or camt.054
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
    if d.name not in KINDS:
        raise IsoError(f"This is a {d.name} message, not a camt.052 report, camt.053 statement or camt.054 "
                       "notification.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    block = KINDS[d.name][0]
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
        ("Type", st.kind, KINDS.get(st.kind, ("", st.kind))[1]),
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


# ------------------------------------------------------------------ output: vostro statements
# Bank transaction codes (ISO external code set) for the entries we write.
BTC_RECEIVED_XB = ("PMNT", "RCDT", "XBCT")     # received cross-border credit transfer
BTC_ISSUED_XB = ("PMNT", "ICDT", "XBCT")       # issued cross-border credit transfer
BTC_FI_RECEIVED = ("PMNT", "RCDT", "FICT")     # received financial institution credit transfer
BTC_FI_ISSUED = ("PMNT", "ICDT", "FICT")
BTC_OTHER = ("PMNT", "MCOP", "OTHR")           # miscellaneous


def _bal(stmt, code, amount: Decimal, ccy, on: date):
    b = sub(stmt, "Bal")
    sub(sub(sub(b, "Tp"), "CdOrPrtry"), "Cd", code)
    sub(b, "Amt", amount_text(abs(amount)), Ccy=ccy)
    sub(b, "CdtDbtInd", "DBIT" if amount < 0 else "CRDT")
    sub(sub(b, "Dt"), "Dt", on.isoformat())


def build_053(st: Statement):
    """camt.053.001.08 for one account. Balances are from the account holder's point of view: a positive
    amount is money we owe them (CRDT). `st.balances` holds ("OPBD"/"CLBD", signed amount, date)."""
    doc, root = document(NAMESPACE_053, "BkToCstmrStmt")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", st.message_id[:35])
    sub(hdr, "CreDtTm", st.created_at)
    s = sub(root, "Stmt")
    sub(s, "Id", st.statement_id[:35])
    if st.sequence:
        sub(s, "ElctrncSeqNb", st.sequence)
    sub(s, "CreDtTm", st.created_at)
    if st.from_date and st.to_date:
        ft = sub(s, "FrToDt")
        sub(ft, "FrDtTm", f"{st.from_date.isoformat()}T00:00:00")
        sub(ft, "ToDtTm", f"{st.to_date.isoformat()}T23:59:59")
    acct = sub(s, "Acct")
    sub(sub(sub(acct, "Id"), "Othr"), "Id", st.account)
    sub(acct, "Ccy", st.currency)
    agent(acct, "Svcr", st.servicer_bic)
    for code, amount, on in st.balances:
        _bal(s, code, amount, st.currency, on)
    for e in st.entries:
        n = sub(s, "Ntry")
        if e.entry_ref:
            sub(n, "NtryRef", e.entry_ref[:35])
        sub(n, "Amt", amount_text(e.amount), Ccy=e.currency or st.currency)
        sub(n, "CdtDbtInd", "CRDT" if e.credit else "DBIT")
        if e.reversal:
            sub(n, "RvslInd", "true")
        sub(sub(n, "Sts"), "Cd", e.status or "BOOK")
        if e.booking_date:
            sub(sub(n, "BookgDt"), "Dt", e.booking_date.isoformat())
        if e.value_date:
            sub(sub(n, "ValDt"), "Dt", e.value_date.isoformat())
        sub(n, "AcctSvcrRef", e.servicer_ref[:35])
        domain, family, sub_family = (e.bank_code.split("/") + ["", "", ""])[:3] if e.bank_code else BTC_OTHER
        btc = sub(sub(n, "BkTxCd"), "Domn")
        sub(btc, "Cd", domain)
        fam = sub(btc, "Fmly")
        sub(fam, "Cd", family)
        sub(fam, "SubFmlyCd", sub_family)
        if e.uetr or e.end_to_end_id or e.instruction_id or e.message_id:
            tx = sub(sub(n, "NtryDtls"), "TxDtls")
            refs = sub(tx, "Refs")
            if e.message_id:
                sub(refs, "MsgId", e.message_id[:35])
            sub(refs, "AcctSvcrRef", e.servicer_ref[:35])
            if e.instruction_id:
                sub(refs, "InstrId", e.instruction_id[:35])
            sub(refs, "EndToEndId", (e.end_to_end_id or "NOTPROVIDED")[:35])
            if e.uetr:
                sub(refs, "UETR", e.uetr)
            sub(tx, "Amt", amount_text(e.amount), Ccy=e.currency or st.currency)
            sub(tx, "CdtDbtInd", "CRDT" if e.credit else "DBIT")
            if e.info:
                sub(sub(tx, "RmtInf"), "Ustrd", e.info[:140])
        elif e.info:
            sub(n, "AddtlNtryInf", e.info[:500])
    return finish(doc, NAMESPACE_053)
