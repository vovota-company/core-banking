"""FX rates, customer conversions, interbank deals, positions and revaluation.

Accounting (every leg at the mid rate, the spread is income at once, positions are revalued at end of day):
* foreign-currency leg the bank receives:  Dr 2010 customer (or nostro) / Cr 1600 position   [in that currency]
* foreign-currency leg the bank pays out:  Dr 1600 position / Cr 2010 customer (or nostro)    [in that currency]
* base-currency journal: Dr 1601 (received x mid), Cr 1601 (paid x mid), base-currency customer legs directly on
  2010, and the difference to 4030 FX trading income.
* revaluation: position x today's mid compared with its base cost -> Dr/Cr 1601 against 4031.
"""

from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError, InsufficientFunds
from core_apps.ledger import services as ledger
from core_apps.ledger.models import Journal
from core_apps.portal.audit import audit
from core_apps.transactions import services as txn_services
from core_apps.transactions.models import Transaction

from .models import FxDeal, FxPosition, FxRate

POSITION, POSITION_BASE, FX_INCOME, FX_REVALUATION, SETTLEMENT = "1600", "1601", "4030", "4031", "1020"
CENT = Decimal("0.01")


class FxError(BankingError):
    default_detail = "The currency exchange could not be done."
    default_code = "fx_error"


def base() -> str:
    return settings.BANK_BASE_CURRENCY


def q(value, rounding=ROUND_HALF_UP) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=rounding)


# ------------------------------------------------------------------ rates
def current_rate(currency: str) -> FxRate | None:
    return FxRate.objects.filter(currency=currency, in_force=True).order_by("-created_at").first()


def rate_sheet() -> list[FxRate]:
    seen, out = set(), []
    for r in FxRate.objects.filter(in_force=True).order_by("currency", "-created_at"):
        if r.currency not in seen:
            seen.add(r.currency)
            out.append(r)
    return out


def _mid(currency: str) -> Decimal:
    if currency == base():
        return Decimal(1)
    r = current_rate(currency)
    if r is None:
        raise FxError(f"No exchange rate is published for {currency}.")
    return r.mid


@db_transaction.atomic
def publish_rate(*, dealer, currency: str, mid: Decimal, spread_percent: Decimal, request=None) -> FxRate:
    currency = currency.upper()
    if currency == base():
        raise FxError(f"{base()} is the base currency; its rate is always 1.")
    if mid <= 0 or not (0 <= spread_percent < 20):
        raise FxError("The mid rate must be positive and the spread between 0 and 20%.")
    spread = Decimal(spread_percent) / 100
    previous = current_rate(currency)
    move = abs(mid - previous.mid) / previous.mid * 100 if previous else Decimal(0)
    big = previous is not None and move > Decimal(settings.FX_RATE_MAX_MOVE)
    rate = FxRate.objects.create(currency=currency, mid=mid, buy=mid * (1 - spread), sell=mid * (1 + spread),
                                 published_by=dealer, in_force=not big)
    if big:
        approvals.create_request(
            kind="fx_rate", maker=dealer, request=request, currency=currency, payload={"rate": str(rate.pk)},
            summary=f"{currency} rate moves {move:.2f}% ({previous.mid} -> {mid}); above the {settings.FX_RATE_MAX_MOVE}% "
                    "limit for publishing without approval")
    audit(request, "fx_rate_published" if not big else "fx_rate_needs_approval", object_type="fx_rate",
          object_id=str(rate.pk), detail=f"{currency} mid {mid} spread {spread_percent}% move {move:.2f}%")
    return rate


def execute_rate(req, checker, request):
    rate = FxRate.objects.get(pk=req.payload["rate"])
    rate.in_force, rate.approved_by = True, checker
    rate.save(update_fields=["in_force", "approved_by", "updated_at"])
    return f"{rate.currency} {rate.mid}"


# ------------------------------------------------------------------ quotes
def quote(sell_currency: str, sell_amount: Decimal, buy_currency: str) -> dict:
    """What a customer gets for `sell_amount` of `sell_currency` (the bank buys it) in `buy_currency`."""
    if sell_currency == buy_currency:
        raise FxError("Choose two different currencies.")
    sell_amount = q(sell_amount)
    if sell_amount <= 0:
        raise FxError("The amount must be greater than zero.")
    b = base()
    r_in = None if sell_currency == b else current_rate(sell_currency)
    r_out = None if buy_currency == b else current_rate(buy_currency)
    for cur, r in ((sell_currency, r_in), (buy_currency, r_out)):
        if cur != b and r is None:
            raise FxError(f"No exchange rate is published for {cur}.")
    base_amount = sell_amount * (r_in.buy if r_in else 1)
    buy_amount = q(base_amount / (r_out.sell if r_out else 1), ROUND_DOWN)
    if buy_amount <= 0:
        raise FxError("The amount is too small to exchange.")
    text = " ; ".join(x for x in [r_in and f"{sell_currency} bought at {r_in.buy:.6f}",
                                   r_out and f"{buy_currency} sold at {r_out.sell:.6f}"] if x)
    return {"sell_currency": sell_currency, "sell_amount": sell_amount, "buy_currency": buy_currency,
            "buy_amount": buy_amount, "base_equivalent": q(base_amount), "rate_text": text,
            "rate": (buy_amount / sell_amount).quantize(Decimal("0.000001"))}


