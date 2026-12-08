"""Money movement. Every operation is atomic and row-locked."""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import Sum
from django.utils import timezone

from core_apps.accounts.models import BankAccount
from core_apps.common.exceptions import AccountNotActive, BankingError, InsufficientFunds, LimitExceeded
from core_apps.security.models import SuspiciousActivity
from core_apps.security.services import record_activity

from core_apps.ledger.services import post_customer_transaction

from .models import Transaction

ZERO = Decimal("0.00")


def _lock_accounts(*account_ids) -> dict:
    """Lock rows in a stable order (prevents deadlocks on engines that support it)."""
    rows = BankAccount.objects.select_for_update().filter(pk__in=account_ids).order_by("pk")
    return {account.pk: account for account in rows}


def _require_active(account: BankAccount) -> None:
    if not account.is_active:
        raise AccountNotActive(f"Account {account.account_number} is {account.status}.")


def _outgoing_today(account: BankAccount) -> Decimal:
    start_of_day = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    total = Transaction.objects.filter(
        account=account,
        transaction_type__in=[Transaction.Type.WITHDRAWAL, Transaction.Type.TRANSFER],
        status=Transaction.Status.COMPLETED,
        created_at__gte=start_of_day,
    ).aggregate(total=Sum("amount"))["total"]
    return total or ZERO


def _require_within_daily_limit(account: BankAccount, amount: Decimal) -> None:
    if _outgoing_today(account) + amount > settings.DAILY_OUTGOING_LIMIT:
        raise LimitExceeded(
            f"Daily outgoing limit of {settings.DAILY_OUTGOING_LIMIT} {account.currency} would be exceeded."
        )


def _flag_if_suspicious(txn: Transaction, actor, ip) -> None:
    if txn.amount >= settings.SUSPICIOUS_TRANSACTION_AMOUNT:
        record_activity(
            SuspiciousActivity.ActivityType.LARGE_TRANSACTION,
            user=actor,
            ip_address=ip,
            details={"reference": txn.reference, "amount": str(txn.amount), "currency": txn.currency},
        )
    if actor is not None and getattr(actor, "pk", None):
        recent = Transaction.objects.filter(
            created_by=actor, created_at__gte=timezone.now() - timedelta(minutes=1)
        ).count()
        if recent >= settings.VELOCITY_MAX_PER_MINUTE:
            record_activity(
                SuspiciousActivity.ActivityType.RAPID_TRANSACTIONS,
                user=actor,
                ip_address=ip,
                details={"transactions_last_minute": recent},
            )


def _require_teller(channel: str, actor) -> None:
    """Cash only enters or leaves the bank at a teller counter. Mobile customers can never create money."""
    if channel != Transaction.Channel.TELLER or actor is None or getattr(actor, "role", "customer") == "customer":
        raise BankingError("Cash deposits and withdrawals can only be posted by a teller at a branch.")


def _require_mobile_owner(channel: str, source: BankAccount, actor) -> None:
    if channel == Transaction.Channel.ONLINE and (actor is None or source.mobile_user_id != actor.pk):
        raise BankingError("You can only transfer from an account linked to your mobile banking.")


def _branch(channel: str, actor):
    return getattr(actor, "branch", None) if channel == Transaction.Channel.TELLER else None


def _save(account: BankAccount) -> None:
    account.save(update_fields=["balance", "updated_at"])


@db_transaction.atomic
def deposit(
    *, account_id, amount: Decimal, actor, description: str = "", ip=None,
    channel: str = Transaction.Channel.TELLER,
) -> Transaction:
    _require_teller(channel, actor)
    account = _lock_accounts(account_id)[account_id]
    _require_active(account)
    account.balance += amount
    _save(account)
    txn = Transaction.objects.create(
        transaction_type=Transaction.Type.DEPOSIT,
        amount=amount,
        currency=account.currency,
        account=account,
        balance_after=account.balance,
        description=description,
        created_by=actor,
        channel=channel,
        branch=_branch(channel, actor),
    )
    post_customer_transaction(txn)  # double-entry journal, same DB transaction
    _flag_if_suspicious(txn, actor, ip)
    return txn


