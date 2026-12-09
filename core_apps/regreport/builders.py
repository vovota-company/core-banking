"""Build each regulatory return from the books. Amounts in foreign currency are shown in their own currency and as
base-currency equivalents at the mid rate in force when the report is generated (flagged when no rate exists).

Every builder returns plain JSON: {"summary": [[label, value]], "sections": [{"heading", "columns", "rows", "note"}],
"warnings": [...]} so a generated return can be frozen, approved and exported exactly as it was seen."""

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db.models import Q, Sum

ZERO = Decimal("0")
CENT = Decimal("0.01")
LIQUID_ASSETS = ("1010", "1011", "1020", "1030")


def money(value) -> str:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP))


def pct(num, den) -> str:
    if not den:
        return "n/a"
    return str((Decimal(num) / Decimal(den) * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


class Ctx:
    """Shared state for one build: base currency, rates, warnings."""

    def __init__(self, start: date, end: date):
        self.start, self.end = start, end
        self.base = settings.BANK_BASE_CURRENCY
        self.warnings: list[str] = []
        self._rates: dict[str, Decimal | None] = {}

    def rate(self, currency: str) -> Decimal | None:
        if currency == self.base:
            return Decimal(1)
        if currency not in self._rates:
            from core_apps.treasury.services import current_rate

            r = current_rate(currency)
            self._rates[currency] = r.mid if r else None
            if r is None:
                self.warnings.append(f"No {currency} rate is published: {currency} amounts are left out of "
                                     f"{self.base} totals.")
        return self._rates[currency]

    def to_base(self, amount, currency: str) -> Decimal:
        r = self.rate(currency)
        return ZERO if r is None else (Decimal(amount) * r).quantize(CENT, rounding=ROUND_HALF_UP)

    def rates_used(self) -> list[list[str]]:
        return [[c, str(r)] for c, r in sorted(self._rates.items()) if r is not None]


# --------------------------------------------------------------------- ledger based
def _gl_balances(as_of: date, start: date | None = None) -> dict:
    """{(code, name, category, currency): natural balance} — assets/expenses debit-positive, others credit-positive."""
    from core_apps.ledger.models import JournalLine

    qs = JournalLine.objects.filter(journal__posting_date__lte=as_of)
    if start:
        qs = qs.filter(journal__posting_date__gte=start)
    out = {}
    for r in (qs.values("account__code", "account__name", "account__category", "journal__currency")
              .annotate(d=Sum("debit"), c=Sum("credit"))):
        net = (r["d"] or ZERO) - (r["c"] or ZERO)
        if r["account__category"] not in ("asset", "expense"):
            net = -net
        out[(r["account__code"], r["account__name"], r["account__category"], r["journal__currency"])] = net
    return out


def _category_rows(ctx, balances, categories):
    rows, totals = [], defaultdict(lambda: ZERO)
    for (code, name, cat, cur), bal in sorted(balances.items()):
        if cat not in categories or bal == ZERO:
            continue
        b = ctx.to_base(bal, cur)
        totals[cat] += b
        rows.append([code, name, cur, money(bal), money(b)])
    return rows, totals


def _result(ctx, as_of, start=None) -> Decimal:
    bal = _gl_balances(as_of, start)
    income = sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[2] == "income"), ZERO)
    expense = sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[2] == "expense"), ZERO)
    return income - expense


def core_capital(ctx) -> Decimal:
    """Paid-up capital and reserves (equity accounts) plus the result to date."""
    bal = _gl_balances(ctx.end)
    equity = sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[2] == "equity"), ZERO)
    return equity + _result(ctx, ctx.end)


def balance_sheet(ctx) -> dict:
    bal = _gl_balances(ctx.end)
    cols = ["GL", "Account", "Currency", "Balance", f"{ctx.base} equivalent"]
    assets, ta = _category_rows(ctx, bal, ("asset",))
    liabilities, tl = _category_rows(ctx, bal, ("liability",))
    equity, te = _category_rows(ctx, bal, ("equity",))
    result = _result(ctx, ctx.end)
    equity.append(["", "Result to date (income less expenses, not yet closed to retained earnings)", ctx.base,
                   money(result), money(result)])
    total_le = tl["liability"] + te["equity"] + result
    diff = ta["asset"] - total_le
    if diff:
        ctx.warnings.append(f"Assets and liabilities + equity differ by {money(diff)} {ctx.base} after conversion "
                            "(exchange differences not yet revalued).")
    return {"summary": [["Total assets", money(ta["asset"])], ["Total liabilities", money(tl["liability"])],
                        ["Equity incl. result", money(te["equity"] + result)],
                        ["Liabilities + equity", money(total_le)]],
            "sections": [{"heading": "Assets", "columns": cols, "rows": assets},
                         {"heading": "Liabilities", "columns": cols, "rows": liabilities},
                         {"heading": "Equity", "columns": cols, "rows": equity}]}


