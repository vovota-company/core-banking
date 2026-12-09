"""Double-entry posting. Every financial event produces a balanced journal (FRS 12, Appendix A)."""

from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core_apps.common.exceptions import BankingError

from .models import ChartAccount, Journal, JournalLine

CASH = "1010"
DEPOSITS = "2010"
NOSTRO = "1030"

DEFAULT_CHART = [
    ("1010", "Cash in tills and vaults", "asset", True),
    ("1011", "Cash in vaults", "asset", True),
    ("1020", "Settlement and clearing accounts", "asset", False),
    ("1030", "Nostro accounts", "asset", False),
    ("1500", "Loans and advances", "asset", False),
    ("1510", "Interest receivable on loans", "asset", False),
    ("1600", "Foreign currency position", "asset", True),
    ("1601", "Foreign currency position - base currency equivalent", "asset", True),
    ("1990", "Suspense (assets)", "asset", False),
    ("2010", "Customer deposits", "liability", True),
    ("2020", "Interest payable", "liability", False),
    ("2030", "Taxes payable", "liability", False),
    ("2040", "Due to banks (vostro accounts)", "liability", False),
    ("3010", "Share capital", "equity", False),
    ("3020", "Retained earnings", "equity", False),
    ("4010", "Fee and commission income", "income", False),
    ("4020", "Interest income", "income", False),
    ("4030", "FX trading income (spread)", "income", False),
    ("4031", "FX revaluation result", "income", False),
    ("5010", "Interest expense on deposits", "expense", False),
    ("5020", "Operating expenses", "expense", False),
    ("5030", "Loan losses (write-offs and provisions)", "expense", False),
]


class JournalError(BankingError):
    default_detail = "Journal could not be posted."
    default_code = "journal_error"


def ensure_default_chart():
    for code, name, category, system in DEFAULT_CHART:
        ChartAccount.objects.get_or_create(
            code=code, defaults={"name": name, "category": category, "is_system": system})


def _acct(code) -> ChartAccount:
    try:
        return ChartAccount.objects.get(code=code)
    except ChartAccount.DoesNotExist:
        ensure_default_chart()
        return ChartAccount.objects.get(code=code)


@transaction.atomic
def post_journal(*, source, description, currency, lines, created_by=None, approved_by=None, source_ref="",
                 value_date=None, document_ref="", reverses=None) -> Journal:
    """`lines`: iterable of (account_code, debit, credit, memo). Must balance; amounts positive."""
    lines = [(code, Decimal(d or 0), Decimal(c or 0), memo) for code, d, c, memo in lines]
    if len(lines) < 2:
        raise JournalError("A journal needs at least two lines.")
    for code, d, c, _ in lines:
        if d < 0 or c < 0 or (d > 0) == (c > 0):
            raise JournalError(f"Line for {code} must have exactly one positive side.")
    total_d, total_c = sum(l[1] for l in lines), sum(l[2] for l in lines)
    if total_d != total_c:
        raise JournalError(f"Journal does not balance: debits {total_d} vs credits {total_c}.")
    today = timezone.localdate()
    journal = Journal.objects.create(
        source=source, source_ref=source_ref, description=description[:255], currency=currency,
        transaction_date=today, value_date=value_date or today, posting_date=today,
        created_by=created_by, approved_by=approved_by, document_ref=document_ref, reverses=reverses,
    )
    for code, d, c, memo in lines:
        account = _acct(code)
        if not account.is_active:
            raise JournalError(f"Account {code} is inactive.")
        JournalLine.objects.create(journal=journal, account=account, debit=d, credit=c, memo=memo[:120])
    return journal


