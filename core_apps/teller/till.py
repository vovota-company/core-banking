from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from core_apps.transactions.models import Transaction

from .models import TillSession

ZERO = Decimal("0.00")


def get_open_session(user):
    return TillSession.objects.filter(teller=user, status=TillSession.Status.OPEN).first()


def cash_position(session: TillSession) -> dict:
    """{currency: {opening, deposits, withdrawals, expected}} computed from the teller's posted cash."""
    qs = Transaction.objects.filter(
        created_by=session.teller, channel=Transaction.Channel.TELLER, status=Transaction.Status.COMPLETED,
        transaction_type__in=[Transaction.Type.DEPOSIT, Transaction.Type.WITHDRAWAL],
        created_at__gte=session.opened_at, created_at__lte=session.closed_at or timezone.now())
    out = {cur: {"opening": Decimal(amt), "deposits": ZERO, "withdrawals": ZERO}
           for cur, amt in session.opening_float.items()}
    for row in qs.values("currency", "transaction_type").annotate(total=Sum("amount")):
        slot = out.setdefault(row["currency"], {"opening": ZERO, "deposits": ZERO, "withdrawals": ZERO})
        key = "deposits" if row["transaction_type"] == Transaction.Type.DEPOSIT else "withdrawals"
        slot[key] += row["total"]
    for slot in out.values():
        slot["from_vault"] = slot["to_vault"] = ZERO
    for m in session.vault_movements.filter(status="completed"):
        slot = out.setdefault(m.currency, {"opening": ZERO, "deposits": ZERO, "withdrawals": ZERO,
                                           "from_vault": ZERO, "to_vault": ZERO})
        slot["from_vault" if m.kind == "issue" else "to_vault"] += m.amount
    for slot in out.values():
        slot["expected"] = (slot["opening"] + slot["from_vault"] + slot["deposits"] - slot["withdrawals"]
                            - slot["to_vault"])
    return out
