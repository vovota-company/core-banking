from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.accounts.models import BankAccount
from core_apps.approvals import services as approvals
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm
from core_apps.users.models import User

from . import services
from .forms import AccountOpenForm, AccountStatusForm, CaptureForm, DecisionForm, ReviewForm
from .models import KYCCase

S = KYCCase.Status


@require_perm("customers.view")
def customer_list(request):
    qs = User.objects.filter(role=User.Role.CUSTOMER)
    q = request.GET.get("q", "").strip()
    for term in q.split():
        qs = qs.filter(Q(email__icontains=term) | Q(first_name__icontains=term) | Q(last_name__icontains=term)
                       | Q(phone_number__icontains=term) | Q(kyc_cases__id_number__icontains=term)
                       | Q(accounts__account_number__icontains=term))
    page = Paginator(qs.distinct().order_by("last_name", "first_name"), 25).get_page(request.GET.get("page"))
    latest = {c.customer_id: c for c in KYCCase.objects.filter(customer__in=[u.pk for u in page]).order_by("created_at")}
    for user in page:
        user.kyc = latest.get(user.pk)
    return render(request, "customers/list.html", {"page": page, "q": q})


@require_perm("customers.view")
def customer_detail(request, pk):
    customer = get_object_or_404(User, pk=pk, role=User.Role.CUSTOMER)
    cases = list(customer.kyc_cases.select_related("captured_by", "reviewed_by", "decided_by"))
    accounts = customer.accounts.all() if has_perm(request.user, "accounts.view") else None
    audit(request, "customer_view", object_type="customer", object_id=str(customer.pk), detail=customer.email)
    return render(request, "customers/detail.html", {
        "customer": customer, "cases": cases, "case": cases[0] if cases else None, "accounts": accounts})


@require_perm("customers.capture")
def capture(request):
    form = CaptureForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user_data, case_data = form.split()
        case = services.capture(maker=request.user, user_data=user_data, case_data=case_data, request=request)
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
    try:
        services.resubmit(case, request.user, request)
    except services.KYCError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Case resubmitted for review.")
    return redirect("customers:kyc_detail", reference=reference)


@require_perm("accounts.open_request")
def account_open(request, pk):
    customer = get_object_or_404(User, pk=pk, role=User.Role.CUSTOMER)
    case = customer.kyc_cases.first()
    form = AccountOpenForm(request.POST or None)
    if case is None or not case.is_valid:
        messages.error(request, "Accounts can only be opened for customers with verified, unexpired KYC.")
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
    account = get_object_or_404(BankAccount.objects.select_related("owner"), pk=pk)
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
