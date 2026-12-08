from core_apps.common.utils import get_client_ip

from .models import AuditEvent

_AUTO = object()


def audit(request, action, *, actor=_AUTO, success=True, **fields) -> AuditEvent:
    """Write one audit event. `actor` defaults to the signed-in user of `request`."""
    if actor is _AUTO:
        user = getattr(request, "user", None)
        actor = user if user is not None and user.is_authenticated else None
    email = fields.pop("actor_email", "") or (actor.email if actor else "")
    for key in ("detail", "failure_reason", "reference"):
        if key in fields:
            fields[key] = str(fields[key])[:255 if key != "reference" else 40]
    return AuditEvent.objects.create(
        actor=actor, actor_email=email[:254], actor_role=(actor.role if actor else ""),
        action=action, success=success, ip_address=get_client_ip(request) if request is not None else None,
        **fields,
    )
