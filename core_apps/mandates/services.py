"""Mandate capture and approval, and the signing check used by the counter, SWIFT payments and mobile banking."""

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit

from . import rules as R
from .models import Mandate, Signatory


class MandateError(BankingError):
    default_detail = "The account mandate does not allow this."
    default_code = "mandate_error"


def active_mandate(account) -> Mandate | None:
    return Mandate.objects.filter(account=account, status=Mandate.Status.ACTIVE).prefetch_related("signatories").first()


@transaction.atomic
def submit(*, maker, account, rules_text: str, board_resolution: str, signatories: list[dict], request=None) -> Mandate:
    """signatories: [{name, title, group, id_number, email, signature_image}]"""
    try:
        bands = R.parse(rules_text)
    except R.RuleError as exc:
        raise MandateError(str(exc))
    if not signatories:
        raise MandateError("Add at least one signatory.")
    if not board_resolution.strip():
        raise MandateError("Give the board resolution or power of attorney reference.")
    groups = {s["group"].upper() for s in signatories}
    for band in bands:
        if "groups" in band and not set(band["groups"]) <= groups:
            raise MandateError(f"A rule needs group(s) {', '.join(sorted(set(band['groups']) - groups))} but no "
                               "signatory is in it.")
        need = band.get("any") or sum(band.get("groups", {}).values())
        if need > len(signatories):
            raise MandateError("A rule needs more signatures than there are signatories.")
    if Mandate.objects.filter(account=account, status=Mandate.Status.PENDING).exists():
        raise MandateError("A mandate change for this account is already waiting for approval.")
    m = Mandate.objects.create(account=account, status=Mandate.Status.PENDING, rules=bands, rules_text=rules_text.strip(),
                               board_resolution=board_resolution.strip()[:120], created_by=maker)
    for i, s in enumerate(signatories, 1):
        Signatory.objects.create(mandate=m, code=f"S{i}", name=s["name"][:120], title=s.get("title", "")[:80],
                                 group=s["group"].upper()[:1], id_number=s["id_number"][:60],
                                 email=(s.get("email") or "").lower(), signature_image=s["signature_image"])
    req = approvals.create_request(
        kind="mandate", maker=maker, request=request, payload={"mandate": str(m.pk)},
        summary=f"Mandate {m.reference} for {account.account_number} ({account.customer.full_name}): "
                f"{len(signatories)} signatories; " + "; ".join(
                    f"{'above' if b['up_to'] is None else 'up to ' + b['up_to']}: {R.describe(b)}" for b in bands))
    m.approval_reference = req.reference
    m.save(update_fields=["approval_reference", "updated_at"])
    return m


def execute(req, checker, request):
    m = Mandate.objects.select_for_update().get(pk=req.payload["mandate"])
    if m.status != Mandate.Status.PENDING:
        raise MandateError("This mandate was already handled.")
    Mandate.objects.filter(account=m.account, status=Mandate.Status.ACTIVE).update(
        status=Mandate.Status.SUPERSEDED, updated_at=timezone.now())
    m.status, m.approved_by, m.approved_at = Mandate.Status.ACTIVE, checker, timezone.now()
    m.save()
    audit(request, "mandate_activated", actor=checker, object_type="mandate", object_id=str(m.pk), reference=m.reference,
          detail=f"account {m.account.account_number}")
    return m.reference


def not_executed(req):
    Mandate.objects.filter(pk=req.payload.get("mandate"), status=Mandate.Status.PENDING).update(
        status=Mandate.Status.REJECTED, updated_at=timezone.now())


def check(account, amount: Decimal, signed_by: str) -> str:
    """Staff channels: the codes of the signatories who signed (e.g. 'S1,S3') must satisfy the band for the amount.
    Returns a note for the audit trail; raises MandateError otherwise. Accounts without a mandate pass."""
    m = active_mandate(account)
    if m is None:
        return ""
    codes = [c.strip().upper() for c in (signed_by or "").replace(";", ",").split(",") if c.strip()]
    by_code = {s.code: s for s in m.signatories.all()}
    unknown = [c for c in codes if c not in by_code]
    if unknown:
        raise MandateError(f"{', '.join(unknown)} is not a signatory of this account.")
    if len(set(codes)) != len(codes):
        raise MandateError("The same signatory is listed twice.")
    band = R.band_for(m.rules, Decimal(amount))
    if not R.satisfied(band, [by_code[c].group for c in codes]):
        raise MandateError(f"For {Decimal(amount):,.2f} the mandate needs {R.describe(band)}; signed by "
                           f"{', '.join(codes) or 'nobody'}.")
    return f"mandate {m.reference}: signed by " + ", ".join(f"{c} {by_code[c].name}" for c in codes)


def check_mobile(account, amount: Decimal, user) -> None:
    """Mobile banking: allowed only when the login belongs to a signatory who may sign alone for this amount."""
    m = active_mandate(account)
    if m is None:
        return
    signer = next((s for s in m.signatories.all() if s.email and s.email == (user.email or "").lower()), None)
    band = R.band_for(m.rules, Decimal(amount))
    if signer is None or not R.single_signature(band, signer.group):
        raise MandateError(f"This account's mandate needs {R.describe(band)} for {Decimal(amount):,.2f}. "
                           "Sign at the branch.")
