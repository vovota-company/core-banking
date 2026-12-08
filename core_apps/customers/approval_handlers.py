from django.conf import settings

from core_apps.accounts.models import BankAccount
from core_apps.approvals.registry import register
from core_apps.common.exceptions import BankingError
from .models import Customer, KYCCase


def execute_account_open(req, checker, request):
    p = req.payload
    customer = Customer.objects.get(pk=p["customer_id"])
    case = KYCCase.objects.filter(customer=customer).order_by("-created_at").first()
    if case is None or not case.is_valid:
        raise BankingError("Customer KYC is not verified or has expired; the account cannot be opened.")
    if not case.has_documents:
        raise BankingError("The ID / passport picture and the signature picture must be on file to open an account.")
    open_count = BankAccount.objects.filter(customer=customer).exclude(status=BankAccount.Status.CLOSED).count()
    if open_count >= settings.MAX_OPEN_ACCOUNTS_PER_CUSTOMER:
        raise BankingError("Customer already has the maximum number of open accounts.")
    account = BankAccount.objects.create(customer=customer, name=p.get("name", ""), account_type=p["account_type"],
                                         currency=p["currency"])
    return account.account_number


def execute_account_status(req, checker, request):
    p = req.payload
    account = BankAccount.objects.select_for_update().get(pk=p["account_id"])
    target = p["to"]
    allowed = {"frozen": {"active"}, "active": {"frozen"}, "closed": {"active", "frozen"}}
    if account.status not in allowed.get(target, set()):
        raise BankingError(f"Account is {account.status}; it cannot change to {target}.")
    if target == "closed" and account.balance != 0:
        raise BankingError("The balance must be zero before the account can be closed.")
    account.status = target
    account.save(update_fields=["status", "updated_at"])
    return account.account_number


register("account_open", "Account opening", "accounts.approve", execute_account_open, "landmark")
register("account_status", "Account status change", "accounts.approve", execute_account_status, "lock")
