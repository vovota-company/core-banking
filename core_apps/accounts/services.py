"""Mobile banking link: which login may operate a bank account from the mobile app.

Rules (enforced here, the only code that writes BankAccount.mobile_user):
* only a banker (staff permission accounts.link_mobile) can link or unlink;
* the login must be a mobile customer login with a verified email;
* that email must be exactly the email captured for the customer when the account was opened;
* an account has at most one linked login; to move it, unlink first (both steps are audited);
* the account must not be closed.
Because a card belongs to an account, a card is reachable from exactly one login as well.
"""

from django.db import transaction
from django.utils import timezone

from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.users.models import User

from .models import BankAccount


class MobileLinkError(BankingError):
    default_detail = "The mobile banking link could not be changed."
    default_code = "mobile_link_error"


def _norm(email: str) -> str:
    return (email or "").strip().lower()


def link_mobile_user(*, account: BankAccount, email: str, banker, request=None) -> BankAccount:
    try:
        return _link(account=account, email=email, banker=banker, request=request)
    except MobileLinkError as exc:
        # written outside the rolled-back transaction, so refused attempts stay on the audit trail
        audit(request, "mobile_link", actor=banker, success=False, object_type="account",
              object_id=str(account.pk), reference=account.account_number, failure_reason=str(exc.detail),
              detail=_norm(email))
        raise


@transaction.atomic
def _link(*, account: BankAccount, email: str, banker, request=None) -> BankAccount:
    account = BankAccount.objects.select_for_update().select_related("customer", "mobile_user").get(pk=account.pk)

    def refuse(reason: str):
        raise MobileLinkError(reason)

    if account.status == BankAccount.Status.CLOSED:
        refuse("The account is closed.")
    if _norm(email) != _norm(account.customer.email):
        refuse("The mobile email does not match the email captured when the account was opened "
               f"({account.customer.email}).")
    user = User.objects.filter(email__iexact=_norm(email)).first()
    if user is None or user.role != User.Role.CUSTOMER:
        refuse("No mobile banking user is registered with this email. The customer must register in the app first.")
    if not user.is_active or not user.is_email_verified:
        refuse("The mobile banking user has not verified their email or is suspended.")
    if account.mobile_user_id == user.pk:
        refuse("This account is already linked to this mobile user.")
    if account.mobile_user_id:
        refuse(f"This account is already linked to {account.mobile_user.email}. Unlink it first.")

    account.mobile_user, account.mobile_linked_at, account.mobile_linked_by = user, timezone.now(), banker
    account.save(update_fields=["mobile_user", "mobile_linked_at", "mobile_linked_by", "updated_at"])
    audit(request, "mobile_link", actor=banker, object_type="account", object_id=str(account.pk),
          reference=account.account_number, detail=f"linked to {user.email} (CIF {account.customer.cif_number})")
    return account


@transaction.atomic
def unlink_mobile_user(*, account: BankAccount, banker, reason: str, request=None) -> BankAccount:
    account = BankAccount.objects.select_for_update().select_related("mobile_user").get(pk=account.pk)
    reason = (reason or "").strip()
    if not account.mobile_user_id:
        raise MobileLinkError("This account is not linked to a mobile user.")
    if not reason:
        raise MobileLinkError("Give a reason for removing mobile access.")
    previous = account.mobile_user.email
    account.mobile_user, account.mobile_linked_at, account.mobile_linked_by = None, None, None
    account.save(update_fields=["mobile_user", "mobile_linked_at", "mobile_linked_by", "updated_at"])
    audit(request, "mobile_unlink", actor=banker, object_type="account", object_id=str(account.pk),
          reference=account.account_number, detail=f"unlinked {previous}: {reason}")
    return account
