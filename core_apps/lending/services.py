"""Loan workflow.

Credit Officer prepares the application  ->  Credit Manager approves (CEO / CFO above LOAN_LARGE_AMOUNT)
->  Credit Officer confirms the conditions (contract signed, collateral registered) and asks for disbursement
->  Head of Operations approves: money credited to the customer's account (Dr 1500 / Cr 2010), fee charged.
Each instalment's interest is booked when it falls due (Dr 1510 / Cr 4020). Repayments are taken from the
customer's account: penalty, then interest, then principal, oldest first (Dr 2010 / Cr 4020, 1510, 1500).
"""

from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.customers.models import KYCCase
from core_apps.ledger import services as ledger
from core_apps.ledger.models import Journal
from core_apps.portal.audit import audit
from core_apps.transactions import services as money_services
from core_apps.transactions.models import Transaction

from . import schedule as sched
from .models import ZERO, Instalment, Loan, LoanProduct, Repayment

LOANS_GL, INTEREST_RECEIVABLE, INTEREST_INCOME, FEE_INCOME, LOAN_LOSSES = "1500", "1510", "4020", "4010", "5030"
S = Loan.Status


class LoanError(BankingError):
    default_detail = "The loan operation could not be done."
    default_code = "loan_error"


def _today() -> date:
    return timezone.localdate()


def _lock(loan: Loan) -> Loan:
    return Loan.objects.select_for_update().select_related("account", "product", "customer").get(pk=loan.pk)


# ------------------------------------------------------------------ application and approval
def assess(product: LoanProduct, amount: Decimal, term: int, monthly_income: Decimal, obligations: Decimal) -> dict:
    rows = sched.build(amount, product.annual_rate, term, product.method, _today())
    first = rows[0]["principal"] + rows[0]["interest"]
    dti = (Decimal(obligations) + first) / Decimal(monthly_income) * 100 if monthly_income else Decimal("999")
    return {"instalment": first, "dti": sched.money(dti), "total_interest": sum(r["interest"] for r in rows),
            "fee": sched.money(amount * product.fee_percent / 100)}


@transaction.atomic
def apply(*, officer, customer, account: BankAccount, product: LoanProduct, amount: Decimal, term: int, purpose: str,
          monthly_income: Decimal, monthly_obligations: Decimal, collateral: str = "", guarantor: str = "",
          dti_justification: str = "", request=None) -> Loan:
    if not product.is_active:
        raise LoanError("This loan product is no longer offered.")
    kyc = customer.latest_kyc
    if kyc is None or kyc.status != KYCCase.Status.VERIFIED:
        raise LoanError("The customer's KYC must be verified before a loan can be requested.")
    if account.customer_id != customer.pk or not account.is_active:
        raise LoanError("Choose an active account of this customer for disbursement and repayments.")
    if account.currency != product.currency:
        raise LoanError(f"The product lends in {product.currency}; the account is in {account.currency}.")
    if not product.min_amount <= amount <= product.max_amount:
        raise LoanError(f"The amount must be between {product.min_amount:,.2f} and {product.max_amount:,.2f}.")
    if not product.min_term <= term <= product.max_term:
        raise LoanError(f"The term must be between {product.min_term} and {product.max_term} months.")
    if monthly_income <= 0:
        raise LoanError("Enter the customer's verified monthly income.")
    if not purpose.strip():
        raise LoanError("State the purpose of the loan.")
    if Loan.objects.filter(customer=customer, status__in=[S.PENDING_APPROVAL, S.PENDING_DISBURSEMENT]).exists():
        raise LoanError("This customer already has a loan request in progress.")
    a = assess(product, amount, term, monthly_income, monthly_obligations)
    if a["dti"] > Decimal(settings.LOAN_MAX_DTI) and not dti_justification.strip():
        raise LoanError(f"Repayments would take {a['dti']}% of income (policy maximum {settings.LOAN_MAX_DTI}%). "
                        "Give a justification for the approver, or lower the amount or extend the term.")
    loan = Loan.objects.create(
        customer=customer, account=account, product=product, currency=product.currency, principal=amount,
        term_months=term, annual_rate=product.annual_rate, method=product.method, fee_amount=a["fee"],
        instalment=a["instalment"], purpose=purpose.strip()[:255], monthly_income=monthly_income,
        monthly_obligations=monthly_obligations, debt_to_income=a["dti"], dti_justification=dti_justification[:500],
        collateral=collateral[:500], guarantor=guarantor[:255], status=S.PENDING_APPROVAL, officer=officer,
        branch=officer.branch)
    large = amount >= Decimal(settings.LOAN_LARGE_AMOUNT)
    req = approvals.create_request(
        kind="loan_approval_large" if large else "loan_approval", maker=officer, request=request, amount=amount,
        currency=loan.currency, payload={"loan": str(loan.pk)},
        summary=f"Loan {loan.reference} {customer.full_name}: {amount:,.2f} {loan.currency} over {term} months, "
                f"DTI {a['dti']}%")
    loan.approval_reference = req.reference
    loan.save(update_fields=["approval_reference", "updated_at"])
    audit(request, "loan_applied", actor=officer, object_type="loan", object_id=str(loan.pk), reference=loan.reference,
          detail=f"{amount} {loan.currency} {term}m {product.code} DTI {a['dti']}%")
    return loan