# ------------------------------------------------------------------ booking
def _book(deal: FxDeal, *, receive_line, pay_line, actor, approved_by=None):
    """Post the currency journals and the base-currency journal of a deal and move the positions.
    receive_line / pay_line: GL code (or None when it is a customer account posted separately) for each side."""
    b = base()
    legs = [("in", deal.sell_currency, deal.sell_amount, receive_line), ("out", deal.buy_currency, deal.buy_amount, pay_line)]
    base_lines = []
    for side, cur, amount, gl in legs:
        if cur == b:
            # base-currency leg sits directly in the base journal
            base_lines.append((gl, amount, 0, deal.reference) if side == "in" else (gl, 0, amount, deal.reference))
            continue
        value = q(amount * _mid(cur))
        if side == "in":
            lines = [(gl, amount, 0, deal.reference), (POSITION, 0, amount, f"Bought {cur} {deal.reference}")]
            base_lines.append((POSITION_BASE, value, 0, f"Bought {cur} {deal.reference}"))
            pos_amount, pos_cost = amount, value
        else:
            lines = [(POSITION, amount, 0, f"Sold {cur} {deal.reference}"), (gl, 0, amount, deal.reference)]
            base_lines.append((POSITION_BASE, 0, value, f"Sold {cur} {deal.reference}"))
            pos_amount, pos_cost = -amount, -value
        ledger.post_journal(source=Journal.Source.FX, source_ref=deal.reference, currency=cur, lines=lines,
                            description=f"FX {deal.reference} {cur} leg", created_by=actor, approved_by=approved_by)
        pos, _ = FxPosition.objects.select_for_update().get_or_create(currency=cur)
        pos.amount += pos_amount
        pos.base_cost += pos_cost
        pos.save()
    debit = sum(l[1] for l in base_lines)
    credit = sum(l[2] for l in base_lines)
    income = debit - credit
    if income > 0:
        base_lines.append((FX_INCOME, 0, income, f"FX margin {deal.reference}"))
    elif income < 0:
        base_lines.append((FX_INCOME, -income, 0, f"FX margin {deal.reference}"))
    ledger.post_journal(source=Journal.Source.FX, source_ref=deal.reference, currency=b, lines=base_lines,
                        description=f"FX {deal.reference} {b} equivalent", created_by=actor, approved_by=approved_by)


def _position_after(currency: str, change: Decimal) -> Decimal:
    pos = FxPosition.objects.filter(currency=currency).first()
    return (pos.amount if pos else Decimal(0)) + change


def _check_limits(deal: FxDeal):
    limits = settings.FX_POSITION_LIMITS
    for cur, change in ((deal.sell_currency, deal.sell_amount), (deal.buy_currency, -deal.buy_amount)):
        if cur == base() or cur not in limits:
            continue
        after = _position_after(cur, change)
        if abs(after) > limits[cur] and abs(after) > abs(_position_after(cur, Decimal(0))):
            raise FxError(f"This deal would take the open {cur} position to {after:,.2f}, over the limit of "
                          f"{limits[cur]:,.2f}. Treasury must cover the position first.")


def _customer_transactions(deal: FxDeal, actor, channel):
    """Debit and credit the customer's two accounts (sub-ledger) and post their 2010 lines inside the deal."""
    locked = txn_services._lock_accounts(deal.from_account_id, deal.to_account_id)
    src, dst = locked[deal.from_account_id], locked[deal.to_account_id]
    for a in (src, dst):
        txn_services._require_active(a)
    if src.balance < deal.sell_amount:
        raise InsufficientFunds()
    src.balance -= deal.sell_amount
    dst.balance += deal.buy_amount
    src.save(update_fields=["balance", "updated_at"])
    dst.save(update_fields=["balance", "updated_at"])
    branch = getattr(actor, "branch", None) if channel != Transaction.Channel.ONLINE else None
    t_out = Transaction.objects.create(
        transaction_type=Transaction.Type.FX_OUT, amount=deal.sell_amount, currency=src.currency, account=src,
        balance_after=src.balance, created_by=actor, channel=channel, branch=branch,
        description=f"Exchange {deal.sell_amount} {deal.sell_currency} to {deal.buy_amount} {deal.buy_currency} ({deal.reference})")
    t_in = Transaction.objects.create(
        transaction_type=Transaction.Type.FX_IN, amount=deal.buy_amount, currency=dst.currency, account=dst,
        balance_after=dst.balance, created_by=actor, channel=channel, branch=branch,
        description=f"Exchange {deal.sell_amount} {deal.sell_currency} to {deal.buy_amount} {deal.buy_currency} ({deal.reference})")
    deal.transactions = f"{t_out.reference},{t_in.reference}"


