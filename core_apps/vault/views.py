"""Branch vault screens (custodian, managers, auditors) and the teller's side (confirm cash, return cash)."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.common.exceptions import BankingError
from core_apps.portal.rbac import has_perm, require_perm
from core_apps.users.models import Branch

from . import services
from .forms import CountForm, ExternalForm, IssueForm, ReturnForm
from .models import Vault, VaultCount, VaultMovement


def _vault(request):
    """The user's branch vault; head-office roles may pick a branch with ?branch=CODE."""
    branch = request.user.branch
    code = request.GET.get("branch") or request.POST.get("branch")
    if code and has_perm(request.user, "approvals.any_branch"):
        branch = Branch.objects.filter(code=code).first() or branch
    if branch is None:
        return None
    vault, _ = Vault.objects.get_or_create(branch=branch, defaults={"name": f"{branch.name} vault"})
    return vault


def _error(request, exc):
    messages.error(request, str(getattr(exc, "detail", exc)))


@require_perm("vault.view", "vault.operate")
def home(request):
    vault = _vault(request)
    if vault is None:
        messages.error(request, "You have no branch assigned.")
        return render(request, "vault/home.html", {})
    operate = has_perm(request.user, "vault.operate")
    action = request.POST.get("action") if request.method == "POST" else None
    issue_form = IssueForm(request.POST if action == "issue" else None, branch=vault.branch, prefix="issue")
    ext_form = ExternalForm(request.POST if action == "external" else None, prefix="ext")
    bal = services.balances(vault)
    count_form = CountForm(request.POST if action == "count" else None, currencies=sorted(bal) or ["USD"],
                           prefix="count")
    if action:
        if not operate:
            return render(request, "portal/forbidden.html", status=403)
        try:
            if action == "issue" and issue_form.is_valid():
                d = issue_form.cleaned_data
                m = services.issue_to_till(custodian=request.user, vault=vault, session=d["session"],
                                           currency=d["currency"], amount=d["amount"],
                                           denominations=d["denominations"], note=d["note"], request=request)
                messages.success(request, f"{m.reference}: {m.amount:,.2f} {m.currency} handed over; the teller "
                                          "confirms receipt on their till page.")
                return redirect(request.get_full_path())
            if action == "external" and ext_form.is_valid():
                d = ext_form.cleaned_data
                m = services.request_external(custodian=request.user, vault=vault, kind=d["direction"],
                                              currency=d["currency"], amount=d["amount"],
                                              counterparty=d["counterparty"], counter_gl=d["counter_gl"],
                                              denominations=d["denominations"], note=d["note"], request=request)
                messages.success(request, f"{m.reference} sent for approval ({m.approval_reference}).")
                return redirect(request.get_full_path())
            if action == "count" and count_form.is_valid():
                counted = {k[8:]: v for k, v in count_form.cleaned_data.items() if k.startswith("counted_")}
                c = services.record_count(custodian=request.user, vault=vault, counted=counted,
                                          note=count_form.cleaned_data["note"], request=request)
                messages.success(request, f"Count {c.reference} recorded" + (
                    f" with a difference {c.variance}." if c.has_variance else ", it agrees with the system.")
                    + " A second person must verify it.")
                return redirect(request.get_full_path())
        except BankingError as exc:
            _error(request, exc)
    return render(request, "vault/home.html", {
        "vault": vault, "balances": bal, "operate": operate,
        "can_verify": operate or has_perm(request.user, "vault.approve"),
        "issue_form": issue_form, "ext_form": ext_form, "count_form": count_form,
        "pending": vault.movements.filter(status__in=[VaultMovement.Status.PENDING,
                                                      VaultMovement.Status.PENDING_APPROVAL]).select_related("teller"),
        "recent": vault.movements.exclude(status__in=[VaultMovement.Status.PENDING,
                                                      VaultMovement.Status.PENDING_APPROVAL])
        .select_related("teller", "requested_by", "confirmed_by")[:30],
        "counts": vault.counts.select_related("counted_by", "verified_by")[:10],
        "branches": Branch.objects.all() if has_perm(request.user, "approvals.any_branch") else None,
    })


@require_perm("teller.session")
@require_POST
def return_cash(request):
    form = ReturnForm(request.POST)
    vault = services.vault_for(request.user)
    if vault is None:
        messages.error(request, "Your branch has no vault set up yet.")
    elif form.is_valid():
        d = form.cleaned_data
        try:
            m = services.return_from_till(teller=request.user, vault=vault, currency=d["currency"], amount=d["amount"],
                                          denominations=d["denominations"], note=d["note"], request=request)
        except BankingError as exc:
            _error(request, exc)
        else:
            messages.success(request, f"{m.reference}: hand the cash to the vault custodian; it leaves your till "
                                      "when they confirm.")
    else:
        messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
    return redirect("teller:till")


@require_perm("teller.session", "vault.operate")
@require_POST
def confirm_movement(request, reference):
    m = get_object_or_404(VaultMovement, reference=reference)
    accept = request.POST.get("decision") == "accept"
    try:
        services.confirm(m, user=request.user, accept=accept, note=request.POST.get("note", ""), request=request)
    except BankingError as exc:
        _error(request, exc)
    else:
        messages.success(request, f"{m.reference} {'confirmed' if accept else 'refused'}.")
    return redirect("teller:till" if m.kind == VaultMovement.Kind.ISSUE else "vault:home")


@require_perm("vault.operate", "vault.approve")
@require_POST
def verify_count(request, reference):
    c = get_object_or_404(VaultCount, reference=reference)
    try:
        services.verify_count(c, user=request.user, agree=request.POST.get("decision") == "agree",
                              note=request.POST.get("note", ""), request=request)
    except BankingError as exc:
        _error(request, exc)
    else:
        messages.success(request, f"Count {c.reference} verified.")
    return redirect("vault:home")
