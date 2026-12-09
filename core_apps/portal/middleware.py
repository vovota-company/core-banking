from django.shortcuts import redirect


class ForcePasswordChangeMiddleware:
    """Staff with a temporary password may only change it (or log out) until they have done so."""

    ALLOWED = ("/staff/password/", "/staff/logout/", "/static/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (user.is_authenticated and getattr(user, "must_change_password", False)
                and request.path.startswith(("/staff/", "/teller/"))
                and not request.path.startswith(self.ALLOWED)):
            return redirect("portal:password_change")
        return self.get_response(request)


class StaffMFAMiddleware:
    """Signed-in staff (and Django admin users) must confirm a code from their authenticator app once per session
    before any staff page. Staff who have not enrolled yet are sent to enrolment first."""

    PROTECTED = ("/staff/", "/teller/", "/admin/")
    ALLOWED = ("/staff/mfa/", "/staff/logout/", "/staff/login/", "/static/", "/admin/logout/", "/admin/login/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings
        from django.urls import reverse
        from django.utils.http import urlencode

        from .rbac import is_staff_member

        user = request.user
        if (getattr(settings, "STAFF_MFA_REQUIRED", True) and user.is_authenticated
                and (is_staff_member(user) or user.is_superuser or user.is_staff)
                and request.path.startswith(self.PROTECTED) and not request.path.startswith(self.ALLOWED)
                and not request.session.get("mfa_ok")):
            return redirect(f"{reverse('portal:mfa')}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)