def income_statement(ctx) -> dict:
    bal = _gl_balances(ctx.end, ctx.start)
    cols = ["GL", "Account", "Currency", "Amount", f"{ctx.base} equivalent"]
    income, ti = _category_rows(ctx, bal, ("income",))
    expense, tx = _category_rows(ctx, bal, ("expense",))
    return {"summary": [["Total income", money(ti["income"])], ["Total expenses", money(tx["expense"])],
                        ["Net result for the period", money(ti["income"] - tx["expense"])]],
            "sections": [{"heading": "Income", "columns": cols, "rows": income},
                         {"heading": "Expenses", "columns": cols, "rows": expense}]}


# --------------------------------------------------------------------- loans
def _active_loans():
    from core_apps.lending.models import Loan

    return Loan.objects.filter(status__in=[Loan.Status.ACTIVE, Loan.Status.WRITE_OFF_PENDING]).select_related(
        "customer")


def loan_classification(ctx) -> dict:
    from core_apps.lending.models import Loan

    rates = {k: Decimal(str(v)) for k, v in settings.REG_PROVISION_RATES.items()}
    by_class = defaultdict(lambda: {"n": 0, "out": ZERO})
    for loan in _active_loans():
        b = by_class[loan.classification]
        b["n"] += 1
        b["out"] += ctx.to_base(loan.outstanding_principal, loan.currency)
    rows, total, total_prov = [], ZERO, ZERO
    for value, label in Loan.Classification.choices:
        b = by_class.get(value, {"n": 0, "out": ZERO})
        prov = (b["out"] * rates.get(value, ZERO) / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        total += b["out"]
        total_prov += prov
        rows.append([label, str(b["n"]), money(b["out"]), str(rates.get(value, ZERO)), money(prov)])
    npl = sum((by_class[c]["out"] for c in ("substandard", "doubtful", "loss") if c in by_class), ZERO)
    booked = _booked_provisions(ctx)
    return {"summary": [["Gross loans", money(total)], ["Non-performing loans (91+ days)", money(npl)],
                        ["NPL ratio %", pct(npl, total)], ["Required provisions", money(total_prov)],
                        ["Written off in the period", money(booked)]],
            "sections": [{"heading": "Classification", "columns": ["Class", "Loans", f"Outstanding ({ctx.base})",
                                                                   "Provision rate %", "Required provision"],
                          "rows": rows,
                          "note": "Provision rates from REG_PROVISION_RATES; set them to the central bank's rates."}]}


def _booked_provisions(ctx) -> Decimal:
    bal = _gl_balances(ctx.end, ctx.start)
    return sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[0] == "5030"), ZERO)


