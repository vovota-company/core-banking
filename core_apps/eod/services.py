"""End-of-day batch.

Checks (the day is not closed if one fails): every till of the day closed, no cash waiting between vault and
tills, ledger balanced in every currency, customer sub-ledger equal to GL 2010.
Steps, in order: loans (interest due, automatic collection, penalty, arrears and classification), deposit interest
accrual (and payment to customers on the last day of the month), FX revaluation, trial balance snapshot.

Everything runs in one database transaction: if any step fails, nothing of that day is kept.
"""

import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.common.exceptions import BankingError
from core_apps.ledger import services as ledger
from core_apps.ledger.models import Journal
from core_apps.portal.audit import audit
from core_apps.transactions import services as txn_services
from core_apps.transactions.models import Transaction

from .models import AccrualBooking, BusinessDay, InterestAccrual

INTEREST_EXPENSE, INTEREST_PAYABLE, TAX_PAYABLE = "5010", "2020", "2030"
CENT = Decimal("0.01")


class EodError(BankingError):
    default_detail = "The end-of-day batch could not run."
    default_code = "eod_error"


def q(v) -> Decimal:
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


def deposit_rates() -> dict:
    """{(account_type, currency): yearly %} from DEPOSIT_INTEREST_RATES, e.g. 'savings:USD:2,savings:BIF:5'."""
    out = {}
    for part in settings.DEPOSIT_INTEREST_RATES.split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) == 3 and bits[2]:
            out[(bits[0].lower(), bits[1].upper())] = Decimal(bits[2])
    return out


def next_day_to_close(first: date | None = None) -> date:
    """The day after the last closed one; before any close, `first` (default today)."""
    last = BusinessDay.objects.filter(status=BusinessDay.Status.CLOSED).order_by("-date").first()
    return last.date + timedelta(days=1) if last else (first or timezone.localdate())


# ------------------------------------------------------------------ checks
def checks(day: date) -> tuple[list[str], list[str]]:
    """(blocking problems, warnings)."""
    from core_apps.approvals.models import ApprovalRequest
    from core_apps.teller.models import TillSession

    problems, warnings = [], []
    end = timezone.make_aware(timezone.datetime.combine(day + timedelta(days=1), timezone.datetime.min.time()))
    open_tills = TillSession.objects.filter(status=TillSession.Status.OPEN, opened_at__lt=end).select_related("teller")
    if open_tills.exists():
        problems.append("Tills still open: " + ", ".join(f"{t.teller.email} ({t.reference})" for t in open_tills[:10]))
    try:
        from core_apps.vault.models import VaultMovement

        waiting = VaultMovement.objects.filter(status=VaultMovement.Status.PENDING).count()
        if waiting:
            problems.append(f"{waiting} cash movement(s) between the vault and tills are not confirmed.")
    except ImportError:
        pass
    _, totals = ledger.trial_balance()
    unbalanced = [c for c, t in totals.items() if not t["balanced"]]
    if unbalanced:
        problems.append("The ledger does not balance in " + ", ".join(unbalanced) + ".")
    bad = [r for r in ledger.subledger_reconciliation() if not r["ok"]]
    if bad:
        problems.append("Customer balances differ from GL 2010: " + ", ".join(
            f"{r['currency']} difference {r['difference']}" for r in bad))
    pending = ApprovalRequest.objects.filter(status=ApprovalRequest.Status.PENDING).count()
    if pending:
        warnings.append(f"{pending} approval request(s) are still pending.")
    try:
        from core_apps.payments.models import SwiftMessage

        queued = SwiftMessage.objects.filter(direction="out", status="queued").count()
        if queued:
            warnings.append(f"{queued} SWIFT file(s) are waiting in the outbox.")
    except ImportError:
        pass
    return problems, warnings


# ------------------------------------------------------------------ steps
def step_loans(day: date, actor) -> dict:
    from core_apps.lending import services as lending
    from core_apps.lending.models import Loan

    collected, penalties, loans = Decimal(0), Decimal(0), 0
    for loan in Loan.objects.filter(status=Loan.Status.ACTIVE).select_related("product"):
        loans += 1
        rep = lending.collect(loan, actor=actor, today=day)
        if rep:
            collected += rep.amount
        loan.refresh_from_db()
        if loan.status == Loan.Status.ACTIVE:
            penalties += lending.accrue_penalty(loan, day)
            lending.refresh_arrears(loan, day)
    return {"loans": loans, "collected": str(collected), "penalty_accrued": str(penalties)}


def balance_at_end_of(account: BankAccount, day: date) -> Decimal:
    """The account balance at the end of `day`, from today's balance and the transactions since."""
    after = timezone.make_aware(timezone.datetime.combine(day + timedelta(days=1), timezone.datetime.min.time()))
    balance = account.balance
    for t in Transaction.objects.filter(Q(account=account) | Q(counterparty_account=account), created_at__gte=after,
                                        status=Transaction.Status.COMPLETED):
        if t.transaction_type == Transaction.Type.TRANSFER:
            balance += t.amount if t.account_id == account.pk else -t.amount
        elif t.transaction_type in Transaction.CREDIT_TYPES:
            balance -= t.amount
        else:
            balance += t.amount
    return balance


