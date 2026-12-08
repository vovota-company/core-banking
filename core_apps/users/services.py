import hmac
import logging
import secrets
import string
from datetime import timedelta
from hashlib import sha256

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .models import OneTimePassword, User

logger = logging.getLogger(__name__)

PURPOSE_SUBJECTS = {
    OneTimePassword.Purpose.EMAIL_VERIFICATION: "Verify your email address",
    OneTimePassword.Purpose.PASSWORD_RESET: "Your password reset code",
}


def _hash_code(user: User, purpose: str, code: str) -> str:
    message = f"{user.pk}:{purpose}:{code}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, sha256).hexdigest()


def create_and_send_otp(user: User, purpose: str) -> str:
    """Invalidate older codes, create a fresh 6-digit OTP and email it."""
    OneTimePassword.objects.filter(user=user, purpose=purpose, is_used=False).update(is_used=True)
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    OneTimePassword.objects.create(
        user=user,
        purpose=purpose,
        code_hash=_hash_code(user, purpose, code),
        expires_at=timezone.now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
    )
    try:
        send_mail(
            subject=PURPOSE_SUBJECTS.get(purpose, "Your verification code"),
            message=(
                f"Hello {user.first_name},\n\nYour code is: {code}\n"
                f"It expires in {settings.OTP_TTL_MINUTES} minutes. "
                "If you did not request this, ignore this email."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
        )
    except Exception:  # never leak mail failures to the caller
        logger.exception("Failed to send OTP email to user %s", user.pk)
    return code


def verify_otp(user: User, purpose: str, code: str) -> bool:
    otp = (
        OneTimePassword.objects.filter(
            user=user, purpose=purpose, is_used=False, expires_at__gt=timezone.now()
        )
        .order_by("-created_at")
        .first()
    )
    if otp is None or otp.attempts >= settings.OTP_MAX_ATTEMPTS:
        return False
    otp.attempts += 1
    if hmac.compare_digest(otp.code_hash, _hash_code(user, purpose, code)):
        otp.is_used = True
        otp.save(update_fields=["attempts", "is_used", "updated_at"])
        return True
    otp.save(update_fields=["attempts", "updated_at"])
    return False
