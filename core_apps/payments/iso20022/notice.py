"""camt.057 – Notice to Receive (camt.057.001.06 on output, any 001.xx on input).

A bank tells the bank that services an account that money is about to arrive on it, so the funds can be
expected (and, for a vostro holder, used) before the statement shows them.

* Out: we advise our correspondent that funds are coming to our nostro with them (e.g. a treasury deal).
* In: a bank holding a vostro with us, or paying us, advises that money is coming.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .common import XSD, IsoError, Reader, agent, amount_text, detect, document, finish, money, sub
from .pacs008 import header_rows, when

NAMESPACE = XSD + "camt.057.001.06"
MSG_DEF = "camt.057.001.06"


@dataclass
class NoticeItem:
    item_id: str = ""
    end_to_end_id: str = ""
    uetr: str = ""
    amount: Decimal = Decimal("0")
    currency: str = ""
    expected_value_date: date | None = None
    debtor_agent_bic: str = ""      # the bank the money comes from
    intermediary_bic: str = ""
    info: str = ""


@dataclass
class Notice:
    message_id: str = ""
    created_at: str = ""
    notification_id: str = ""
    account: str = ""               # the account that will be credited, as the servicer knows it
    currency: str = ""
    account_owner_bic: str = ""
    account_servicer_bic: str = ""
    items: list = field(default_factory=list)
    header: dict = field(default_factory=dict)

    @property
    def total(self) -> Decimal:
        return sum((i.amount for i in self.items), Decimal("0"))


def build_document(n: Notice):
    doc, root = document(NAMESPACE, "NtfctnToRcv")
    hdr = sub(root, "GrpHdr")
    sub(hdr, "MsgId", n.message_id[:35])
    sub(hdr, "CreDtTm", n.created_at)
    nt = sub(root, "Ntfctn")
    sub(nt, "Id", n.notification_id[:35])
    if n.account:
        acct = sub(nt, "Acct")
        sub(sub(sub(acct, "Id"), "Othr"), "Id", n.account)
        sub(acct, "Ccy", n.currency)
    if n.account_owner_bic:
        agent(sub(nt, "AcctOwnr"), "Agt", n.account_owner_bic)
    if n.account_servicer_bic:
        agent(nt, "AcctSvcr", n.account_servicer_bic)
    for it in n.items:
        i = sub(nt, "Itm")
        sub(i, "Id", it.item_id[:35])
        if it.end_to_end_id:
            sub(i, "EndToEndId", it.end_to_end_id[:35])
        if it.uetr:
            sub(i, "UETR", it.uetr)
        sub(i, "Amt", amount_text(it.amount), Ccy=it.currency or n.currency)
        if it.expected_value_date:
            sub(i, "XpctdValDt", it.expected_value_date.isoformat())
        if it.debtor_agent_bic:
            agent(i, "DbtrAgt", it.debtor_agent_bic)
        if it.intermediary_bic:
            agent(i, "IntrmyAgt", it.intermediary_bic)
        if it.info:
            sub(sub(i, "RmtInf"), "Ustrd", it.info[:140])
    return finish(doc, NAMESPACE)


def parse(data, detected=None) -> Notice:
    d = detected or detect(data)
    if d.name != "camt.057":
        raise IsoError(f"This is a {d.name} message, not a camt.057 notice to receive.")
    r, body = Reader(d.namespace), d.body
    hdr = r.find(body, "GrpHdr")
    nt = r.find(body, "Ntfctn")
    if nt is None:
        raise IsoError("The camt.057 holds no notification (Ntfctn).")
    n = Notice(message_id=r.text(hdr, "MsgId"), created_at=r.text(hdr, "CreDtTm"), header=d.header,
               notification_id=r.text(nt, "Id"),
               account=r.text(nt, "Acct/Id/Othr/Id") or r.text(nt, "Acct/Id/IBAN"),
               currency=r.text(nt, "Acct/Ccy").upper(),
               account_owner_bic=r.bic(nt, "AcctOwnr/Agt"), account_servicer_bic=r.bic(nt, "AcctSvcr"))
    if not n.message_id:
        raise IsoError("The notice has no message identification (MsgId).")
    group_date = r.text(nt, "XpctdValDt")
    for i in r.findall(nt, "Itm"):
        amount, ccy = r.amount(i, "Amt")
        if amount is None:
            raise IsoError("A notice item has no amount.")
        raw = r.text(i, "XpctdValDt") or group_date
        try:
            value_date = date.fromisoformat(raw[:10]) if raw else None
        except ValueError:
            raise IsoError("The expected value date is not a valid date.")
        n.items.append(NoticeItem(
            item_id=r.text(i, "Id"), end_to_end_id=r.text(i, "EndToEndId"), uetr=r.text(i, "UETR").lower(),
            amount=amount, currency=ccy or n.currency, expected_value_date=value_date,
            debtor_agent_bic=r.bic(i, "DbtrAgt") or r.bic(nt, "DbtrAgt") or r.bic(i, "Dbtr/Agt"),
            intermediary_bic=r.bic(i, "IntrmyAgt"),
            info=" ".join((u.text or "").strip() for u in r.findall(i, "RmtInf/Ustrd"))))
    if not n.items:
        raise IsoError("The notice announces no amount (no Itm).")
    n.currency = n.currency or n.items[0].currency
    return n


def translate(n: Notice) -> list[dict]:
    rows = [("Type", "camt.057", "Notice to receive: money is announced before it arrives"),
            ("Message ID", n.message_id, ""), ("Created", when(n.created_at), ""), *header_rows(n.header),
            ("Notice", n.notification_id or "—", ""),
            ("Account to be credited", n.account or "—", f"{n.currency} held at {n.account_servicer_bic or 'the receiver'}"),
            ("Account owner", n.account_owner_bic or "—", ""),
            ("Total announced", money(n.total, n.currency), "")]
    items = [(money(i.amount, i.currency), f"expected {i.expected_value_date or '—'} from {i.debtor_agent_bic or '?'}",
              " · ".join(x for x in [i.item_id and f"Item {i.item_id}", i.uetr and f"UETR {i.uetr}",
                                     i.end_to_end_id and f"E2E {i.end_to_end_id}", i.info] if x)) for i in n.items]
    return [{"title": "Notice to receive", "rows": rows}, {"title": f"Items ({len(n.items)})", "rows": items}]
