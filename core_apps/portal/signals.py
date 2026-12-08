from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .audit import audit
from .rbac import is_staff_member


def _in_portal(request) -> bool:
    return request is not None and request.path.startswith(("/staff/", "/teller/"))


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    if _in_portal(request) and is_staff_member(user):
        audit(request, "login", actor=user)


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if _in_portal(request) and user is not None and is_staff_member(user):
        audit(request, "logout", actor=user)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    if _in_portal(request):
        audit(request, "login_failed", actor=None, success=False,
              actor_email=str(credentials.get("username") or credentials.get("email") or "")[:254],
              failure_reason="Invalid credentials")
