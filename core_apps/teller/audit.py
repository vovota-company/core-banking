from core_apps.common.utils import get_client_ip

from .models import TellerAction

_AUTO = object()


def log_action(request, action, *, teller=_AUTO, success=True, **fields) -> TellerAction:
    """Write one audit row. `teller` defaults to the logged-in request user."""
    if teller is _AUTO:
        user = getattr(request, "user", None)
        teller = user if user is not None and user.is_authenticated else None
    email = fields.pop("teller_email", "") or (teller.email if teller else "")
    return TellerAction.objects.create(
        teller=teller,
        teller_email=email,
        action=action,
        success=success,
        ip_address=get_client_ip(request),
        user_agent=(request.META.get("HTTP_USER_AGENT", "") if request is not None else "")[:255],
        **fields,
    )
