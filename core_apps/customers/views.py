from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core_apps.accounts import services as account_services
from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .forms import (AccountOpenForm, AccountStatusForm, CaptureForm, DecisionForm, DocumentsForm, MobileLinkForm,
                    MobileUnlinkForm, ReviewForm)
from .models import Customer, KYCCase

S = KYCCase.Status


@require_perm("customers.view")
def customer_list(request):
    qs = Customer.objects.all()
    q = request.GET.get("q", "").strip()
    for term in q.split():
        qs = qs.filter(Q(email__icontains=term) | Q(first_name__icontains=term) | Q(last_name__icontains=term)
                       | Q(phone_number__icontains=term) | Q(kyc_cases__id_number__icontains=term)
                       | Q(cif_number__icontains=term) | Q(accounts__account_number__icontains=term))
    page = Paginator(qs.distinct().order_by("last_name", "first_name"), 25).get_page(request.GET.get("page"))
    latest = {c.customer_id: c for c in KYCCase.objects.filter(customer__in=[u.pk for u in page]).order_by("created_at")}
    for user in page:
        user.kyc = latest.get(user.pk)
    return render(request, "customers/list.html", {"page": page, "q": q})


@require_perm("customers.view")
def customer_detail(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    cases = list(customer.kyc_cases.select_related("captured_by", "reviewed_by", "decided_by"))
    accounts = (customer.accounts.select_related("mobile_user", "mobile_linked_by")
                if has_perm(request.user, "accounts.view") else None)
    audit(request, "customer_view", object_type="customer", object_id=str(customer.pk), detail=customer.email)
    return render(request, "customers/detail.html", {
        "customer": customer, "cases": cases, "case": cases[0] if cases else None, "accounts": accounts})


@require_perm("customers.capture")
def capture(request):
    form = CaptureForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        user_data, case_data = form.split()
        try:
            case = services.capture(maker=request.user, user_data=user_data, case_data=case_data, request=request)
        except services.KYCError as exc:
            messages.error(request, str(exc))
            return render(request, "customers/capture.html", {"form": form})
        if case.duplicate_of_id:
            messages.warning(request, "A possible duplicate customer was detected and flagged for the analyst.")
        messages.success(request, f"Application {case.reference} captured and sent to KYC review.")
        return redirect("customers:kyc_detail", reference=case.reference)
    return render(request, "customers/capture.html", {"form": form})


@require_perm("kyc.review", "kyc.approve")
def kyc_queue(request):
    cases = KYCCase.objects.select_related("customer", "captured_by", "reviewed_by")
    user = request.user
    review_q = cases.filter(status=S.PENDING_REVIEW).exclude(captured_by=user) if has_perm(user, "kyc.review") else []
    approve_q = (cases.filter(status=S.PENDING_APPROVAL).exclude(Q(captured_by=user) | Q(reviewed_by=user))
                 if has_perm(user, "kyc.approve") else [])
    return render(request, "customers/kyc_queue.html", {"review_q": review_q, "approve_q": approve_q})


@require_perm("customers.view")
def kyc_detail(request, reference):
    case = get_object_or_404(KYCCase.objects.select_related("customer", "captured_by", "reviewed_by", "decided_by",
                                                             "duplicate_of"), reference=reference)
    user = request.user
    can_review = (has_perm(user, "kyc.review") and case.status == S.PENDING_REVIEW and case.captured_by_id != user.pk)
    can_decide = (has_perm(user, "kyc.approve") and case.status == S.PENDING_APPROVAL
                  and user.pk not in (case.captured_by_id, case.reviewed_by_id))
    can_resubmit = (has_perm(user, "customers.capture") and case.status == S.INFO_REQUESTED)
    audit(request, "kyc_view", object_type="kyc", object_id=str(case.pk), reference=case.reference)
    return render(request, "customers/kyc_detail.html", {
        "case": case, "can_review": can_review, "can_decide": can_decide, "can_resubmit": can_resubmit,
        "review_form": ReviewForm(case=case) if can_review else None,
        "decision_form": DecisionForm() if can_decide else None,
        "documents_form": DocumentsForm() if can_resubmit else None,
        "can_see_documents": has_perm(user, "kyc.documents"),
        "confirmed": case.screening_result == KYCCase.Screening.CONFIRMED})


@require_POST
@require_perm("kyc.review")
def kyc_review(request, reference):
    case = get_object_or_404(KYCCase, reference=reference)
    form = ReviewForm(request.POST, case=case)
    if form.is_valid():
        try:
            case = services.review(case, request.user, form.cleaned_data, request)
        except services.KYCError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Review saved. Status: {case.get_status_display()}.")
    else:
        messages.error(request, "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
    return redirect("customers:kyc_detail", reference=reference)


@require_POST
@require_perm("kyc.approve")
def kyc_decide(request, reference):
    case = get_object_or_404(KYCCase, reference=reference)
    form = DecisionForm(request.POST)
    if form.is_valid():
        try:
            case = services.decide(case, request.user, approve=form.cleaned_data["decision"] == "approve",
                                   note=form.cleaned_data["note"], request=request)
        except services.KYCError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Case {case.get_status_display().lower()}.")
    else:
        messages.error(request, "Choose a decision and give a rationale.")
    return redirect("customers:kyc_detail", reference=reference)


@require_POST
@require_perm("customers.capture")
def kyc_resubmit(request, reference):
    case = get_object_or_404(KYCCase, reference=reference)
    form = DocumentsForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(f"{k}: {' '.join(v)}" for k, v in form.errors.items()))
        return redirect("customers:kyc_detail", reference=reference)
    try:
        services.resubmit(case, request.user, request, **{k: v for k, v in form.cleaned_data.items() if v})
    except services.KYCError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Case resubmitted for review.")
    return redirect("customers:kyc_detail", reference=reference)


@require_perm("accounts.open_request")
def account_open(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    case = customer.latest_kyc
    form = AccountOpenForm(request.POST or None)
    if case is None or not case.is_valid:
        messages.error(request, "Accounts can only be opened for customers with verified, unexpired KYC.")
        return redirect("customers:detail", pk=customer.pk)
    if not case.has_documents:
        messages.error(request, "The ID / passport picture and the signature picture must be on file first.")
        return redirect("customers:detail", pk=customer.pk)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        req = approvals.create_request(
            kind="account_open", maker=request.user, request=request, currency=d["currency"],
            summary=f"Open {d['account_type']} {d['currency']} account for {customer.email}",
            payload={"customer_id": str(customer.pk), **d})
        messages.success(request, f"Submitted for approval as {req.reference}.")
        return redirect("approvals:detail", reference=req.reference)
    return render(request, "customers/account_open.html", {"form": form, "customer": customer})


@require_perm("accounts.restrict_request")
def account_status(request, pk):
    account = get_object_or_404(BankAccount.objects.select_related("customer"), pk=pk)
    form = AccountStatusForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        req = approvals.create_request(
            kind="account_status", maker=request.user, request=request, currency=account.currency,
            summary=f"{d['to'].title()} account {account.account_number}: {d['reason']}",
            payload={"account_id": str(account.pk), "to": d["to"], "reason": d["reason"]})
        messages.success(request, f"Submitted for approval as {req.reference}.")
        return redirect("approvals:detail", reference=req.reference)
    return render(request, "customers/account_status.html", {"form": form, "account": account})


# ------------------------------------------------------------------ KYC document images
DOCUMENT_FIELDS = {"id": "id_document_image", "signature": "signature_image"}


@never_cache
@require_perm("kyc.documents", "teller.cash")
def kyc_document(request, reference, kind):
    """Stream a KYC picture to staff. ID pictures need kyc.documents; tellers may see the signature
    specimen (to verify a withdrawal slip). Every view is audited; files have no public URL."""
    if kind not in DOCUMENT_FIELDS:
        raise Http404
    if kind == "id" and not has_perm(request.user, "kyc.documents"):
        audit(request, "access_denied", success=False, detail=request.path[:255],
              failure_reason="Missing permission: kyc.documents")
        return render(request, "portal/forbidden.html", status=403)
    case = get_object_or_404(KYCCase, reference=reference)
    f = getattr(case, DOCUMENT_FIELDS[kind])
    if not f:
        raise Http404
    audit(request, "kyc_document_view", object_type="kyc", object_id=str(case.pk), reference=case.reference,
          detail=kind)
    response = FileResponse(f.open("rb"))
    response["Content-Disposition"] = "inline"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store, private"
    return response


# ------------------------------------------------------------------ mobile banking link (banker only)
@require_POST
@require_perm("accounts.link_mobile")
def mobile_link(request, pk):
    account = get_object_or_404(BankAccount.objects.select_related("customer"), pk=pk)
    form = MobileLinkForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the email of the customer's mobile banking login.")
    else:
        try:
            account_services.link_mobile_user(account=account, email=form.cleaned_data["email"],
                                              banker=request.user, request=request)
        except account_services.MobileLinkError as exc:
            messages.error(request, str(exc.detail))
        else:
            messages.success(request, f"Account {account.account_number} is now available in mobile banking.")
    return redirect("customers:detail", pk=account.customer_id)


@require_POST
@require_perm("accounts.link_mobile")
def mobile_unlink(request, pk):
    account = get_object_or_404(BankAccount, pk=pk)
    form = MobileUnlinkForm(request.POST)
    try:
        account_services.unlink_mobile_user(account=account, banker=request.user,
                                            reason=form.data.get("reason", ""), request=request)
    except account_services.MobileLinkError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, f"Mobile banking access removed from account {account.account_number}.")
    return redirect("customers:detail", pk=account.customer_id)