@db_transaction.atomic
def convert(*, actor, from_account: BankAccount, to_account: BankAccount, amount: Decimal, channel: str,
            expected_buy_amount: Decimal | None = None, request=None) -> FxDeal:
    """Exchange between two accounts of the same customer. Above FX_APPROVAL_LIMIT (base equivalent) a staff
    conversion waits for Treasury approval; a mobile conversion is limited to MOBILE_FX_LIMIT."""
    from_account.refresh_from_db()
    to_account.refresh_from_db()
    if from_account.customer_id != to_account.customer_id:
        raise FxError("Both accounts must belong to the same customer.")
    if channel == Transaction.Channel.ONLINE:
        txn_services._require_mobile_owner(channel, from_account, actor)
        txn_services._require_mobile_owner(channel, to_account, actor)
    qt = quote(from_account.currency, amount, to_account.currency)
    if expected_buy_amount is not None and q(expected_buy_amount) != qt["buy_amount"]:
        raise FxError("The rate changed since your quote. Ask for a new quote.")
    if from_account.balance < qt["sell_amount"]:
        raise InsufficientFunds()
    big = qt["base_equivalent"] >= Decimal(settings.FX_APPROVAL_LIMIT)
    if channel == Transaction.Channel.ONLINE and qt["base_equivalent"] > Decimal(settings.MOBILE_FX_LIMIT):
        raise FxError(f"Mobile exchanges are limited to {Decimal(settings.MOBILE_FX_LIMIT):,.0f} {base()} equivalent. "
                      "Visit a branch for larger amounts.")
    deal = FxDeal(kind=FxDeal.Kind.CUSTOMER, status=FxDeal.Status.DONE, sell_currency=qt["sell_currency"],
                  sell_amount=qt["sell_amount"], buy_currency=qt["buy_currency"], buy_amount=qt["buy_amount"],
                  rate_text=qt["rate_text"], base_value_in=q(qt["sell_amount"] * _mid(qt["sell_currency"])),
                  base_value_out=q(qt["buy_amount"] * _mid(qt["buy_currency"])), from_account=from_account,
                  to_account=to_account, channel=channel, created_by=actor, value_date=timezone.localdate())
    _check_limits(deal)
    if big:
        deal.status = FxDeal.Status.PENDING_APPROVAL
        deal.save()
        req = approvals.create_request(
            kind="fx_conversion", maker=actor, request=request, amount=qt["base_equivalent"], currency=base(),
            payload={"deal": str(deal.pk)},
            summary=f"Exchange {deal.sell_amount:,.2f} {deal.sell_currency} to {deal.buy_amount:,.2f} {deal.buy_currency} "
                    f"for {from_account.customer.full_name}")
        deal.approval_reference = req.reference
        deal.save(update_fields=["approval_reference", "updated_at"])
        return deal
    deal.save()
    _execute_customer(deal, actor)
    audit(request, "fx_conversion", actor=actor, object_type="fx_deal", object_id=str(deal.pk),
          reference=deal.reference, detail=f"{deal} {deal.rate_text}")
    return deal


def _execute_customer(deal: FxDeal, actor, approved_by=None):
    _customer_transactions(deal, actor, deal.channel)
    _book(deal, receive_line=ledger.DEPOSITS, pay_line=ledger.DEPOSITS, actor=actor, approved_by=approved_by)
    deal.status, deal.approved_by = FxDeal.Status.DONE, approved_by
    deal.save()


def execute_conversion(req, checker, request):
    deal = FxDeal.objects.select_for_update().get(pk=req.payload["deal"])
    if deal.status != FxDeal.Status.PENDING_APPROVAL:
        raise FxError("This exchange was already handled.")
    _check_limits(deal)
    _execute_customer(deal, req.maker, approved_by=checker)
    audit(request, "fx_conversion", actor=checker, object_type="fx_deal", object_id=str(deal.pk),
          reference=deal.reference, detail=f"{deal} approved")
    return deal.reference


def deal_not_executed(req):
    FxDeal.objects.filter(pk=req.payload.get("deal"), status=FxDeal.Status.PENDING_APPROVAL).update(
        status=FxDeal.Status.REJECTED, updated_at=timezone.now())


