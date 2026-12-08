from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core_apps.portal.audit import audit
from core_apps.portal.menu import APPROVER_PERMS
from core_apps.portal.rbac import has_any, require_perm, staff_required

from . import services
from .models import ApprovalRequest
from .registry import KINDS


@require_perm(*APPROVER_PERMS)
def inbox(request):
    return render(request, "approvals/inbox.html", {
        "items": services.pending_for(request.user)[:100], "kinds": KINDS,
    })


@staff_required
def mine(request):
    items = ApprovalRequest.objects.filter(maker=request.user).select_related("checker")[:100]
    return render(request, "approvals/mine.html", {"items": items, "kinds": KINDS})


@staff_required
def detail(request, reference):
    req = get_object_or_404(ApprovalRequest.objects.select_related("maker", "checker", "branch"), reference=reference)
    kind = KINDS.get(req.kind)
    allowed = req.maker_id == request.user.pk or has_any(request.user, kind.approve_perm if kind else "-",
                                                            "audit.view", "teller.journal_all")
    if not allowed:
        audit(request, "access_denied", success=False, object_type="approval", reference=req.reference,
              failure_reason="Not maker, approver or auditor")
        return render(request, "portal/forbidden.html", status=403)
    can, why = services.can_decide(request.user, req)
    return render(request, "approvals/detail.html", {"req": req, "kind": kind, "can_decide": can, "why": why})


@require_POST
@staff_required
def decide(request, reference):
    req = get_object_or_404(ApprovalRequest, reference=reference)
    approve = request.POST.get("decision") == "approve"
    try:
        done = services.decide(req.pk, request.user, approve=approve,
                               comment=request.POST.get("comment", ""), request=request)
    except services.ApprovalError as exc:
        messages.error(request, str(exc))
    else:
        if done.status == ApprovalRequest.Status.APPROVED:
            messages.success(request, f"Approved and executed. Result: {done.result_reference or 'done'}.")
        elif done.status == ApprovalRequest.Status.REJECTED:
            messages.info(request, "Request rejected.")
        else:
            messages.error(request, f"Approved, but execution failed and was rolled back: {done.failure_reason}")
    return redirect("approvals:detail", reference=reference)
