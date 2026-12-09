"""Staff screens for loans. Who does what: see services.py and portal/rbac.py (lending.*)."""

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .forms import ApplicationForm, ConditionsForm, PrepayForm, ProductForm, WriteOffForm
from .models import Loan, LoanProduct


@require_perm("lending.view")
def loan_list(request):
    qs = Loan.objects.select_related("customer", "product", "account")
    q, status = request.GET.get("q", "").strip(), request.GET.get("status", "")
    if q:
        qs = qs.filter(Q(reference__iexact=q) | Q(customer__last_name__icontains=q) | Q(customer__cif_number=q)
                       | Q(account__account_number=q))
    if status:
        qs = qs.filter(status=status)
    page = Paginator(qs, 30).get_page(request.GET.get("page"))
    return render(request, "lending/list.html", {"page": page, "q": q, "status": status,
                                                 "statuses": Loan.Status.choices})


@require_perm("lending.originate")
def new_application(request):
    form = ApplicationForm(request.POST or None)
    preview = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        acct = d["account_number"]
        if request.POST.get("action") == "preview":
            preview = services.assess(d["product"], d["amount"], d["term_months"], d["monthly_income"],
                                      d["monthly_obligations"])
        else:
            try:
                loan = services.apply(
                    officer=request.user, customer=acct.customer, account=acct, product=d["product"],
                    amount=d["amount"], term=d["term_months"], purpose=d["purpose"],
                    monthly_income=d["monthly_income"], monthly_obligations=d["monthly_obligations"],
                    collateral=d["collateral"], guarantor=d["guarantor"], dti_justification=d["dti_justification"],
                    request=request)
            except BankingError as exc:
                form.add_error(None, str(exc.detail))
            else:
                messages.success(request, f"Loan {loan.reference} sent for credit approval ({loan.approval_reference}).")
                return redirect("lending:detail", reference=loan.reference)
    return render(request, "lending/new.html", {"form": form, "preview": preview})


@require_perm("lending.view")
def detail(request, reference):
    loan = get_object_or_404(Loan.objects.select_related("customer", "product", "account", "officer"),
                             reference=reference)
    audit(request, "loan_viewed", object_type="loan", object_id=str(loan.pk), reference=loan.reference)
    can = has_perm(request.user, "lending.originate")
    return render(request, "lending/detail.html", {
        "loan": loan, "instalments": loan.instalments.all(), "repayments": loan.repayments.all(),
        "due_now": services.amount_due(loan) if loan.status == Loan.Status.ACTIVE else None,
        "can": can, "conditions_form": ConditionsForm(), "prepay_form": PrepayForm(), "write_off_form": WriteOffForm()})


def _act(request, reference, fn, ok):
    loan = get_object_or_404(Loan, reference=reference)
    try:
        result = fn(loan)
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    else:
        messages.success(request, ok(result) if callable(ok) else ok)
    return redirect("lending:detail", reference=reference)


@require_perm("lending.originate")
@require_POST
def request_disbursement(request, reference):
    form = ConditionsForm(request.POST)
    conditions = form.cleaned_data["conditions"] if form.is_valid() else ""
    return _act(request, reference, lambda l: services.request_disbursement(l, officer=request.user,
                                                                             conditions=conditions, request=request),
                lambda l: f"Disbursement sent for approval ({l.approval_reference}).")


@require_perm("lending.originate")
@require_POST
def collect(request, reference):
    return _act(request, reference, lambda l: services.collect(l, actor=request.user, request=request),
                lambda r: f"Collected {r.amount:,.2f}." if r else "Nothing could be collected (nothing due, or no funds).")


@require_perm("lending.originate")
@require_POST
def prepay(request, reference):
    form = PrepayForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the amount and the customer's request reference.")
        return redirect("lending:detail", reference=reference)
    d = form.cleaned_data
    return _act(request, reference, lambda l: services.prepay(l, actor=request.user, amount=d["amount"],
                                                               customer_request=d["customer_request"], request=request),
                lambda r: f"Early repayment of {r.amount:,.2f} booked.")


@require_perm("lending.originate")
@require_POST
def write_off(request, reference):
    form = WriteOffForm(request.POST)
    reason = form.cleaned_data["reason"] if form.is_valid() else ""
    return _act(request, reference, lambda l: services.request_write_off(l, officer=request.user, reason=reason,
                                                                          request=request),
                lambda l: f"Write-off sent for approval ({l.approval_reference}).")


@require_perm("lending.view")
def portfolio(request):
    return render(request, "lending/portfolio.html", {
        "rows": services.portfolio(), "pending": Loan.objects.filter(status__in=[
            Loan.Status.PENDING_APPROVAL, Loan.Status.APPROVED, Loan.Status.PENDING_DISBURSEMENT]).count(),
        "overdue": Loan.objects.filter(status=Loan.Status.ACTIVE, days_past_due__gt=0)
        .select_related("customer").order_by("-days_past_due")[:50]})


@require_perm("lending.products", "lending.view")
def products(request):
    can = has_perm(request.user, "lending.products")
    edit = get_object_or_404(LoanProduct, pk=request.GET["edit"]) if can and request.GET.get("edit") else None
    form = ProductForm(request.POST or None, instance=edit) if can else None
    if request.method == "POST":
        if not can:
            return render(request, "portal/forbidden.html", status=403)
        if form.is_valid():
            product = form.save(commit=False)
            if not product.created_by_id:
                product.created_by = request.user
            product.save()
            audit(request, "loan_product_saved", object_type="loan_product", object_id=str(product.pk),
                  detail=str(product))
            messages.success(request, f"{product} saved.")
            return redirect("lending:products")
    return render(request, "lending/products.html", {"items": LoanProduct.objects.all(), "form": form, "edit": edit})