@db_transaction.atomic
def withdraw(
    *, account_id, amount: Decimal, actor, description: str = "", ip=None,
    channel: str = Transaction.Channel.TELLER,
) -> Transaction:
    _require_teller(channel, actor)
    account = _lock_accounts(account_id)[account_id]
    _require_active(account)
    if account.balance < amount:
        raise InsufficientFunds()
    _require_within_daily_limit(account, amount)
    account.balance -= amount
    _save(account)
    txn = Transaction.objects.create(
        transaction_type=Transaction.Type.WITHDRAWAL,
        amount=amount,
        currency=account.currency,
        account=account,
        balance_after=account.balance,
        description=description,
        created_by=actor,
        channel=channel,
        branch=_branch(channel, actor),
    )
    post_customer_transaction(txn)  # double-entry journal, same DB transaction
    _flag_if_suspicious(txn, actor, ip)
    return txn


@db_transaction.atomic
def transfer(
    *, source_id, destination_id, amount: Decimal, actor, description: str = "", ip=None,
    channel: str = Transaction.Channel.ONLINE,
) -> Transaction:
    if source_id == destination_id:
        raise BankingError("Source and destination accounts must differ.")
    locked = _lock_accounts(source_id, destination_id)
    source, destination = locked[source_id], locked[destination_id]
    _require_mobile_owner(channel, source, actor)
    _require_active(source)
    _require_active(destination)
    if source.currency != destination.currency:
        raise BankingError("Cross-currency transfers are not supported.")
    if source.balance < amount:
        raise InsufficientFunds()
    _require_within_daily_limit(source, amount)

    source.balance -= amount
    destination.balance += amount
    _save(source)
    _save(destination)
    txn = Transaction.objects.create(
        transaction_type=Transaction.Type.TRANSFER,
        amount=amount,
        currency=source.currency,
        account=source,
        counterparty_account=destination,
        balance_after=source.balance,
        description=description,
        created_by=actor,
        channel=channel,
        branch=_branch(channel, actor),
    )
    post_customer_transaction(txn)  # double-entry journal, same DB transaction
    _flag_if_suspicious(txn, actor, ip)
    return txn


def _require_bank_staff(actor) -> None:
    if actor is None or getattr(actor, "role", "customer") == "customer":
        raise BankingError("SWIFT payments are posted only by the bank's payments department.")


@db_transaction.atomic
def swift_debit(
    *, account_id, amount: Decimal, currency: str, actor, description: str = "", approved_by=None, ip=None,
    counter_gl=None,
) -> Transaction:
    """Debit a customer for an outgoing ISO 20022 (pacs.008) payment that has passed maker/checker."""
    _require_bank_staff(actor)
    account = _lock_accounts(account_id)[account_id]
    _require_active(account)
    if account.currency != currency:
        raise BankingError(f"The payment is in {currency} but account {account.account_number} is in {account.currency}.")
    if account.balance < amount:
        raise InsufficientFunds()
    account.balance -= amount
    _save(account)
    txn = Transaction.objects.create(
        transaction_type=Transaction.Type.PAYMENT_OUT, amount=amount, currency=account.currency, account=account,
        balance_after=account.balance, description=description[:255], created_by=actor,
        channel=Transaction.Channel.SWIFT, branch=getattr(actor, "branch", None),
    )
    post_customer_transaction(txn, approved_by=approved_by, counter_gl=counter_gl)
    _flag_if_suspicious(txn, actor, ip)
    return txn


@db_transaction.atomic
def swift_credit(
    *, account_id, amount: Decimal, currency: str, actor, description: str = "", approved_by=None, ip=None,
    counter_gl=None,
) -> Transaction:
    """Credit a beneficiary with an incoming ISO 20022 (pacs.008) payment that has passed maker/checker."""
    _require_bank_staff(actor)
    account = _lock_accounts(account_id)[account_id]
    _require_active(account)
    if account.currency != currency:
        raise BankingError(f"The payment is in {currency} but account {account.account_number} is in {account.currency}.")
    account.balance += amount
    _save(account)
    txn = Transaction.objects.create(
        transaction_type=Transaction.Type.PAYMENT_IN, amount=amount, currency=account.currency, account=account,
        balance_after=account.balance, description=description[:255], created_by=actor,
        channel=Transaction.Channel.SWIFT, branch=getattr(actor, "branch", None),
    )
    post_customer_transaction(txn, approved_by=approved_by, counter_gl=counter_gl)
    _flag_if_suspicious(txn, actor, ip)
    return txn