def post_customer_transaction(txn, approved_by=None, counter_gl=None) -> Journal:
    """Automatic posting rule for a customer Transaction (called inside the same DB transaction)."""
    kind = txn.transaction_type
    if kind == "deposit":
        lines = [(CASH, txn.amount, 0, "Cash received"), (DEPOSITS, 0, txn.amount, txn.account.account_number)]
    elif kind == "withdrawal":
        lines = [(DEPOSITS, txn.amount, 0, txn.account.account_number), (CASH, 0, txn.amount, "Cash paid out")]
    elif kind == "payment_out":  # money leaves through our correspondent (nostro) account
        lines = [(DEPOSITS, txn.amount, 0, txn.account.account_number),
                 (counter_gl or NOSTRO, 0, txn.amount, "SWIFT out")]
    elif kind == "payment_in":  # our correspondent received the funds for us
        lines = [(counter_gl or NOSTRO, txn.amount, 0, "SWIFT in"), (DEPOSITS, 0, txn.amount, txn.account.account_number)]
    else:
        lines = [(DEPOSITS, txn.amount, 0, f"From {txn.account.account_number}"),
                 (DEPOSITS, 0, txn.amount, f"To {txn.counterparty_account.account_number}")]
    return post_journal(source=kind, description=f"{txn.get_transaction_type_display()} {txn.reference}",
                        currency=txn.currency, lines=lines, created_by=txn.created_by, source_ref=txn.reference,
                        approved_by=approved_by)


@transaction.atomic
def reverse_journal(original: Journal, *, created_by, approved_by, reason: str) -> Journal:
    if original.source != Journal.Source.MANUAL:
        raise JournalError("Only manual journals can be reversed here; customer transactions are reversed "
                           "through their own process so the customer sub-ledger stays in step.")
    if Journal.objects.filter(reverses=original).exists():
        raise JournalError("This journal has already been reversed.")
    lines = [(l.account.code, l.credit, l.debit, f"Reversal: {l.memo}") for l in original.lines.select_related("account")]
    return post_journal(source=Journal.Source.REVERSAL, description=f"Reversal of {original.reference}: {reason}",
                        currency=original.currency, lines=lines, created_by=created_by, approved_by=approved_by,
                        source_ref=original.reference, reverses=original)


def trial_balance(as_of=None):
    """Rows per (account, currency) plus grand totals; debits must equal credits."""
    qs = JournalLine.objects.all()
    if as_of:
        qs = qs.filter(journal__posting_date__lte=as_of)
    rows = (qs.values("account__code", "account__name", "account__category", "journal__currency")
            .annotate(debit=Sum("debit"), credit=Sum("credit"))
            .order_by("journal__currency", "account__code"))
    out, totals = [], {}
    for r in rows:
        d, c = r["debit"] or Decimal("0"), r["credit"] or Decimal("0")
        cur = r["journal__currency"]
        out.append({"code": r["account__code"], "name": r["account__name"], "category": r["account__category"],
                    "currency": cur, "debit": d, "credit": c, "net": d - c})
        t = totals.setdefault(cur, {"debit": Decimal("0"), "credit": Decimal("0")})
        t["debit"] += d
        t["credit"] += c
    for cur, t in totals.items():
        t["balanced"] = t["debit"] == t["credit"]
    return out, totals


def subledger_reconciliation():
    """UAT-015: customer account balances must equal the GL customer-deposits control account."""
    from core_apps.accounts.models import BankAccount

    subledger = {r["currency"]: r["total"] or Decimal("0")
                 for r in BankAccount.objects.values("currency").annotate(total=Sum("balance"))}
    gl = {}
    for r in (JournalLine.objects.filter(account__code=DEPOSITS)
              .values("journal__currency").annotate(d=Sum("debit"), c=Sum("credit"))):
        gl[r["journal__currency"]] = (r["c"] or Decimal("0")) - (r["d"] or Decimal("0"))
    rows = []
    for cur in sorted(set(subledger) | set(gl)):
        s, g = subledger.get(cur, Decimal("0")), gl.get(cur, Decimal("0"))
        rows.append({"currency": cur, "subledger": s, "gl": g, "difference": s - g, "ok": s == g})
    return rows