def execute_approval(req, checker, request):
    loan = _lock(Loan.objects.get(pk=req.payload["loan"]))
    if loan.status != S.PENDING_APPROVAL:
        raise LoanError("This loan is not waiting for approval.")
    loan.status, loan.approved_by, loan.approved_at = S.APPROVED, checker, timezone.now()
    loan.decision_note = (getattr(req, "decision_comment", "") or "")[:500]
    loan.save()
    audit(request, "loan_approved", actor=checker, object_type="loan", object_id=str(loan.pk), reference=loan.reference)
    return loan.reference


def approval_not_executed(req):
    Loan.objects.filter(pk=req.payload.get("loan"), status=S.PENDING_APPROVAL).update(
        status=S.REJECTED, updated_at=timezone.now())


@transaction.atomic
def request_disbursement(loan: Loan, *, officer, conditions: str, request=None) -> Loan:
    loan = _lock(loan)
    if loan.status != S.APPROVED:
        raise LoanError("Only an approved loan can be disbursed.")
    if not conditions.strip():
        raise LoanError("Confirm the disbursement conditions (contract signed, collateral registered).")
    loan.status, loan.disbursement_conditions = S.PENDING_DISBURSEMENT, conditions.strip()[:500]
    req = approvals.create_request(
        kind="loan_disbursement", maker=officer, request=request, amount=loan.principal, currency=loan.currency,
        payload={"loan": str(loan.pk)},
        summary=f"Disburse loan {loan.reference} to {loan.account.account_number}: {loan.principal:,.2f} {loan.currency}")
    loan.approval_reference = req.reference
    loan.save()
    return loan


def execute_disbursement(req, checker, request):
    loan = _lock(Loan.objects.get(pk=req.payload["loan"]))
    if loan.status != S.PENDING_DISBURSEMENT:
        raise LoanError("This loan is not waiting for disbursement.")
    maker = req.maker
    txn = money_services.bank_posting(
        account_id=loan.account_id, amount=loan.principal, txn_type=Transaction.Type.LOAN_DISBURSEMENT, actor=maker,
        approved_by=checker, description=f"Loan {loan.reference} disbursed",
        counter_lines=[(LOANS_GL, loan.principal, f"Loan {loan.reference}")])
    if loan.fee_amount > 0:
        money_services.bank_posting(
            account_id=loan.account_id, amount=loan.fee_amount, txn_type=Transaction.Type.FEE, actor=maker,
            approved_by=checker, description=f"Arrangement fee loan {loan.reference}",
            counter_lines=[(FEE_INCOME, loan.fee_amount, f"Fee loan {loan.reference}")])
    today = _today()
    first_due = sched.add_months(today, 1)
    rows = sched.build(loan.principal, loan.annual_rate, loan.term_months, loan.method, first_due)
    Instalment.objects.bulk_create([Instalment(loan=loan, number=r["number"], due_date=r["due_date"],
                                               principal_due=r["principal"], interest_due=r["interest"]) for r in rows])
    loan.status, loan.disbursed_at, loan.disbursed_by = S.ACTIVE, timezone.now(), checker
    loan.disbursement_txn, loan.outstanding_principal = txn.reference, loan.principal
    loan.first_due_date, loan.maturity_date = rows[0]["due_date"], rows[-1]["due_date"]
    loan.save()
    audit(request, "loan_disbursed", actor=checker, object_type="loan", object_id=str(loan.pk),
          reference=loan.reference, detail=f"{loan.principal} {loan.currency} to {loan.account.account_number} {txn.reference}")
    return txn.reference


