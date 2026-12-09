from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render

from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm
from core_apps.transactions.models import Transaction

from . import services
from .forms import ConvertForm, InterbankForm, RateForm
from .models import FxDeal, FxRate


@require_perm("treasury.view", "fx.rates")
def home(request):
    can_publish = has_perm(request.user, "fx.rates")
    form = RateForm(request.POST or None, base=services.base()) if can_publish else None
    if request.method == "POST":
        if not can_publish:
            return render(request, "portal/forbidden.html", status=403)
        if form.is_valid():
            d = form.cleaned_data
            try:
                rate = services.publish_rate(dealer=request.user, currency=d["currency"], mid=d["mid"],
                                             spread_percent=d["spread_percent"], request=request)
            except BankingError as exc:
                form.add_error(None, str(exc.detail))
            else:
                messages.success(request, f"{rate.currency} rate published." if rate.in_force else
                                 f"{rate.currency} moves more than {settings.FX_RATE_MAX_MOVE}%: sent to the CFO for approval.")
                return redirect("treasury:home")
    return render(request, "treasury/home.html", {
        "form": form, "rates": services.rate_sheet(), "positions": services.positions(), "base": services.base(),
        "pending_rates": FxRate.objects.filter(in_force=False, approved_by=None)[:10],
        "history": FxRate.objects.all()[:20]})


@require_perm("fx.convert")
def convert(request):
    form = ConvertForm(request.POST or None)
    quote = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            quote = services.quote(d["from_account"].currency, d["amount"], d["to_account"].currency)
            if request.POST.get("action") == "execute":
                deal = services.convert(actor=request.user, from_account=d["from_account"], to_account=d["to_account"],
                                        amount=d["amount"], channel=Transaction.Channel.TELLER,
                                        expected_buy_amount=request.POST.get("expected") or None, request=request)
                audit(request, "fx_customer_id_checked", object_type="fx_deal", object_id=str(deal.pk),
                      reference=deal.reference, detail=d["customer_id_ref"][:60])
                if deal.status == FxDeal.Status.PENDING_APPROVAL:
                    messages.success(request, f"{deal.reference} is above the approval limit: sent to Treasury "
                                              f"({deal.approval_reference}).")
                else:
                    messages.success(request, f"{deal.reference}: {deal.sell_amount:,.2f} {deal.sell_currency} exchanged "
                                              f"for {deal.buy_amount:,.2f} {deal.buy_currency}.")
                return redirect("treasury:convert")
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
    return render(request, "treasury/convert.html", {"form": form, "quote": quote})


@require_perm("treasury.deal")
def interbank(request):
    form = InterbankForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            deal = services.book_interbank(
                dealer=request.user, counterparty_bic=d["counterparty_bic"], we_buy_currency=d["we_buy_currency"],
                we_buy_amount=d["we_buy_amount"], we_sell_currency=d["we_sell_currency"],
                we_sell_amount=d["we_sell_amount"], receive_nostro=d["receive_nostro"], pay_nostro=d["pay_nostro"],
                value_date=d["value_date"], note=d["note"], request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"Deal {deal.reference} sent to the CFO for approval ({deal.approval_reference}).")
            return redirect("treasury:deals")
    return render(request, "treasury/interbank.html", {"form": form})


@require_perm("treasury.view")
def deals(request):
    page = Paginator(FxDeal.objects.select_related("from_account", "to_account", "created_by"), 40).get_page(
        request.GET.get("page"))
    return render(request, "treasury/deals.html", {"page": page, "base": services.base()})
