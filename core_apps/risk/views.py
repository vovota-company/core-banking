from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core_apps.common.exceptions import BankingError
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .forms import ActionForm, EventForm, ReassessForm, RiskForm
from .models import LossEvent, Risk, RiskAction


@require_perm("risk.view", "risk.manage")
def register(request):
    qs = Risk.objects.select_related("owner")
    category, status = request.GET.get("category", ""), request.GET.get("status", "open")
    if category:
        qs = qs.filter(category=category)
    if status == "open":
        qs = qs.exclude(status=Risk.Status.CLOSED)
    elif status:
        qs = qs.filter(status=status)
    risks = list(qs)
    live = [r for r in risks if r.status != Risk.Status.CLOSED]
    return render(request, "risk/register.html", {
        "risks": risks, "heat": services.heat_map(live), "kris": services.key_risk_indicators(),
        "category": category, "status": status, "categories": Risk.Category.choices, "statuses": Risk.Status.choices,
        "events": LossEvent.objects.select_related("reported_by", "risk")[:20],
        "overdue": RiskAction.objects.filter(status=RiskAction.Status.OPEN, due_date__lt=timezone.localdate())
        .select_related("risk", "owner"),
        "review_due": [r for r in live if r.next_review <= timezone.localdate()],
        "can_manage": has_perm(request.user, "risk.manage"), "appetite": services.settings.RISK_APPETITE_SCORE,
        "above": sum(1 for r in live if r.above_appetite and r.status != Risk.Status.ACCEPTED)})


@require_perm("risk.manage")
def new(request):
    form = RiskForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            risk = services.create(user=request.user, data=form.cleaned_data, request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"Risk {risk.reference} added.")
            return redirect("risk:detail", reference=risk.reference)
    return render(request, "risk/new.html", {"form": form})


def _may_see(user, risk) -> bool:
    """The register is for risk, management and audit; an action owner may open the risk to finish the action."""
    return has_perm(user, "risk.view") or has_perm(user, "risk.manage") or risk.actions.filter(owner=user).exists()


@require_perm("risk.view", "risk.manage", "risk.report_event")
def detail(request, reference):
    risk = get_object_or_404(Risk.objects.select_related("owner", "created_by"), reference=reference)
    if not _may_see(request.user, risk):
        return render(request, "portal/forbidden.html", status=403)
    can_manage = has_perm(request.user, "risk.manage")
    return render(request, "risk/detail.html", {
        "risk": risk, "can_manage": can_manage,
        "reassess_form": ReassessForm(initial={**{f: getattr(risk, f) for f in services.SCORE_FIELDS},
                                               "controls": risk.controls, "next_review": risk.next_review}),
        "action_form": ActionForm(), "assessments": risk.assessments.select_related("assessed_by"),
        "actions": risk.actions.select_related("owner"), "events": risk.events.all()})


@require_POST
@require_perm("risk.manage", "risk.view", "risk.report_event")
def act(request, reference):
    risk = get_object_or_404(Risk, reference=reference)
    if not _may_see(request.user, risk):
        return render(request, "portal/forbidden.html", status=403)
    what = request.POST.get("action")
    manage = has_perm(request.user, "risk.manage")
    try:
        if what == "complete_action":
            a = get_object_or_404(RiskAction, pk=request.POST.get("action_id"), risk=risk)
            services.complete_action(a, user=request.user, note=request.POST.get("note", ""),
                                     cancel=request.POST.get("cancel") == "1", request=request)
            messages.success(request, "Action updated.")
        elif not manage:
            return render(request, "portal/forbidden.html", status=403)
        elif what == "reassess":
            f = ReassessForm(request.POST)
            if not f.is_valid():
                raise services.RiskError("Fill in every score, the controls, the review date and the reason.")
            d = f.cleaned_data
            services.reassess(risk, user=request.user, scores={k: d[k] for k in services.SCORE_FIELDS},
                              controls=d["controls"], next_review=d["next_review"], note=d["note"], request=request)
            messages.success(request, "Risk re-scored.")
        elif what == "add_action":
            f = ActionForm(request.POST)
            if not f.is_valid():
                raise services.RiskError("Give the action, its owner and the due date.")
            services.add_action(risk, user=request.user, request=request, **f.cleaned_data)
            messages.success(request, "Action added.")
        elif what == "accept":
            risk = services.request_acceptance(risk, user=request.user, reason=request.POST.get("reason", ""),
                                               request=request)
            messages.success(request, "Risk accepted." if risk.status == Risk.Status.ACCEPTED else
                             f"Above appetite: sent to the CEO for approval ({risk.approval_reference}).")
        elif what == "close":
            services.close(risk, user=request.user, reason=request.POST.get("reason", ""), request=request)
            messages.success(request, "Risk closed.")
    except BankingError as exc:
        messages.error(request, str(exc.detail))
    return redirect("risk:detail", reference=risk.reference)


@require_perm("risk.report_event")
def event_new(request):
    form = EventForm(request.POST or None, initial={"occurred_on": timezone.localdate(),
                                                    "discovered_on": timezone.localdate(), "currency": "BIF"})
    if request.method == "POST" and form.is_valid():
        try:
            e = services.report_event(user=request.user, data=form.cleaned_data, request=request)
        except BankingError as exc:
            form.add_error(None, str(exc.detail))
        else:
            messages.success(request, f"Loss event {e.reference} reported to the risk team.")
            return redirect("risk:event", reference=e.reference)
    return render(request, "risk/event_new.html", {"form": form, "my_actions": RiskAction.objects.filter(
        owner=request.user, status=RiskAction.Status.OPEN).select_related("risk")})


@require_perm("risk.report_event", "risk.view", "risk.manage")
def event(request, reference):
    e = get_object_or_404(LossEvent.objects.select_related("reported_by", "reviewed_by", "risk"), reference=reference)
    if not (has_perm(request.user, "risk.view") or e.reported_by_id == request.user.pk):
        return render(request, "portal/forbidden.html", status=403)
    can_review = has_perm(request.user, "risk.manage") and e.status != LossEvent.Status.CLOSED
    if request.method == "POST":
        if not can_review:
            return render(request, "portal/forbidden.html", status=403)
        risk = Risk.objects.filter(reference=request.POST.get("risk")).first()
        try:
            services.review_event(e, user=request.user, risk=risk, root_cause=request.POST.get("root_cause", ""),
                                  close_it=request.POST.get("close") == "1", request=request)
        except BankingError as exc:
            messages.error(request, str(exc.detail))
        else:
            messages.success(request, "Event reviewed.")
        return redirect("risk:event", reference=e.reference)
    return render(request, "risk/event.html", {"e": e, "can_review": can_review,
                                               "risks": Risk.objects.exclude(status=Risk.Status.CLOSED)})
