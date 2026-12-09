from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.common.exceptions import BankingError
from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import exports, services
from .forms import GenerateForm, SubmittedForm
from .models import FIU_KINDS, RegulatoryReport

VIEW_PERMS = ("regreport.view", "regreport.prepare", "regreport.prepare_fiu", "regreport.approve")


def _visible_kinds(user):
    financial = any(has_perm(user, p) for p in ("regreport.view", "regreport.prepare", "regreport.approve"))
    fiu = any(has_perm(user, p) for p in ("regreport.prepare_fiu", "aml.decide", "audit.view"))
    return [k for k in RegulatoryReport.Kind.values if (fiu if k in FIU_KINDS else financial)]


def _preparable(user):
    return [k for k in RegulatoryReport.Kind.values if has_perm(user, services.prepare_perm(k))]


@require_perm(*VIEW_PERMS)
def index(request):
    preparable = _preparable(request.user)
    form = GenerateForm(request.POST or None, kinds=preparable)
    if request.method == "POST":
        if not preparable:
            return render(request, "portal/forbidden.html", status=403)
        if form.is_valid():
            d = form.cleaned_data
            try:
                r = services.generate(maker=request.user, kind=d["kind"], start=d["period_start"],
                                      end=d["period_end"], request=request)
            except BankingError as exc:
                messages.error(request, str(exc.detail))
            else:
                return redirect("regreport:detail", reference=r.reference)
    reports = RegulatoryReport.objects.filter(kind__in=_visible_kinds(request.user)).select_related(
        "prepared_by", "approved_by")[:200]
    return render(request, "regreport/index.html", {"form": form, "reports": reports, "can_prepare": bool(preparable)})


def _get(request, reference):
    r = get_object_or_404(RegulatoryReport.objects.select_related("prepared_by", "approved_by", "submitted_by"),
                          reference=reference)
    return r if r.kind in _visible_kinds(request.user) else None


@require_perm(*VIEW_PERMS)
def detail(request, reference):
    r = _get(request, reference)
    if r is None:
        return render(request, "portal/forbidden.html", status=403)
    can_prepare = has_perm(request.user, services.prepare_perm(r.kind))
    audit(request, "regreport_view", object_type="regreport", object_id=str(r.pk), reference=r.reference)
    return render(request, "regreport/detail.html", {"r": r, "can_prepare": can_prepare,
                                                     "submitted_form": SubmittedForm()})


@require_POST
@require_perm("regreport.prepare", "regreport.prepare_fiu")
def action(request, reference):
    r = _get(request, reference)
    if r is None or not has_perm(request.user, services.prepare_perm(r.kind)):
        return render(request, "portal/forbidden.html", status=403)
    try:
        what = request.POST.get("action")
        if what == "submit_for_approval":
            r = services.submit_for_approval(r, maker=request.user, request=request)
            messages.success(request, f"Sent for approval ({r.approval_reference}).")
        elif what == "regenerate":
            if r.frozen:
                raise services.ReportError("An approved report or one waiting for approval cannot be regenerated.")
            new = services.generate(maker=request.user, kind=r.kind, start=r.period_start, end=r.period_end,
                                    request=request)
            return redirect("regreport:detail", reference=new.reference)
        elif what == "submitted":
            form = SubmittedForm(request.POST)
            ack = form.cleaned_data["acknowledgement"] if form.is_valid() else ""
            services.mark_submitted(r, user=request.user, acknowledgement=ack, request=request)
            messages.success(request, "Marked as submitted to the regulator.")
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    return redirect("regreport:detail", reference=r.reference)


@require_perm(*VIEW_PERMS)
def download(request, reference, fmt):
    r = _get(request, reference)
    if r is None:
        return render(request, "portal/forbidden.html", status=403)
    audit(request, "regreport_download", object_type="regreport", object_id=str(r.pk), reference=r.reference,
          detail=fmt)
    name = f"{r.kind}_{r.period_end}_{r.reference}"
    if fmt == "xml":
        resp = HttpResponse(exports.to_xml(r), content_type="application/xml")
        resp["Content-Disposition"] = f'attachment; filename="{name}.xml"'
    else:
        resp = HttpResponse(exports.to_csv(r), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return resp
