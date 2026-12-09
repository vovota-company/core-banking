"""Vault workflow. Every movement needs two people:

* issue:    custodian issues cash to a teller's open till  -> the teller confirms receipt  -> Dr 1010 / Cr 1011
* return:   teller returns cash from their till            -> the custodian confirms        -> Dr 1011 / Cr 1010
* cash in:  custodian records cash arriving (central bank, cash centre)  -> manager approves -> Dr 1011 / Cr GL
* cash out: custodian sends cash out of the vault                         -> manager approves -> Dr GL / Cr 1011
* count:    custodian counts the vault -> a second person verifies; a difference is escalated (audit) and booked
            through a manual journal.
"""

from decimal import Decimal

from django.db import transaction
from django.db.models import Case, DecimalField, F, Sum, Value, When
from django.utils import timezone

from core_apps.approvals import services as approvals
from core_apps.common.exceptions import BankingError
from core_apps.ledger import services as ledger
from core_apps.ledger.models import Journal
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm
from core_apps.teller.models import TillSession
from core_apps.teller.till import cash_position

from .models import Vault, VaultCount, VaultMovement

VAULT_GL = "1011"
TILL_GL = ledger.CASH
K, S = VaultMovement.Kind, VaultMovement.Status
ZERO = Decimal("0.00")


class VaultError(BankingError):
    default_detail = "The vault operation could not be done."
    default_code = "vault_error"


def balances(vault: Vault) -> dict:
    """{currency: balance} from completed movements."""
    signed = Case(When(kind__in=[K.RETURN, K.CASH_IN], then=F("amount")), default=-F("amount"),
                  output_field=DecimalField(max_digits=18, decimal_places=2))
    rows = (vault.movements.filter(status=S.COMPLETED).values("currency").annotate(total=Sum(signed))
            .order_by("currency"))
    return {r["currency"]: r["total"] or ZERO for r in rows}


def vault_for(user) -> Vault | None:
    return Vault.objects.filter(branch_id=user.branch_id, is_active=True).first() if user.branch_id else None


def _check_branch(user, vault: Vault):
    if user.branch_id != vault.branch_id and not has_perm(user, "approvals.any_branch"):
        raise VaultError("This vault belongs to another branch.")


def _amount(amount) -> Decimal:
    amount = Decimal(amount)
    if amount <= 0:
        raise VaultError("The amount must be greater than zero.")
    return amount.quantize(Decimal("0.01"))


def _check_denominations(denominations: dict, amount: Decimal):
    if not denominations:
        return {}
    total = sum((Decimal(str(note)) * int(qty) for note, qty in denominations.items()), ZERO)
    if total != amount:
        raise VaultError(f"The notes listed add up to {total:,.2f}, not {amount:,.2f}.")
    return {str(k): int(v) for k, v in denominations.items() if int(v)}


def _post(movement: VaultMovement, approved_by, *, debit: str, credit: str):
    j = ledger.post_journal(
        source=Journal.Source.VAULT, source_ref=movement.reference, currency=movement.currency,
        description=f"{movement.get_kind_display()} {movement.reference} {movement.note}"[:255],
        lines=[(debit, movement.amount, 0, movement.get_kind_display()[:120]),
               (credit, 0, movement.amount, movement.get_kind_display()[:120])],
        created_by=movement.requested_by, approved_by=approved_by)
    movement.journal_reference = j.reference


def _locked(vault: Vault) -> Vault:
    return Vault.objects.select_for_update().get(pk=vault.pk)


# ------------------------------------------------------------------ vault <-> till
@transaction.atomic
def issue_to_till(*, custodian, vault: Vault, session: TillSession, currency: str, amount, denominations=None,
                  note="", request=None) -> VaultMovement:
    vault = _locked(vault)
    _check_branch(custodian, vault)
    amount = _amount(amount)
    if session.status != TillSession.Status.OPEN:
        raise VaultError("That till is not open.")
    if session.branch_id != vault.branch_id:
        raise VaultError("That till belongs to another branch.")
    if session.teller_id == custodian.pk:
        raise VaultError("You cannot issue cash to your own till.")
    if balances(vault).get(currency, ZERO) < amount:
        raise VaultError(f"The vault holds only {balances(vault).get(currency, ZERO):,.2f} {currency}.")
    m = VaultMovement.objects.create(
        vault=vault, kind=K.ISSUE, status=S.PENDING, currency=currency, amount=amount, till_session=session,
        teller=session.teller, requested_by=custodian, note=note[:255],
        denominations=_check_denominations(denominations or {}, amount))
    audit(request, "vault_issue_requested", object_type="vault_movement", object_id=str(m.pk), reference=m.reference,
          detail=f"{amount} {currency} to {session.teller.email} till {session.reference}")
    return m