# ------------------------------------------------------------------ interbank deals
@db_transaction.atomic
def book_interbank(*, dealer, counterparty_bic: str, we_buy_currency: str, we_buy_amount: Decimal,
                   we_sell_currency: str, we_sell_amount: Decimal, receive_nostro, pay_nostro, value_date: date,
                   note="", request=None) -> FxDeal:
    """A deal with another bank, settled through our nostros (or 1020 for the base currency). CFO approves."""
    if we_buy_currency == we_sell_currency:
        raise FxError("Choose two different currencies.")
    for cur, nostro in ((we_buy_currency, receive_nostro), (we_sell_currency, pay_nostro)):
        if cur != base() and (nostro is None or nostro.currency != cur or nostro.kind != "nostro"):
            raise FxError(f"Choose our {cur} nostro account for the {cur} leg.")
    deal = FxDeal(kind=FxDeal.Kind.INTERBANK, status=FxDeal.Status.PENDING_APPROVAL, sell_currency=we_buy_currency,
                  sell_amount=q(we_buy_amount), buy_currency=we_sell_currency, buy_amount=q(we_sell_amount),
                  rate_text=f"{q(we_sell_amount) / q(we_buy_amount):.6f} {we_sell_currency} per {we_buy_currency}",
                  base_value_in=q(we_buy_amount * _mid(we_buy_currency)),
                  base_value_out=q(we_sell_amount * _mid(we_sell_currency)), counterparty_bic=counterparty_bic.upper(),
                  receive_nostro=receive_nostro if we_buy_currency != base() else None,
                  pay_nostro=pay_nostro if we_sell_currency != base() else None, value_date=value_date,
                  created_by=dealer, note=note[:255])
    deal.save()
    req = approvals.create_request(
        kind="fx_interbank", maker=dealer, request=request, amount=deal.base_value_in, currency=base(),
        payload={"deal": str(deal.pk)},
        summary=f"Interbank FX with {deal.counterparty_bic}: buy {deal.sell_amount:,.2f} {deal.sell_currency}, "
                f"sell {deal.buy_amount:,.2f} {deal.buy_currency}, value {value_date}; margin vs mid {deal.margin:,.2f} {base()}")
    deal.approval_reference = req.reference
    deal.save(update_fields=["approval_reference", "updated_at"])
    return deal


def execute_interbank(req, checker, request):
    deal = FxDeal.objects.select_for_update().select_related("receive_nostro", "pay_nostro").get(pk=req.payload["deal"])
    if deal.status != FxDeal.Status.PENDING_APPROVAL:
        raise FxError("This deal was already handled.")
    _book(deal, receive_line=deal.receive_nostro.gl_code if deal.receive_nostro else SETTLEMENT,
          pay_line=deal.pay_nostro.gl_code if deal.pay_nostro else SETTLEMENT, actor=req.maker, approved_by=checker)
    deal.status, deal.approved_by = FxDeal.Status.DONE, checker
    deal.save()
    audit(request, "fx_interbank_booked", actor=checker, object_type="fx_deal", object_id=str(deal.pk),
          reference=deal.reference, detail=str(deal))
    return deal.reference


# ------------------------------------------------------------------ positions and revaluation
def positions() -> list[dict]:
    out = []
    for p in FxPosition.objects.order_by("currency"):
        r = current_rate(p.currency)
        value = q(p.amount * r.mid) if r else None
        limit = settings.FX_POSITION_LIMITS.get(p.currency)
        out.append({"currency": p.currency, "amount": p.amount, "base_cost": p.base_cost, "mid": r.mid if r else None,
                    "value": value, "unrealised": (value - p.base_cost) if value is not None else None, "limit": limit,
                    "usage": (abs(p.amount) / limit * 100).quantize(Decimal("0.1")) if limit else None})
    return out


@db_transaction.atomic
def revalue(*, actor=None, request=None) -> list[tuple]:
    """Bring each open position to today's mid rate: Dr/Cr 1601 against 4031. For the end-of-day batch."""
    done = []
    for p in FxPosition.objects.select_for_update().order_by("currency"):
        r = current_rate(p.currency)
        if r is None:
            continue
        value = q(p.amount * r.mid)
        diff = value - p.base_cost
        if diff:
            lines = [(POSITION_BASE, diff, 0, f"Revalue {p.currency}"), (FX_REVALUATION, 0, diff, f"Revalue {p.currency}")] \
                if diff > 0 else [(FX_REVALUATION, -diff, 0, f"Revalue {p.currency}"), (POSITION_BASE, 0, -diff, f"Revalue {p.currency}")]
            ledger.post_journal(source=Journal.Source.FX, source_ref=f"REVAL-{p.currency}", currency=base(), lines=lines,
                                description=f"FX revaluation {p.currency} {p.amount} at {r.mid}", created_by=actor)
            p.base_cost = value
            p.save()
            done.append((p.currency, diff))
    if done:
        audit(request, "fx_revaluation", actor=actor, object_type="fx_position", detail=str(done))
    return done
