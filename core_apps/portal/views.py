import csv
import secrets
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash, views as auth_views
from django.contrib.auth.forms import PasswordChangeForm
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core_apps.users.models import User

from .audit import audit
from .forms import AuditFilterForm, RoleChangeForm, StaffLoginForm, StaffUserForm
from .menu import APPROVER_PERMS, MENU
from .models import AuditEvent
from .rbac import (PERMISSIONS, PRIVILEGED_ROLES, ROLE_PERMISSIONS, STAFF_ROLES, has_any, has_perm,
                   is_staff_member, require_perm, staff_required)


# ------------------------------------------------------------------------- auth
class StaffLoginView(auth_views.LoginView):
    template_name = "portal/login.html"
    authentication_form = StaffLoginForm
    redirect_authenticated_user = False

    def dispatch(self, request, *args, **kwargs):
        if is_staff_member(request.user):
            return redirect("portal:dashboard")
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return self.get_redirect_url() or reverse("portal:dashboard")


class StaffLogoutView(auth_views.LogoutView):
    next_page = "portal:login"  # POST only (CSRF-protected)


@staff_required
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        user.must_change_password = False
        user.save(update_fields=["must_change_password", "updated_at"])
        update_session_auth_hash(request, user)
        audit(request, "password_changed", object_type="user", object_id=str(user.pk))
        messages.success(request, "Password changed.")
        return redirect("portal:dashboard")
    return render(request, "portal/password_change.html", {"form": form})


# -------------------------------------------------------------------- dashboard
@staff_required
def dashboard(request):
    from core_apps.aml.models import AMLAlert
    from core_apps.approvals.models import ApprovalRequest
    from core_apps.approvals.services import pending_for
    from core_apps.customers.models import KYCCase
    from core_apps.ledger.services import subledger_reconciliation
    from core_apps.teller.models import TillSession
    from core_apps.teller.till import get_open_session
    from core_apps.transactions.models import Transaction

    user = request.user
    widgets = []
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)

    if has_any(user, *APPROVER_PERMS):
        widgets.append({"icon": "inbox", "title": "Waiting for your approval", "value": pending_for(user).count(),
                        "url": reverse("approvals:inbox"), "label": "Open inbox"})
    mine = ApprovalRequest.objects.filter(maker=user, status="pending").count()
    widgets.append({"icon": "clipboard", "title": "My requests pending", "value": mine,
                    "url": reverse("approvals:mine"), "label": "View"})
    if has_perm(user, "teller.session"):
        session = get_open_session(user)
        widgets.append({"icon": "landmark", "title": "My till", "value": "Open" if session else "Closed",
                        "url": reverse("teller:till"), "label": "Manage till"})
    if has_perm(user, "kyc.review"):
        n = KYCCase.objects.filter(status="pending_review").exclude(captured_by=user).count()
        widgets.append({"icon": "shield-check", "title": "KYC awaiting review", "value": n,
                        "url": reverse("customers:kyc_queue"), "label": "Open queue"})
    if has_perm(user, "kyc.approve"):
        n = KYCCase.objects.filter(status="pending_approval").exclude(
            Q(captured_by=user) | Q(reviewed_by=user)).count()
        widgets.append({"icon": "shield-check", "title": "KYC awaiting your decision", "value": n,
                        "url": reverse("customers:kyc_queue"), "label": "Open queue"})
    if has_perm(user, "aml.view"):
        qs = AMLAlert.objects.exclude(status__in=["closed", "reported"])
        if has_perm(user, "aml.investigate") and not has_perm(user, "aml.decide"):
            qs = qs.filter(Q(assigned_to=user) | Q(assigned_to__isnull=True, status="new"))
        widgets.append({"icon": "alert", "title": "Open AML alerts", "value": qs.count(),
                        "url": reverse("aml:list"), "label": "Open alerts"})
    if has_perm(user, "gl.view"):
        recon = subledger_reconciliation()
        ok = all(r["ok"] for r in recon)
        widgets.append({"icon": "scale", "title": "Sub-ledger vs GL", "value": "Reconciled" if ok else "DIFFERENCE",
                        "url": reverse("ledger:trial_balance"), "label": "Trial balance", "bad": not ok})
    if has_perm(user, "reports.operational"):
        qs = Transaction.objects.filter(created_at__gte=today, status="completed")
        by = qs.values("channel").annotate(n=Count("id"), total=Sum("amount"))
        widgets.append({"icon": "activity", "title": "Transactions today", "value": sum(r["n"] for r in by),
                        "url": "", "label": ""})
        if has_perm(user, "teller.tills_review"):
            n = sum(1 for t in TillSession.objects.filter(status="closed").order_by("-closed_at")[:200] if t.has_variance)
            widgets.append({"icon": "banknote", "title": "Till sessions with variance", "value": n,
                            "url": reverse("teller:till_review") + "?variance=1", "label": "Review", "bad": n > 0})
    if has_perm(user, "audit.view"):
        since = timezone.now() - timedelta(days=1)
        n = AuditEvent.objects.filter(created_at__gte=since, success=False).count()
        widgets.append({"icon": "eye", "title": "Failed / denied events (24h)", "value": n,
                        "url": reverse("portal:audit") + "?outcome=failed", "label": "Investigate", "bad": n > 0})

    actions = [(label, url_name, icon) for _, label, url_name, icon, perms in MENU
               if perms and has_any(user, *perms) and url_name not in
               ("portal:dashboard", "teller:search") and "approvals" not in url_name][:8]
    return render(request, "portal/dashboard.html", {
        "widgets": widgets, "actions": [(l, reverse(u), i) for l, u, i in actions]})