@transaction.atomic
def return_from_till(*, teller, vault: Vault, currency: str, amount, denominations=None, note="",
                     request=None) -> VaultMovement:
    vault = _locked(vault)
    amount = _amount(amount)
    session = TillSession.objects.filter(teller=teller, status=TillSession.Status.OPEN).first()
    if session is None:
        raise VaultError("Open your till first.")
    if session.branch_id != vault.branch_id:
        raise VaultError("Return cash to the vault of your own branch.")
    available = cash_position(session).get(currency, {}).get("expected", ZERO)
    pending = sum((m.amount for m in session.vault_movements.filter(kind=K.RETURN, status=S.PENDING,
                                                                      currency=currency)), ZERO)
    if amount > available - pending:
        raise VaultError(f"Your till holds {available - pending:,.2f} {currency} that is not already being returned.")
    m = VaultMovement.objects.create(
        vault=vault, kind=K.RETURN, status=S.PENDING, currency=currency, amount=amount, till_session=session,
        teller=teller, requested_by=teller, note=note[:255],
        denominations=_check_denominations(denominations or {}, amount))
    audit(request, "vault_return_requested", object_type="vault_movement", object_id=str(m.pk),
          reference=m.reference, detail=f"{amount} {currency} from till {session.reference}")
    return m


@transaction.atomic
def confirm(movement: VaultMovement, *, user, accept: bool, note="", request=None) -> VaultMovement:
    """The other person confirms a till movement: the teller for an issue, the custodian for a return."""
    m = VaultMovement.objects.select_for_update().select_related("vault", "till_session").get(pk=movement.pk)
    if m.status != S.PENDING or m.kind not in (K.ISSUE, K.RETURN):
        raise VaultError("This movement is not waiting for confirmation.")
    if m.kind == K.ISSUE and user.pk != m.teller_id:
        raise VaultError("Only the teller who receives the cash confirms it.")
    if m.kind == K.RETURN:
        if user.pk == m.requested_by_id or not has_perm(user, "vault.operate"):
            raise VaultError("The vault custodian confirms cash returned to the vault.")
        _check_branch(user, m.vault)
    if m.till_session.status != TillSession.Status.OPEN:
        raise VaultError("The till has been closed in the meantime.")
    _locked(m.vault)
    m.confirmed_by, m.confirmed_at = user, timezone.now()
    if accept:
        if m.kind == K.ISSUE:
            if balances(m.vault).get(m.currency, ZERO) < m.amount:
                raise VaultError("The vault no longer holds enough cash.")
            _post(m, user, debit=TILL_GL, credit=VAULT_GL)
        else:
            _post(m, user, debit=VAULT_GL, credit=TILL_GL)
        m.status = S.COMPLETED
    else:
        m.status = S.REJECTED
    if note:
        m.note = f"{m.note} | {note}"[:255]
    m.save()
    audit(request, "vault_movement_confirmed" if accept else "vault_movement_rejected", success=accept,
          object_type="vault_movement", object_id=str(m.pk), reference=m.reference,
          detail=f"{m.get_kind_display()} {m.amount} {m.currency}" + (f" journal {m.journal_reference}" if accept else ""),
          failure_reason="" if accept else (note or "rejected")[:255])
    return m


