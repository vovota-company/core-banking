"""Capture a company's signing mandate (Customer Service), list mandates, serve signature specimens."""

from django.contrib import messages
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render

from core_apps.accounts.models import BankAccount
from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .forms import MandateForm, SignatoryFormSet
from .models import Mandate, Signatory


@require_perm("mandates.capture", "accounts.view", "accounts.approve")
def index(request):
    qs = Mandate.objects.select_related("account__customer", "created_by", "approved_by")
    status = request.GET.get("status") or ""
    if status:
        qs = qs.filter(status=status)
    return render(request, "mandates/index.html", {"mandates": qs[:200], "status": status,
                                                   "statuses": Mandate.Status.choices})


@require_perm("mandates.capture", "accounts.view", "accounts.approve")
def account(request, pk):
    acct = get_object_or_404(BankAccount.objects.select_related("customer"), pk=pk)
    can_capture = has_perm(request.user, "mandates.capture")
    form = MandateForm(request.POST if request.method == "POST" else None)
    formset = SignatoryFormSet(request.POST if request.method == "POST" else None,
                               request.FILES if request.method == "POST" else None, prefix="sig")
    if request.method == "POST":
        if not can_capture:
            return render(request, "portal/forbidden.html", status=403)
        if form.is_valid() and formset.is_valid():
            signatories = [f.cleaned_data for f in formset.forms if f.cleaned_data and f.cleaned_data.get("name")]
            try:
                m = services.submit(maker=request.user, account=acct, signatories=signatories, request=request,
                                    rules_text=form.cleaned_data["rules_text"],
                                    board_resolution=form.cleaned_data["board_resolution"])
            except BankingError as exc:
                messages.error(request, str(exc.detail))
            else:
                audit(request, "mandate_submitted", object_type="mandate", object_id=str(m.pk),
                      reference=m.reference, detail=f"account {acct.account_number}")
                messages.success(request, f"Mandate {m.reference} sent for approval ({m.approval_reference}).")
                return redirect("mandates:account", pk=acct.pk)
    return render(request, "mandates/account.html", {
        "acct": acct, "form": form, "formset": formset, "can_capture": can_capture,
        "active": services.active_mandate(acct),
        "history": acct.mandates.prefetch_related("signatories").select_related("created_by", "approved_by")})


@require_perm("mandates.capture", "accounts.view", "accounts.approve", "teller.cash", "kyc.documents")
def signature(request, pk):
    s = get_object_or_404(Signatory.objects.select_related("mandate"), pk=pk)
    if not s.signature_image:
        raise Http404
    audit(request, "mandate_signature_view", object_type="mandate", object_id=str(s.mandate_id),
          reference=s.mandate.reference, detail=s.code)
    response = FileResponse(s.signature_image.open("rb"))
    response["Content-Disposition"] = "inline"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store, private"
    return response
