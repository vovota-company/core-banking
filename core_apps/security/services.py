from .models import SuspiciousActivity


def record_activity(activity_type, *, user=None, ip_address=None, details=None) -> SuspiciousActivity:
    return SuspiciousActivity.objects.create(
        activity_type=activity_type,
        user=user if getattr(user, "pk", None) else None,
        ip_address=ip_address or None,
        details=details or {},
    )