# ------------------------------------------------------------------ cash in / out of the vault (maker/checker)
@transaction.atomic
def request_external(*, custodian, vault: Vault, kind: str, currency: str, amount, counterparty: str, counter_gl: str,
                     denominations=None, note="", request=None) -> VaultMovement:
    vault = _locked(vault)
    _check_branch(custodian, vault)
    amount = _amount(amount)
    if kind not in (K.CASH_IN, K.CASH_OUT):
        raise VaultError("Unknown movement.")
    if counter_gl in (VAULT_GL, TILL_GL):
        raise VaultError("Cash between the vault and tills is moved with an issue or a return.")
    if not counterparty.strip():
        raise VaultError("Say where the cash comes from or goes to.")
    if kind == K.CASH_OUT and balances(vault).get(currency, ZERO) < amount:
        raise VaultError(f"The vault holds only {balances(vault).get(currency, ZERO):,.2f} {currency}.")
    m = VaultMovement.objects.create(
        vault=vault, kind=kind, status=S.PENDING_APPROVAL, currency=currency, amount=amount,
        counterparty=counterparty.strip()[:120], counter_gl=counter_gl, requested_by=custodian, note=note[:255],
        denominations=_check_denominations(denominations or {}, amount))
    verb = "into" if kind == K.CASH_IN else "out of"
    req = approvals.create_request(
        kind="vault_cash", maker=custodian, request=request, amount=amount, currency=currency,
        summary=f"{amount:,.2f} {currency} {verb} the vault {vault.branch.code} ({m.counterparty})",
        payload={"movement": str(m.pk)})
    m.approval_reference = req.reference
    m.save(update_fields=["approval_reference", "updated_at"])
    return m


def execute_external(req, checker, request):
    m = VaultMovement.objects.select_for_update().select_related("vault").get(pk=req.payload["movement"])
    if m.status != S.PENDING_APPROVAL:
        raise VaultError("This movement was already handled.")
    _locked(m.vault)
    if m.kind == K.CASH_OUT:
        if balances(m.vault).get(m.currency, ZERO) < m.amount:
            raise VaultError("The vault no longer holds enough cash.")
        _post(m, checker, debit=m.counter_gl, credit=VAULT_GL)
    else:
        _post(m, checker, debit=VAULT_GL, credit=m.counter_gl)
    m.status, m.confirmed_by, m.confirmed_at = S.COMPLETED, checker, timezone.now()
    m.save()
    audit(request, "vault_cash_moved", actor=checker, object_type="vault_movement", object_id=str(m.pk),
          reference=m.reference, detail=f"{m.get_kind_display()} {m.amount} {m.currency} journal {m.journal_reference}")
    return m.reference


def external_not_executed(req):
    VaultMovement.objects.filter(pk=req.payload.get("movement"), status=S.PENDING_APPROVAL).update(
        status=S.REJECTED, updated_at=timezone.now())


# ------------------------------------------------------------------ counts
@transaction.atomic
def record_count(*, custodian, vault: Vault, counted: dict, note="", request=None) -> VaultCount:
    vault = _locked(vault)
    _check_branch(custodian, vault)
    expected = balances(vault)
    currencies = set(expected) | set(counted)
    counted = {c: Decimal(counted.get(c) or 0).quantize(Decimal("0.01")) for c in currencies}
    variance = {c: counted[c] - expected.get(c, ZERO) for c in currencies}
    c = VaultCount.objects.create(
        vault=vault, counted_by=custodian, note=note[:500],
        expected={k: str(v) for k, v in expected.items()}, counted={k: str(v) for k, v in counted.items()},
        variance={k: str(v) for k, v in variance.items() if v != 0})
    audit(request, "vault_counted", success=not c.has_variance, object_type="vault_count", object_id=str(c.pk),
          reference=c.reference, detail=f"counted {c.counted}",
          failure_reason=f"variance {c.variance}" if c.has_variance else "")
    return c


@transaction.atomic
def verify_count(count: VaultCount, *, user, agree: bool, note="", request=None) -> VaultCount:
    c = VaultCount.objects.select_for_update().get(pk=count.pk)
    if c.status != VaultCount.Status.PENDING:
        raise VaultError("This count was already verified.")
    if user.pk == c.counted_by_id:
        raise VaultError("A second person verifies the count (dual control).")
    _check_branch(user, c.vault)
    c.status = VaultCount.Status.VERIFIED if agree else VaultCount.Status.DISPUTED
    c.verified_by, c.verified_at = user, timezone.now()
    if note:
        c.note = f"{c.note} | {note}"[:500]
    c.save()
    audit(request, "vault_count_verified" if agree else "vault_count_disputed", success=agree and not c.has_variance,
          object_type="vault_count", object_id=str(c.pk), reference=c.reference,
          failure_reason=("" if agree else "second person disagrees") + (f" variance {c.variance}" if c.has_variance else ""))
    return c