def step_deposit_interest(day: date, actor) -> dict:
    rates = deposit_rates()
    if not rates:
        return {"accounts": 0, "note": "no deposit rates configured"}
    year_days = Decimal(366 if calendar.isleap(day.year) else 365)
    per_currency, count = {}, 0
    for acct in BankAccount.objects.filter(status=BankAccount.Status.ACTIVE).select_related("customer"):
        rate = rates.get((acct.account_type, acct.currency))
        if not rate:
            continue
        bal = balance_at_end_of(acct, day)
        if bal <= 0:
            continue
        acc, _ = InterestAccrual.objects.get_or_create(account=acct)
        if acc.last_date and acc.last_date >= day:
            continue
        acc.accrued += (bal * rate / 100 / year_days).quantize(Decimal("0.000001"))
        acc.last_date = day
        acc.save()
        count += 1
    # book the change of the rounded total per currency: Dr 5010 / Cr 2020
    for cur in {a.account.currency for a in InterestAccrual.objects.select_related("account")}:
        total = q(sum((a.accrued for a in InterestAccrual.objects.filter(account__currency=cur)), Decimal(0)))
        book, _ = AccrualBooking.objects.get_or_create(currency=cur)
        delta = total - book.booked
        if delta > 0:
            ledger.post_journal(source=Journal.Source.INTEREST, source_ref=f"ACCR-{day}", currency=cur,
                                description=f"Deposit interest accrued {day}", created_by=actor,
                                lines=[(INTEREST_EXPENSE, delta, 0, f"Accrual {day}"),
                                       (INTEREST_PAYABLE, 0, delta, f"Accrual {day}")])
            book.booked = total
            book.save()
            per_currency[cur] = str(delta)
    paid = {}
    if day.day == calendar.monthrange(day.year, day.month)[1]:
        paid = _pay_interest(day, actor)
    return {"accounts": count, "accrued": per_currency, "paid": paid}


def _pay_interest(day: date, actor) -> dict:
    """Month end: credit each account with its accrued interest, less withholding tax."""
    wht = Decimal(settings.DEPOSIT_INTEREST_WHT_PERCENT) / 100
    paid = {}
    for acc in InterestAccrual.objects.select_related("account").filter(accrued__gte=CENT):
        acct = acc.account
        gross = acc.accrued.quantize(CENT, rounding="ROUND_DOWN")
        tax = q(gross * wht)
        net = gross - tax
        if not acct.is_active or net <= 0:
            continue
        txn_services.bank_posting(account_id=acct.pk, amount=net, txn_type=Transaction.Type.INTEREST, actor=actor,
                                  description=f"Interest {day:%B %Y}" + (f" (gross {gross}, tax {tax})" if tax else ""),
                                  counter_lines=[(INTEREST_PAYABLE, net, f"Interest {acct.account_number}")])
        if tax > 0:
            ledger.post_journal(source=Journal.Source.INTEREST, source_ref=f"WHT-{day}", currency=acct.currency,
                                description=f"Withholding tax on interest {acct.account_number} {day:%Y-%m}",
                                created_by=actor, lines=[(INTEREST_PAYABLE, tax, 0, acct.account_number),
                                                         (TAX_PAYABLE, 0, tax, acct.account_number)])
        acc.accrued -= gross
        acc.save()
        book = AccrualBooking.objects.get(currency=acct.currency)
        book.booked -= gross
        book.save()
        paid[acct.currency] = str(Decimal(paid.get(acct.currency, "0")) + gross)
    return paid


def step_fx(day: date, actor) -> dict:
    from core_apps.treasury import services as fx

    return {"revalued": [(c, str(d)) for c, d in fx.revalue(actor=actor)]}


# ------------------------------------------------------------------ run
def run(*, day: date, actor, request=None, force_warnings=True) -> BusinessDay:
    if day > timezone.localdate():
        raise EodError("A day can only be closed once it has started.")
    if BusinessDay.objects.filter(date=day, status=BusinessDay.Status.CLOSED).exists():
        raise EodError(f"{day} is already closed.")
    last = BusinessDay.objects.filter(status=BusinessDay.Status.CLOSED).order_by("-date").first()
    if last and day != last.date + timedelta(days=1):
        raise EodError(f"Close {last.date + timedelta(days=1)} first: days are closed in order.")
    problems, warnings = checks(day)
    if problems:
        BusinessDay.objects.update_or_create(date=day, defaults={
            "status": BusinessDay.Status.FAILED, "run_by": actor, "warnings": warnings, "steps": [],
            "error": "Not closed: " + " | ".join(problems), "finished_at": timezone.now()})
        audit(request, "eod_blocked", actor=actor, success=False, object_type="business_day", reference=str(day),
              failure_reason=" | ".join(problems)[:255])
        raise EodError("The day cannot be closed yet: " + " ".join(problems))
    steps = []
    try:
        with transaction.atomic():
            for name, fn in (("Loans", step_loans), ("Deposit interest", step_deposit_interest), ("FX revaluation", step_fx)):
                steps.append({"step": name, "result": fn(day, actor)})
            _, totals = ledger.trial_balance()
            if not all(t["balanced"] for t in totals.values()):
                raise EodError("The ledger does not balance after the batch.")
            bd, _ = BusinessDay.objects.update_or_create(date=day, defaults={
                "status": BusinessDay.Status.CLOSED, "run_by": actor, "steps": steps, "warnings": warnings,
                "error": "", "finished_at": timezone.now(),
                "trial_balance": {c: {k: str(v) for k, v in t.items() if k != "balanced"} for c, t in totals.items()}})
    except Exception as exc:
        BusinessDay.objects.update_or_create(date=day, defaults={
            "status": BusinessDay.Status.FAILED, "run_by": actor, "steps": steps, "warnings": warnings,
            "error": f"{type(exc).__name__}: {getattr(exc, 'detail', exc)}"[:2000], "finished_at": timezone.now()})
        audit(request, "eod_failed", actor=actor, success=False, object_type="business_day", reference=str(day),
              failure_reason=str(getattr(exc, "detail", exc))[:255])
        raise
    audit(request, "eod_closed", actor=actor, object_type="business_day", object_id=str(bd.pk), reference=str(day),
          detail=str(steps)[:255])
    return bd