# ---------------------------------------------------------------- staff users
@require_perm("users.manage")
def users(request):
    qs = User.objects.exclude(role=User.Role.CUSTOMER).select_related("branch")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    if request.GET.get("role"):
        qs = qs.filter(role=request.GET["role"])
    return render(request, "portal/users.html", {
        "staff": qs.order_by("branch__code", "last_name"), "q": q, "roles": User.Role.choices[1:],
        "role": request.GET.get("role", "")})


@require_perm("users.manage")
def user_create(request):
    form = StaffUserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        temp = secrets.token_urlsafe(12) + "aA1"
        user = User(email=d["email"], first_name=d["first_name"], last_name=d["last_name"], role=d["role"],
                    branch=d["branch"], is_email_verified=True, must_change_password=True)
        user.set_password(temp)
        user.save()
        audit(request, "staff_created", object_type="user", object_id=str(user.pk), detail=f"{user.email} as {user.role}")
        return render(request, "portal/user_created.html", {"staff": user, "temp_password": temp})
    return render(request, "portal/user_form.html", {"form": form, "title": "New staff user"})


def _guard_target(request, target):
    if target.pk == request.user.pk:
        messages.error(request, "You cannot change your own account.")
        return False
    if target.role in PRIVILEGED_ROLES or target.role == User.Role.CUSTOMER:
        messages.error(request, "Privileged accounts are managed by IT security, not from this screen.")
        return False
    return True


@require_perm("users.manage")
def user_edit(request, pk):
    target = get_object_or_404(User.objects.exclude(role=User.Role.CUSTOMER), pk=pk)
    if not _guard_target(request, target):
        return redirect("portal:users")
    form = RoleChangeForm(request.POST or None, initial={"role": target.role, "branch": target.branch})
    if request.method == "POST" and form.is_valid():
        old = f"{target.role}@{target.branch}"
        target.role, target.branch = form.cleaned_data["role"], form.cleaned_data["branch"]
        target.save(update_fields=["role", "branch", "updated_at"])
        audit(request, "staff_role_changed", object_type="user", object_id=str(target.pk),
              detail=f"{target.email}: {old} -> {target.role}@{target.branch}")
        messages.success(request, "Role updated. It applies on the user's next request.")
        return redirect("portal:users")
    return render(request, "portal/user_form.html", {"form": form, "title": f"Change role: {target.email}"})


@require_POST
@require_perm("users.manage")
def user_toggle(request, pk):
    target = get_object_or_404(User.objects.exclude(role=User.Role.CUSTOMER), pk=pk)
    if _guard_target(request, target):
        target.is_active = not target.is_active
        target.save(update_fields=["is_active", "updated_at"])
        audit(request, "staff_suspended" if not target.is_active else "staff_reactivated",
              object_type="user", object_id=str(target.pk), detail=target.email)
        messages.success(request, f"{target.email} {'reactivated' if target.is_active else 'suspended'}.")
    return redirect("portal:users")


