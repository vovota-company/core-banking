from django.conf import settings

from .menu import APPROVER_PERMS, build_menu
from .rbac import has_any, is_staff_member, user_perms


def portal_context(request):
    user = getattr(request, "user", None)
    if not is_staff_member(user) or not request.path.startswith(("/staff/", "/teller/")):
        return {}
    if getattr(settings, "STAFF_MFA_REQUIRED", True) and not request.session.get("mfa_ok"):
        return {}  # second sign-in step not done yet: no navigation
    pending = 0
    if has_any(user, *APPROVER_PERMS):
        from core_apps.approvals.services import pending_for

        pending = pending_for(user).count()
    return {
        "menu": build_menu(user, request.path),
        "perms_set": user_perms(user),
        "pending_approvals": pending,
    }
