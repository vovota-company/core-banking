"""Staff multi-factor authentication: time-based one-time codes (TOTP, RFC 6238) from an authenticator app
(Google Authenticator, Microsoft Authenticator, FreeOTP, ...), plus one-time recovery codes.

* The secret is stored encrypted (Fernet, key derived from MFA_ENCRYPTION_KEY or SECRET_KEY).
* A code is accepted once only (the last used time step is stored), with one step of clock drift either way.
* Recovery codes are stored as hashes and are spent on use.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from io import BytesIO
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password

STEP = 30
DIGITS = 6
DRIFT = 1
RECOVERY_CODES = 8


def _fernet() -> Fernet:
    material = getattr(settings, "MFA_ENCRYPTION_KEY", "") or settings.SECRET_KEY
    key = hashlib.sha256(("marov-staff-mfa:" + material).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ValueError("The MFA secret cannot be read (the encryption key changed). Reset this user's MFA.")


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((now if now is not None else time.time()) // STEP)


def verify(secret: str, code: str, *, last_step: int | None = None, now: float | None = None) -> int | None:
    """The time step the code belongs to, or None. A step at or before `last_step` is refused (no replay)."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step = current_step(now)
    for candidate in range(step - DRIFT, step + DRIFT + 1):
        if last_step is not None and candidate <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, candidate), code):
            return candidate
    return None


def provisioning_uri(secret: str, account: str) -> str:
    issuer = getattr(settings, "BANK_NAME", "Marov Bank")
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")


def qr_svg(uri: str) -> str:
    import segno

    out = BytesIO()
    segno.make(uri, error="m").save(out, kind="svg", scale=5, border=2, xmldecl=False, svgns=True)
    return out.getvalue().decode()


def new_recovery_codes() -> list[str]:
    return [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}".upper()
            for _ in range(RECOVERY_CODES)]


def hash_code(code: str) -> str:
    return make_password(code.strip().upper())


def check_code(code: str, hashed: str) -> bool:
    return check_password(code.strip().upper(), hashed)