def disbursement_not_executed(req):
    Loan.objects.filter(pk=req.payload.get("loan"), status=S.PENDING_DISBURSEMENT).update(
        status=S.APPROVED, updated_at=timezone.now())


# ------------------------------------------------------------------ due dates, arrears, penalties
def recognise_due_interest(loan: Loan, today: date | None = None, actor=None) -> Decimal:
    """Book the interest of instalments that have fallen due: Dr 1510 / Cr 4020. Idempotent."""
    today = today or _today()
    total = ZERO
    for inst in loan.instalments.filter(due_date__lte=today, interest_recognised=False):
        if inst.interest_due > 0:
            ledger.post_journal(
                source=Journal.Source.LOAN, source_ref=loan.reference, currency=loan.currency,
                description=f"Interest due loan {loan.reference} instalment {inst.number}",
                lines=[(INTEREST_RECEIVABLE, inst.interest_due, 0, f"{loan.reference}/{inst.number}"),
                       (INTEREST_INCOME, 0, inst.interest_due, f"{loan.reference}/{inst.number}")],
                created_by=actor)
            total += inst.interest_due
        inst.interest_recognised = True
        inst.save(update_fields=["interest_recognised"])
    return total


def classify(days: int) -> str:
    C = Loan.Classification
    if days > 360:
        return C.LOSS
    if days > 180:
        return C.DOUBTFUL
    if days > 90:
        return C.SUBSTANDARD
    if days > 30:
        return C.WATCH
    return C.STANDARD


def refresh_arrears(loan: Loan, today: date | None = None) -> Loan:
    today = today or _today()
    oldest = next((i for i in loan.instalments.filter(due_date__lt=today).order_by("number") if not i.is_paid), None)
    loan.days_past_due = (today - oldest.due_date).days if oldest else 0
    loan.classification = classify(loan.days_past_due)
    loan.save(update_fields=["days_past_due", "classification", "updated_at"])
    return loan


def accrue_penalty(loan: Loan, day: date) -> Decimal:
    """One day of penalty interest on overdue principal and interest (memorandum until paid). For the EOD batch."""
    if loan.product.penalty_rate <= 0:
        return ZERO
    daily = loan.product.penalty_rate / Decimal(36500)
    total = ZERO
    for inst in loan.instalments.filter(due_date__lt=day):
        base = inst.unpaid_principal + inst.unpaid_interest
        if base > 0:
            p = sched.money(base * daily)
            if p > 0:
                inst.penalty_due += p
                inst.save(update_fields=["penalty_due"])
                total += p
    return total


def amount_due(loan: Loan, today: date | None = None) -> Decimal:
    today = today or _today()
    return sum((i.unpaid for i in loan.instalments.filter(due_date__lte=today)), ZERO)


