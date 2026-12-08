from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.approvals import services as approvals
from core_apps.portal.audit import audit
from core_apps.portal.rbac import require_perm

from .forms import AsOfForm, ManualJournalForm
from .models import ChartAccount, Journal
from .services import ensure_default_chart, subledger_reconciliation, trial_balance


@require_perm("gl.view")
def chart(request):
    ensure_default_chart()
    balances = {}
    for r in (ChartAccount.objects.values("code", "lines__journal__currency")
              .annotate(d=Sum("lines__debit"), c=Sum("lines__credit"))):
        if r["lines__journal__currency"]:
            balances.setdefault(r["code"], []).append(
                (r["lines__journal__currency"], (r["d"] or 0) - (r["c"] or 0)))
    return render(request, "ledger/chart.html", {"accounts": ChartAccount.objects.all(), "balances": balances})


@require_perm("gl.view")
def journals(request):
    qs = Journal.objects.select_related("created_by", "approved_by")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(reference__icontains=q) | Q(source_ref__icontains=q) | Q(description__icontains=q))
    if request.GET.get("source"):
        qs = qs.filter(source=request.GET["source"])
    page = Paginator(qs, 40).get_page(request.GET.get("page"))
    return render(request, "ledger/journals.html", {"page": page, "q": q, "sources": Journal.Source.choices,
                                                     "source": request.GET.get("source", "")})


@require_perm("gl.view")
def journal_detail(request, reference):
    journal = get_object_or_404(Journal.objects.select_related("created_by", "approved_by", "reverses"),
                                reference=reference)
    lines = journal.lines.select_related("account")
    return render(request, "ledger/journal_detail.html", {
        "journal": journal, "lines": lines,
        "total": sum(l.debit for l in lines),
        "reversed_by": Journal.objects.filter(reverses=journal).first(),
    })


@require_perm("gl.journal_create")
def journal_new(request):
    ensure_default_chart()
    form = ManualJournalForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        req = approvals.create_request(
            kind="manual_journal", maker=request.user, request=request, amount=d["total"], currency=d["currency"],
            summary=f"Manual journal: {d['description']}",
            payload={"description": d["description"], "currency": d["currency"], "document_ref": d["document_ref"],
                     "lines": d["lines"]})
        messages.success(request, f"Journal submitted for approval as {req.reference}. "
                                  "It posts only after a different, authorised approver approves it.")
        return redirect("approvals:detail", reference=req.reference)
    return render(request, "ledger/journal_new.html", {"form": form})


@require_POST
@require_perm("gl.journal_create")
def journal_reverse(request, reference):
    journal = get_object_or_404(Journal, reference=reference)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "A reason is required for a reversal.")
        return redirect("ledger:journal", reference=reference)
    if journal.source != Journal.Source.MANUAL or Journal.objects.filter(reverses=journal).exists():
        messages.error(request, "Only manual journals that have not been reversed can be reversed here.")
        return redirect("ledger:journal", reference=reference)
    req = approvals.create_request(
        kind="journal_reversal", maker=request.user, request=request, currency=journal.currency,
        summary=f"Reverse {journal.reference}: {reason}", payload={"journal": journal.reference, "reason": reason})
    messages.success(request, f"Reversal submitted for approval as {req.reference}.")
    return redirect("approvals:detail", reference=req.reference)


@require_perm("gl.view")
def trial_balance_view(request):
    form = AsOfForm(request.GET or None)
    as_of = form.cleaned_data.get("as_of") if form.is_valid() else None
    rows, totals = trial_balance(as_of)
    audit(request, "report_view", object_type="report", detail=f"trial_balance as_of={as_of or 'now'}")
    return render(request, "ledger/trial_balance.html", {
        "form": form, "rows": rows, "totals": totals, "recon": subledger_reconciliation(), "as_of": as_of})
