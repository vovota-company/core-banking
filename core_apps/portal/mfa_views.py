"""Staff MFA screens: enrol an authenticator app, confirm a code at sign-in, manage recovery codes."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import mfa
from .audit import audit
from .models import StaffMFA
from .rbac import is_staff_member


def _login_url():
    return reverse("portal:login")


def _eligible(user) -> bool:
    return user.is_authenticated and (is_staff_member(user) or user.is_superuser or user.is_staff)


def _next(request) -> str:
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                  require_https=request.is_secure()):
        return target
    return reverse("portal:dashboard") if is_staff_member(request.user) else "/admin/"


def _passed(request, enrolment: StaffMFA):
    request.session.cycle_key()
    request.session["mfa_ok"] = True
    request.session.pop("mfa_failures", None)


def _failed(request, reason: str):
    failures = request.session.get("mfa_failures", 0) + 1
    request.session["mfa_failures"] = failures
    audit(request, "mfa_failed", success=False, object_type="user", object_id=str(request.user.pk),
          failure_reason=f"{reason} (attempt {failures})")
    if failures >= settings.MFA_MAX_FAILURES:
        audit(request, "mfa_locked_out", success=False, object_type="user", object_id=str(request.user.pk),
              failure_reason=f"{failures} wrong codes: signed out")
        logout(request)
        messages.error(request, "Too many wrong codes. You have been signed out; sign in again.")
        return redirect(_login_url())
    messages.error(request, f"That code is not valid. {settings.MFA_MAX_FAILURES - failures} attempt(s) left.")
    return None


@login_required(login_url="portal:login")
def verify(request):
    """Second step of sign-in."""
    if not _eligible(request.user):
        return render(request, "portal/forbidden.html", status=403)
    enrolment = StaffMFA.objects.filter(user=request.user, confirmed_at__isnull=False).first()
    if enrolment is None:
        return redirect(f"{reverse('portal:mfa_setup')}?next={_next(request)}")
    if request.session.get("mfa_ok"):
        return redirect(_next(request))
    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        with transaction.atomic():
            enrolment = StaffMFA.objects.select_for_update().get(pk=enrolment.pk)
            step = mfa.verify(mfa.decrypt(enrolment.secret_encrypted), code, last_step=enrolment.last_step)
            used_recovery = False
            if step is None and "-" in code:
                for hashed in list(enrolment.recovery_codes):
                    if mfa.check_code(code, hashed):
                        enrolment.recovery_codes.remove(hashed)
                        used_recovery = True
                        break
            if step is not None or used_recovery:
                if step is not None:
                    enrolment.last_step = step
                enrolment.last_used_at = timezone.now()
                enrolment.save()
        if step is not None or used_recovery:
            _passed(request, enrolment)
            audit(request, "mfa_recovery_code_used" if used_recovery else "mfa_verified", object_type="user",
                  object_id=str(request.user.pk),
                  detail=f"{len(enrolment.recovery_codes)} recovery codes left" if used_recovery else "")
            if used_recovery:
                messages.warning(request, f"Recovery code used: {len(enrolment.recovery_codes)} left. "
                                          "Make new ones under Security if you are running low.")
            return redirect(_next(request))
        response = _failed(request, "wrong code")
        if response:
            return response
    return render(request, "portal/mfa/verify.html", {"next": _next(request)})


@login_required(login_url="portal:login")
def setup(request):
    """Enrol an authenticator app. Only possible while the user has no active enrolment."""
    if not _eligible(request.user):
        return render(request, "portal/forbidden.html", status=403)
    if StaffMFA.objects.filter(user=request.user, confirmed_at__isnull=False).exists():
        return redirect(f"{reverse('portal:mfa')}?next={_next(request)}")
    enrolment, _ = StaffMFA.objects.get_or_create(user=request.user,
                                                  defaults={"secret_encrypted": mfa.encrypt(mfa.new_secret())})
    secret = mfa.decrypt(enrolment.secret_encrypted)
    if request.method == "POST":
        step = mfa.verify(secret, request.POST.get("code", ""))
        if step is not None:
            codes = mfa.new_recovery_codes()
            enrolment.confirmed_at = timezone.now()
            enrolment.last_step = step
            enrolment.last_used_at = enrolment.confirmed_at
            enrolment.recovery_codes = [mfa.hash_code(c) for c in codes]
            enrolment.save()
            _passed(request, enrolment)
            audit(request, "mfa_enrolled", object_type="user", object_id=str(request.user.pk))
            return render(request, "portal/mfa/recovery_codes.html", {"codes": codes, "next": _next(request)})
        response = _failed(request, "wrong code during enrolment")
        if response:
            return response
    uri = mfa.provisioning_uri(secret, request.user.email)
    grouped = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
    return render(request, "portal/mfa/setup.html", {"qr": mfa.qr_svg(uri), "secret": grouped, "next": _next(request)})


@login_required(login_url="portal:login")
def manage(request):
    if not _eligible(request.user):
        return render(request, "portal/forbidden.html", status=403)
    enrolment = StaffMFA.objects.filter(user=request.user, confirmed_at__isnull=False).first()
    if enrolment is None:
        return redirect("portal:mfa_setup")
    return render(request, "portal/mfa/manage.html", {"enrolment": enrolment,
                                                      "left": len(enrolment.recovery_codes)})


@login_required(login_url="portal:login")
@require_POST
def regenerate(request):
    enrolment = StaffMFA.objects.filter(user=request.user, confirmed_at__isnull=False).first()
    if enrolment is None or not request.session.get("mfa_ok"):
        return redirect("portal:mfa")
    step = mfa.verify(mfa.decrypt(enrolment.secret_encrypted), request.POST.get("code", ""),
                      last_step=enrolment.last_step)
    if step is None:
        messages.error(request, "Enter a current code from your authenticator app to make new recovery codes.")
        return redirect("portal:mfa_manage")
    codes = mfa.new_recovery_codes()
    enrolment.recovery_codes = [mfa.hash_code(c) for c in codes]
    enrolment.last_step = step
    enrolment.save()
    audit(request, "mfa_recovery_codes_renewed", object_type="user", object_id=str(request.user.pk))
    return render(request, "portal/mfa/recovery_codes.html", {"codes": codes, "next": reverse("portal:dashboard")})