# --------------------------------------------------------------------- prudential
def prudential(ctx) -> dict:
    capital = core_capital(ctx)
    bal = _gl_balances(ctx.end)
    weights = {k: Decimal(str(v)) for k, v in settings.REG_RISK_WEIGHTS.items()}
    rwa_rows, rwa = [], ZERO
    for (code, name, cat, cur), v in sorted(bal.items()):
        if cat != "asset" or v == ZERO:
            continue
        b = ctx.to_base(v, cur)
        w = weights.get(code, Decimal(100))
        weighted = (b * w / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        rwa += weighted
        rwa_rows.append([code, name, cur, money(b), str(w), money(weighted)])
    liquid = sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[0] in LIQUID_ASSETS), ZERO)
    deposits = sum((ctx.to_base(v, k[3]) for k, v in bal.items() if k[0] == "2010"), ZERO)

    # large exposures: all loans of one customer
    exposure = defaultdict(lambda: ZERO)
    names = {}
    for loan in _active_loans():
        exposure[loan.customer_id] += ctx.to_base(loan.outstanding_principal, loan.currency)
        names[loan.customer_id] = (loan.customer.cif_number, loan.customer.full_name)
    large_pct, limit_pct = Decimal(str(settings.REG_LARGE_EXPOSURE_PERCENT)), Decimal(str(
        settings.REG_SINGLE_BORROWER_LIMIT_PERCENT))
    large = []
    for cid, amount in sorted(exposure.items(), key=lambda x: -x[1]):
        share = (amount / capital * 100) if capital > 0 else None
        if share is None or share >= large_pct:
            large.append([names[cid][0], names[cid][1], money(amount), pct(amount, capital) if capital > 0 else "n/a",
                          "BREACH" if share is None or share > limit_pct else "within limit"])

    # open FX positions
    from core_apps.treasury.models import FxPosition

    fx_rows, fx_total = [], ZERO
    fx_limit = Decimal(str(settings.REG_FX_OPEN_POSITION_LIMIT_PERCENT))
    for p in FxPosition.objects.exclude(amount=0).order_by("currency"):
        v = ctx.to_base(p.amount, p.currency)
        fx_total += abs(v)
        fx_rows.append([p.currency, money(p.amount), money(v), pct(abs(v), capital) if capital > 0 else "n/a"])

    car = pct(capital, rwa)
    checks = [
        ["Capital adequacy (core capital / risk-weighted assets) %", car, str(settings.REG_MIN_CAR_PERCENT),
         _flag(car, settings.REG_MIN_CAR_PERCENT, minimum=True)],
        ["Liquidity (liquid assets / customer deposits) %", pct(liquid, deposits),
         str(settings.REG_MIN_LIQUIDITY_PERCENT), _flag(pct(liquid, deposits), settings.REG_MIN_LIQUIDITY_PERCENT,
                                                       minimum=True)],
        ["Total open FX position / core capital %", pct(fx_total, capital) if capital > 0 else "n/a", str(fx_limit),
         _flag(pct(fx_total, capital) if capital > 0 else "n/a", fx_limit, minimum=False)],
        ["Largest single borrower / core capital %", large[0][3] if large else "0", str(limit_pct),
         _flag(large[0][3] if large else "0", limit_pct, minimum=False)],
    ]
    if capital <= 0:
        ctx.warnings.append("Core capital is zero or negative: post the share capital (GL 3010) before relying on "
                            "these ratios.")
    return {"summary": [["Core capital", money(capital)], ["Risk-weighted assets", money(rwa)],
                        ["Liquid assets", money(liquid)], ["Customer deposits", money(deposits)]],
            "sections": [
                {"heading": "Ratios", "columns": ["Ratio", "Value", "Limit", "Status"], "rows": checks,
                 "note": "Limits and risk weights come from the REG_* settings; set them to the central bank's rules."},
                {"heading": "Risk-weighted assets", "columns": ["GL", "Account", "Currency", f"{ctx.base} amount",
                                                                 "Weight %", "Weighted"], "rows": rwa_rows},
                {"heading": f"Large exposures (≥ {large_pct}% of core capital)",
                 "columns": ["CIF", "Customer", f"Exposure ({ctx.base})", "% of capital", "Status"], "rows": large},
                {"heading": "Open foreign currency positions",
                 "columns": ["Currency", "Position", f"{ctx.base} equivalent", "% of capital"], "rows": fx_rows}]}


def _flag(value: str, limit, *, minimum: bool) -> str:
    if value == "n/a":
        return "n/a"
    v, lim = Decimal(value), Decimal(str(limit))
    ok = v >= lim if minimum else v <= lim
    return "OK" if ok else "BREACH"


# --------------------------------------------------------------------- deposits
def deposits(ctx) -> dict:
    from core_apps.accounts.models import BankAccount
    from core_apps.eod.services import balance_at_end_of

    by_type = defaultdict(lambda: {"n": 0, "bal": ZERO})
    by_kind = defaultdict(lambda: {"n": 0, "base": ZERO})
    per_customer = defaultdict(lambda: ZERO)
    names = {}
    total = ZERO
    for acct in BankAccount.objects.select_related("customer").exclude(status=BankAccount.Status.CLOSED):
        bal = balance_at_end_of(acct, ctx.end)
        if bal <= 0:
            continue
        b = ctx.to_base(bal, acct.currency)
        t = by_type[(acct.account_type, acct.currency)]
        t["n"] += 1
        t["bal"] += bal
        k = by_kind[acct.customer.kind]
        k["n"] += 1
        k["base"] += b
        per_customer[acct.customer_id] += b
        names[acct.customer_id] = (acct.customer.cif_number, acct.customer.full_name)
        total += b
    top = sorted(per_customer.items(), key=lambda x: -x[1])[:20]
    top_total = sum((v for _, v in top), ZERO)
    return {"summary": [["Total deposits", money(total)], ["Depositors", str(len(per_customer))],
                        ["Top 20 depositors share %", pct(top_total, total)]],
            "sections": [
                {"heading": "By product and currency", "columns": ["Product", "Currency", "Accounts", "Balance",
                                                                   f"{ctx.base} equivalent"],
                 "rows": [[t, c, str(v["n"]), money(v["bal"]), money(ctx.to_base(v["bal"], c))]
                          for (t, c), v in sorted(by_type.items())]},
                {"heading": "By customer type", "columns": ["Type", "Accounts", f"{ctx.base} equivalent"],
                 "rows": [[k, str(v["n"]), money(v["base"])] for k, v in sorted(by_kind.items())]},
                {"heading": "Top 20 depositors", "columns": ["CIF", "Customer", f"{ctx.base} equivalent", "% of total"],
                 "rows": [[names[c][0], names[c][1], money(v), pct(v, total)] for c, v in top]}]}


