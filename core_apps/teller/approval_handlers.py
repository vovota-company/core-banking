from decimal import Decimal

from core_apps.accounts.models import BankAccount
from core_apps.approvals.registry import register
from core_apps.common.exceptions import BankingError
from core_apps.transactions import services
from core_apps.transactions.models import Transaction

from .audit import log_action
from .models import TellerAction
from .till import get_open_session


def _audit_fields(p, account, extra=None):
    return dict(account=account, account_number=account.account_number, amount=Decimal(p["amount"]),
                currency=account.currency, customer_id_ref=p.get("customer_id_ref", ""),
                narration=p.get("narration", ""), **(extra or {}))


def execute_cash_withdrawal(req, checker, request):
    p = req.payload
    if get_open_session(req.maker) is None:
        raise BankingError("The teller's till session is closed; the cash cannot be paid out.")
    account = BankAccount.objects.get(pk=p["account_id"])
    desc = f"Teller cash withdrawal: {p.get('narration', '')}".strip(": ")[:255]
    txn = services.withdraw(account_id=account.pk, amount=Decimal(p["amount"]), actor=req.maker, description=desc,
                            channel=Transaction.Channel.TELLER)
    log_action(request, TellerAction.Action.CASH_WITHDRAWAL, teller=req.maker, transaction=txn,
               transaction_reference=txn.reference, detail=f"approved {req.reference} by {checker.email}",
               **_audit_fields(p, account))
    return txn.reference


def execute_transfer(req, checker, request):
    p = req.payload
    source = BankAccount.objects.get(pk=p["source_id"])
    dest = BankAccount.objects.get(pk=p["destination_id"])
    desc = f"Teller transfer: {p.get('narration', '')}".strip(": ")[:255]
    txn = services.transfer(source_id=source.pk, destination_id=dest.pk, amount=Decimal(p["amount"]),
                            actor=req.maker, description=desc, channel=Transaction.Channel.TELLER)
    log_action(request, TellerAction.Action.TRANSFER, teller=req.maker, transaction=txn,
               transaction_reference=txn.reference, detail=f"approved {req.reference} by {checker.email}",
               **_audit_fields(p, source, {"counterparty_account_number": dest.account_number}))
    return txn.reference


register("cash_withdrawal", "Cash withdrawal above limit", "teller.approve", execute_cash_withdrawal, "arrow-up")
register("cash_transfer", "Counter transfer above limit", "teller.approve", execute_transfer, "transfer")
