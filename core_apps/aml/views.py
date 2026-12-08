from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.portal.audit import audit
from core_apps.portal.rbac import has_perm, require_perm

from . import services
from .models import AMLAlert

S = AMLAlert.Status


@require_perm("aml.view")
def alert_list(request):
    user = request.user
    services.sync_alerts()
    qs = AMLAlert.objects.select_related("customer", "assigned_to")
    if has_perm(user, "aml.investigate") and not has_perm(user, "aml.decide"):
        qs = qs.filter(Q(assigned_to=user) | Q(assigned_to__isnull=True, status=S.NEW))
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)
    return render(request, "aml/list.html", {"alerts": qs[:200], "status": status, "statuses": S.choices})


@require_perm("aml.view")
def alert_detail(request, reference):
    alert = get_object_or_404(AMLAlert.objects.select_related("customer", "assigned_to", "decided_by"),
                              reference=reference)
    if not services.can_open(request.user, alert):
        audit(request, "access_denied", success=False, object_type="aml", reference=alert.reference,
              failure_reason="Alert not assigned to user")
        return render(request, "portal/forbidden.html", status=403)
    audit(request, "aml_view", object_type="aml", object_id=str(alert.pk), reference=alert.reference)
    user, mine = request.user, alert.assigned_to_id == request.user.pk
    investigate = has_perm(user, "aml.investigate")
    return render(request, "aml/detail.html", {
        "alert": alert, "notes": alert.notes.select_related("author"),
        "can_assign": investigate and alert.status in (S.NEW, S.UNDER_REVIEW) and alert.assigned_to_id in (None, user.pk) and not mine,
        "can_work": investigate and mine and alert.status == S.UNDER_REVIEW,
        "can_decide": has_perm(user, "aml.decide") and alert.status == S.ESCALATED and not mine,
    })


def _act(request, reference, fn, ok_msg, **kw):
    alert = get_object_or_404(AMLAlert, reference=reference)
    if not services.can_open(request.user, alert):
        return render(request, "portal/forbidden.html", status=403)
    try:
        fn(alert, request.user, request=request, **kw)
    except services.AMLError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ok_msg)
    return redirect("aml:detail", reference=reference)


@require_POST
@require_perm("aml.investigate")
def assign(request, reference):
    return _act(request, reference, services.assign_to_me, "Alert assigned to you.")


@require_POST
@require_perm("aml.investigate")
def note(request, reference):
    return _act(request, reference, services.add_note, "Note added.", text=request.POST.get("text", ""))


@require_POST
@require_perm("aml.investigate")
def escalate(request, reference):
    return _act(request, reference, services.escalate, "Escalated to the MLRO.", text=request.POST.get("text", ""))


@require_POST
@require_perm("aml.investigate")
def close(request, reference):
    return _act(request, reference, services.close_alert, "Alert closed.", rationale=request.POST.get("text", ""))


@require_POST
@require_perm("aml.decide")
def decide(request, reference):
    report = request.POST.get("decision") == "report"
    return _act(request, reference, services.mlro_decide, "Decision recorded.", report=report,
                rationale=request.POST.get("text", ""))
