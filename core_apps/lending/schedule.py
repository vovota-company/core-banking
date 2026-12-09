"""Repayment schedule arithmetic (monthly instalments, 30/360 monthly rate)."""

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def money(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def add_months(start: date, months: int, day: int | None = None) -> date:
    month = start.month - 1 + months
    year, month = start.year + month // 12, month % 12 + 1
    return date(year, month, min(day or start.day, calendar.monthrange(year, month)[1]))


def monthly_rate(annual_rate) -> Decimal:
    return Decimal(annual_rate) / Decimal(1200)


def annuity_payment(principal, annual_rate, n: int) -> Decimal:
    r = monthly_rate(annual_rate)
    principal = Decimal(principal)
    if r == 0:
        return money(principal / n)
    return money(principal * r / (1 - (1 + r) ** -n))


def build(principal, annual_rate, n: int, method: str, first_due: date) -> list[dict]:
    """[{number, due_date, principal, interest}] – the last line absorbs rounding so principal adds up exactly."""
    principal = money(principal)
    r = monthly_rate(annual_rate)
    balance = principal
    rows = []
    payment = annuity_payment(principal, annual_rate, n) if method == "annuity" else None
    equal_principal = money(principal / n)
    for i in range(1, n + 1):
        interest = money(balance * r)
        if i == n:
            part = balance
        elif method == "annuity":
            part = min(balance, payment - interest)
        else:
            part = min(balance, equal_principal)
        balance -= part
        rows.append({"number": i, "due_date": add_months(first_due, i - 1, first_due.day), "principal": part,
                     "interest": interest})
    return rows