# ------------------------------------------------------------------ repayments
def _post_repayment(loan, actor, kind, principal, interest, penalty, note=""):
    total = principal + interest + penalty
    lines = [(LOANS_GL, principal, f"Principal {loan.reference}"),
             (INTEREST_RECEIVABLE, interest, f"Interest {loan.reference}"),
             (INTEREST_INCOME, penalty, f"Penalty {loan.reference}")]
    txn = money_services.bank_posting(
        account_id=loan.account_id, amount=total, txn_type=Transaction.Type.LOAN_REPAYMENT, actor=actor,
        description=f"Loan {loan.reference} {note or 'repayment'}", counter_lines=lines)
    return Repayment.objects.create(loan=loan, kind=kind, amount=total, principal=principal, interest=interest,
                                    penalty=penalty, transaction_reference=txn.reference, created_by=actor)


def _close_if_repaid(loan: Loan):
    if loan.outstanding_principal <= 0 and not any(not i.is_paid for i in loan.instalments.all()):
        loan.status, loan.closed_at = S.CLOSED, timezone.now()


@transaction.atomic
def collect(loan: Loan, *, actor, today: date | None = None, request=None) -> Repayment | None:
    """Take what has fallen due from the repayment account, as far as the balance allows."""
    today = today or _today()
    loan = _lock(loan)
    if loan.status != S.ACTIVE:
        raise LoanError("Only an active loan can be repaid.")
    recognise_due_interest(loan, today, actor)
    account = BankAccount.objects.get(pk=loan.account_id)
    available = account.balance if account.is_active else ZERO
    principal = interest = penalty = ZERO
    for inst in loan.instalments.filter(due_date__lte=today).order_by("number"):
        for field, part in (("penalty", inst.unpaid_penalty), ("interest", inst.unpaid_interest),
                            ("principal", inst.unpaid_principal)):
            take = min(part, available)
            if take <= 0:
                continue
            available -= take
            setattr(inst, f"{field}_paid", getattr(inst, f"{field}_paid") + take)
            if field == "penalty":
                penalty += take
            elif field == "interest":
                interest += take
            else:
                principal += take
        if inst.is_paid and inst.paid_at is None:
            inst.paid_at = today
        inst.save()
    if principal + interest + penalty <= 0:
        refresh_arrears(loan, today)
        return None
    rep = _post_repayment(loan, actor, Repayment.Kind.SCHEDULED, principal, interest, penalty)
    loan.outstanding_principal -= principal
    _close_if_repaid(loan)
    loan.save()
    refresh_arrears(loan, today)
    audit(request, "loan_repayment", actor=actor, object_type="loan", object_id=str(loan.pk), reference=loan.reference,
          detail=f"{rep.amount} ({principal} principal, {interest} interest, {penalty} penalty) {rep.transaction_reference}")
    return rep


@transaction.atomic
def prepay(loan: Loan, *, actor, amount: Decimal, customer_request: str, today: date | None = None,
           request=None) -> Repayment:
    """Customer-requested early repayment: first what is due, then extra principal. The remaining instalments
    are recalculated over the same number of months (lower instalments). Paying the whole balance closes it."""
    today = today or _today()
    if not customer_request.strip():
        raise LoanError("Record the customer's signed request (reference) for an early repayment.")
    collect(loan, actor=actor, today=today, request=request)
    loan = _lock(loan)
    if loan.status != S.ACTIVE:
        raise LoanError("The loan is already repaid.")
    if amount_due(loan, today) > 0:
        raise LoanError("Overdue amounts must be paid first; the account does not hold enough to cover them.")
    extra = min(Decimal(amount), loan.outstanding_principal)
    if extra <= 0:
        raise LoanError("Nothing to prepay.")
    if BankAccount.objects.get(pk=loan.account_id).balance < extra:
        raise LoanError("The account does not hold that much.")
    future = list(loan.instalments.filter(due_date__gt=today).order_by("number"))
    settle = extra == loan.outstanding_principal
    rep = _post_repayment(loan, actor, Repayment.Kind.SETTLEMENT if settle else Repayment.Kind.PREPAYMENT, extra,
                          ZERO, ZERO, note=f"early repayment ({customer_request.strip()[:40]})")
    loan.outstanding_principal -= extra
    first_number = future[0].number if future else None
    due_dates = [i.due_date for i in future]
    Instalment.objects.filter(pk__in=[i.pk for i in future]).delete()
    if loan.outstanding_principal > 0 and due_dates:
        rows = sched.build(loan.outstanding_principal, loan.annual_rate, len(due_dates), loan.method, due_dates[0])
        Instalment.objects.bulk_create([Instalment(loan=loan, number=first_number + k, due_date=due_dates[k],
                                                   principal_due=r["principal"], interest_due=r["interest"])
                                        for k, r in enumerate(rows)])
    _close_if_repaid(loan)
    loan.save()
    audit(request, "loan_prepaid", actor=actor, object_type="loan", object_id=str(loan.pk), reference=loan.reference,
          detail=f"{extra} {loan.currency} early repayment, request {customer_request[:60]} {rep.transaction_reference}")
    return rep