@require_POST
@require_perm("users.manage")
def user_reset(request, pk):
    target = get_object_or_404(User.objects.exclude(role=User.Role.CUSTOMER), pk=pk)
    if not _guard_target(request, target):
        return redirect("portal:users")
    temp = secrets.token_urlsafe(12) + "aA1"
    target.set_password(temp)
    target.must_change_password = True
    target.save(update_fields=["password", "must_change_password", "updated_at"])
    audit(request, "staff_password_reset", object_type="user", object_id=str(target.pk), detail=target.email)
    return render(request, "portal/user_created.html", {"staff": target, "temp_password": temp, "reset": True})


@require_perm("users.manage")
@require_POST
def user_mfa_reset(request, pk):
    """Lost phone: remove the enrolment so the user enrols a new authenticator at next sign-in."""
    from .models import StaffMFA

    target = get_object_or_404(User.objects.exclude(role=User.Role.CUSTOMER), pk=pk)
    if not _guard_target(request, target):
        return redirect("portal:users")
    deleted, _ = StaffMFA.objects.filter(user=target).delete()
    audit(request, "staff_mfa_reset", object_type="user", object_id=str(target.pk), detail=target.email)
    messages.success(request, f"MFA reset for {target.email}: they enrol a new authenticator app at next sign-in."
                     if deleted else f"{target.email} had no MFA enrolment.")
    return redirect("portal:users")


# -------------------------------------------------------------------- audit trail
def _audit_queryset(request):
    form = AuditFilterForm(request.GET or None)
    qs = AuditEvent.objects.all()
    if form.is_valid():
        d = form.cleaned_data
        if d["q"]:
            qs = qs.filter(Q(actor_email__icontains=d["q"]) | Q(reference__icontains=d["q"])
                           | Q(object_id__icontains=d["q"]) | Q(detail__icontains=d["q"]) | Q(ref__iexact=d["q"]))
        if d["action"]:
            qs = qs.filter(action=d["action"])
        if d["outcome"]:
            qs = qs.filter(success=d["outcome"] == "ok")
        if d["date_from"]:
            qs = qs.filter(created_at__date__gte=d["date_from"])
        if d["date_to"]:
            qs = qs.filter(created_at__date__lte=d["date_to"])
    return form, qs


@require_perm("audit.view")
def audit_trail(request):
    form, qs = _audit_queryset(request)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    actions = AuditEvent.objects.order_by().values_list("action", flat=True).distinct()
    return render(request, "portal/audit.html", {"form": form, "page": page, "querystring": params.urlencode(),
                                                 "actions": sorted(actions)})


@require_perm("audit.view")
def audit_verify(request):
    ok, count, bad = AuditEvent.verify_chain()
    audit(request, "audit_chain_verified", success=ok, detail=f"{count} events", failure_reason=f"Broken at {bad}" if bad else "")
    if ok:
        messages.success(request, f"Audit chain intact: {count} events verified.")
    else:
        messages.error(request, f"AUDIT CHAIN BROKEN at event {bad} (after {count} events checked). Escalate to Security.")
    return redirect("portal:audit")


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in {"=", "+", "-", "@"} else text


@require_perm("audit.export")
def audit_export(request):
    _, qs = _audit_queryset(request)
    audit(request, "export", object_type="audit", detail="csv")
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="audit-trail.csv"'
    w = csv.writer(response)
    w.writerow(["ref", "time_utc", "actor", "role", "action", "success", "failure_reason", "object_type",
                "object_id", "reference", "detail", "ip", "hash"])
    for e in qs.order_by("-id")[:20000]:
        w.writerow([_csv_safe(v) for v in (e.ref, e.created_at.isoformat(), e.actor_email, e.actor_role, e.action,
                                           e.success, e.failure_reason, e.object_type, e.object_id, e.reference,
                                           e.detail, e.ip_address, e.hash)])
    return response


# ------------------------------------------------------------------ access matrix
@require_perm("security.matrix")
def matrix(request):
    labels = dict(User.Role.choices)
    roles = [(r, labels[r]) for r in STAFF_ROLES]
    rows = [{"code": code, "label": label, "grants": [code in ROLE_PERMISSIONS.get(r, ()) for r, _ in roles]}
            for code, label in PERMISSIONS.items()]
    return render(request, "portal/matrix.html", {"roles": roles, "rows": rows})