# --------------------------------------------------------------------- FIU
def cash_transactions(ctx) -> dict:
    from django.utils import timezone

    from core_apps.transactions.models import Transaction

    threshold = Decimal(str(settings.REG_CASH_REPORT_THRESHOLD))
    start = timezone.make_aware(timezone.datetime.combine(ctx.start, timezone.datetime.min.time()))
    end = timezone.make_aware(timezone.datetime.combine(ctx.end, timezone.datetime.max.time()))
    rows, n, total = [], 0, ZERO
    qs = (Transaction.objects.filter(channel=Transaction.Channel.TELLER, created_at__range=(start, end),
                                     status=Transaction.Status.COMPLETED,
                                     transaction_type__in=[Transaction.Type.DEPOSIT, Transaction.Type.WITHDRAWAL])
          .select_related("account__customer", "created_by", "branch").prefetch_related("teller_actions")
          .order_by("created_at"))
    for t in qs:
        b = ctx.to_base(t.amount, t.currency)
        if b < threshold:
            continue
        n += 1
        total += b
        actions = t.teller_actions.all()
        id_ref = next((a.customer_id_ref for a in actions if a.customer_id_ref), "")
        rows.append([timezone.localtime(t.created_at).strftime("%Y-%m-%d %H:%M"), t.reference,
                     t.get_transaction_type_display(), t.account.account_number, t.account.customer.cif_number,
                     t.account.customer.full_name, id_ref, t.currency, money(t.amount), money(b),
                     t.branch.code if t.branch else ""])
    return {"summary": [["Threshold", f"{money(threshold)} {ctx.base}"], ["Transactions", str(n)],
                        ["Total", money(total)]],
            "sections": [{"heading": "Cash transactions at or above the threshold",
                          "columns": ["Date", "Reference", "Type", "Account", "CIF", "Customer", "ID document",
                                      "Currency", "Amount", f"{ctx.base} equivalent", "Branch"], "rows": rows}]}


def suspicious(ctx) -> dict:
    from core_apps.aml.models import AMLAlert

    qs = AMLAlert.objects.filter(status=AMLAlert.Status.REPORTED, decided_at__date__gte=ctx.start,
                                 decided_at__date__lte=ctx.end).select_related("customer", "decided_by")
    rows = [[a.decided_at.date().isoformat(), a.report_reference, a.reference, a.scenario, a.summary,
             a.customer.email if a.customer else "", a.decided_by.email if a.decided_by else ""] for a in qs]
    closed = AMLAlert.objects.filter(status=AMLAlert.Status.CLOSED, decided_at__date__gte=ctx.start,
                                     decided_at__date__lte=ctx.end).count()
    return {"summary": [["Reports filed", str(len(rows))], ["Alerts closed without report", str(closed)]],
            "sections": [{"heading": "Suspicious transaction reports", "columns": [
                "Decided", "STR reference", "Alert", "Scenario", "Summary", "Customer", "Decided by"], "rows": rows}]}


BUILDERS = {
    "balance_sheet": balance_sheet,
    "income_statement": income_statement,
    "prudential": prudential,
    "loan_classification": loan_classification,
    "deposits": deposits,
    "cash_transactions": cash_transactions,
    "suspicious": suspicious,
}


def build(kind: str, start: date, end: date) -> dict:
    from django.utils import timezone

    ctx = Ctx(start, end)
    out = BUILDERS[kind](ctx)
    out["warnings"] = list(dict.fromkeys(ctx.warnings + out.get("warnings", [])))
    out["rates"] = ctx.rates_used()
    out["generated_at"] = timezone.now().isoformat(timespec="seconds")
    return out