# ------------------------------------------------------------------ write-off
@transaction.atomic
def request_write_off(loan: Loan, *, officer, reason: str, request=None) -> Loan:
    loan = _lock(loan)
    if loan.status != S.ACTIVE:
        raise LoanError("Only an active loan can be written off.")
    if loan.days_past_due < settings.LOAN_WRITE_OFF_MIN_DPD:
        raise LoanError(f"A loan is written off only after {settings.LOAN_WRITE_OFF_MIN_DPD} days past due.")
    if not reason.strip():
        raise LoanError("Give the reason and the recovery steps taken.")
    req = approvals.create_request(
        kind="loan_write_off", maker=officer, request=request, amount=loan.outstanding_principal,
        currency=loan.currency, payload={"loan": str(loan.pk), "reason": reason.strip()[:500]},
        summary=f"Write off loan {loan.reference}: {loan.outstanding_principal:,.2f} {loan.currency}, "
                f"{loan.days_past_due} days past due")
    loan.status, loan.approval_reference = S.WRITE_OFF_PENDING, req.reference
    loan.save()
    return loan


def execute_write_off(req, checker, request):
    loan = _lock(Loan.objects.get(pk=req.payload["loan"]))
    if loan.status != S.WRITE_OFF_PENDING:
        raise LoanError("This loan is not waiting for a write-off.")
    interest = sum((i.unpaid_interest for i in loan.instalments.filter(interest_recognised=True)), ZERO)
    principal = loan.outstanding_principal
    lines = [(LOAN_LOSSES, principal + interest, 0, f"Write-off {loan.reference}"),
             (LOANS_GL, 0, principal, f"Write-off {loan.reference}")]
    if interest > 0:
        lines.append((INTEREST_RECEIVABLE, 0, interest, f"Write-off interest {loan.reference}"))
    if principal + interest > 0:
        ledger.post_journal(source=Journal.Source.LOAN, source_ref=loan.reference, currency=loan.currency,
                            description=f"Write-off loan {loan.reference}: {req.payload.get('reason', '')}"[:255],
                            lines=lines, created_by=req.maker, approved_by=checker)
    loan.status, loan.written_off_amount, loan.closed_at = S.WRITTEN_OFF, principal + interest, timezone.now()
    loan.save()
    audit(request, "loan_written_off", actor=checker, object_type="loan", object_id=str(loan.pk),
          reference=loan.reference, detail=f"{principal} principal, {interest} interest")
    return loan.reference


def write_off_not_executed(req):
    Loan.objects.filter(pk=req.payload.get("loan"), status=S.WRITE_OFF_PENDING).update(
        status=S.ACTIVE, updated_at=timezone.now())


def portfolio(qs=None) -> list[dict]:
    from django.db.models import Count, Sum

    qs = qs if qs is not None else Loan.objects.filter(status=S.ACTIVE)
    rows = qs.values("currency", "classification").annotate(n=Count("id"), outstanding=Sum("outstanding_principal"))
    return sorted(rows, key=lambda r: (r["currency"], list(Loan.Classification.values).index(r["classification"])))
