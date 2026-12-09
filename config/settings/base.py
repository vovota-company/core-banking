"""Base settings shared by every environment. Database: SQLite."""

import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".envs" / ".env.local")


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


SECRET_KEY = os.getenv("SECRET_KEY", "insecure-dev-key-change-me-in-production-0123456789")
DEBUG = env_bool("DEBUG", True)
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]
THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "drf_spectacular",
    "corsheaders",
]
LOCAL_APPS = [
    "core_apps.common",
    "core_apps.users",
    "core_apps.accounts",
    "core_apps.transactions",
    "core_apps.cards",
    "core_apps.security",
    "core_apps.teller",
    "core_apps.portal",
    "core_apps.approvals",
    "core_apps.customers",
    "core_apps.aml",
    "core_apps.ledger",
    "core_apps.payments",
    "core_apps.vault",
    "core_apps.lending",
    "core_apps.treasury",
    "core_apps.eod",
    "core_apps.mandates",
    "core_apps.regreport",
    "core_apps.risk",
]
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core_apps.portal.middleware.StaffMFAMiddleware",
    "core_apps.portal.middleware.ForcePasswordChangeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core_apps.portal.context.portal_context",
            ],
        },
    },
]

# --- Database: SQLite -------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {
            # IMMEDIATE takes the write lock at BEGIN, so concurrent money
            # movements are serialised instead of failing mid-transaction.
            "transaction_mode": "IMMEDIATE",
            "timeout": 20,
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
        },
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# --- Auth -------------------------------------------------------------------
AUTH_USER_MODEL = "users.User"
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Staff portal sessions ---------------------------------------------------
LOGIN_URL = "/staff/login/"
SESSION_COOKIE_AGE = 30 * 60          # staff are signed out after 30 minutes of inactivity
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True

# CORS: web/mobile frontends on other addresses that may call the API (comma-separated, with http:// or https://).
CORS_ALLOWED_ORIGINS = env_list(
    "CORS_ALLOWED_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,https://core.marovgroup.com,http://core.marovgroup.com",
)
CORS_URLS_REGEX = r"^/api/.*$"
X_FRAME_OPTIONS = "DENY"

# --- i18n / static ----------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIME_ZONE", "Africa/Bujumbura")  # business dates, cut-offs, daily limits: local day
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# --- DRF --------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework_simplejwt.authentication.JWTAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "60/min",
        "user": "300/min",
        "auth": "20/min",
    },
    "EXCEPTION_HANDLER": "core_apps.common.exceptions.api_exception_handler",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Core Banking API",
    "DESCRIPTION": "Accounts, transactions, cards and authentication.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# --- Email ------------------------------------------------------------------
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "no-reply@corebanking.local")
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "25"))
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", False)
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")

# --- Banking rules ----------------------------------------------------------
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 15 * 60

MAX_OPEN_ACCOUNTS_PER_CUSTOMER = 5
CARD_PAN_HASH_KEY = os.getenv("CARD_PAN_HASH_KEY", "")  # defaults to SECRET_KEY; set separately in production
KYC_UPLOAD_MAX_BYTES = 5 * 1024 * 1024              # ID document / signature images
MAX_CARDS_PER_ACCOUNT = 3
DEFAULT_CARD_DAILY_LIMIT = Decimal("1000.00")
DAILY_OUTGOING_LIMIT = Decimal("10000.00")          # withdrawals + transfers per account per day
SUSPICIOUS_TRANSACTION_AMOUNT = Decimal("5000.00")  # flagged for review
# Approval thresholds (examples only: the Board-approved authority matrix takes precedence, FRS 15.2).
TELLER_WITHDRAWAL_APPROVAL_THRESHOLD = Decimal("3000.00")   # cash withdrawals at/above need a supervisor
TELLER_TRANSFER_APPROVAL_THRESHOLD = Decimal("5000.00")     # counter transfers at/above need a supervisor
KYC_REVIEW_YEARS = {"low": 3, "medium": 2, "high": 1}
VELOCITY_MAX_PER_MINUTE = 10                        # flagged for review

# ISO 20022 payments (pacs.008 over SWIFT). There is no live SWIFT connection: released messages are written
# to the outbox folder, from where the payments team loads them into the bank's SWIFT interface.
BANK_NAME = os.getenv("BANK_NAME", "Marov Bank")
BANK_BIC = os.getenv("BANK_BIC", "MAROBIBI").strip().upper()   # placeholder: set the BIC SWIFT assigned to the bank
BANK_COUNTRY = os.getenv("BANK_COUNTRY", "BI").strip().upper()
SWIFT_OUTBOX_DIR = Path(os.getenv("SWIFT_OUTBOX_DIR", str(BASE_DIR / "var" / "swift_outbox")))
SWIFT_FILE_FORMAT = os.getenv("SWIFT_FILE_FORMAT", "requestpayload")  # or "document" (no AppHdr, if the interface adds it)
SWIFT_SEND_ACCC = env_bool("SWIFT_SEND_ACCC", True)  # confirm credits back to the sending bank with pacs.002 ACCC
PACS008_UPLOAD_MAX_BYTES = 1024 * 1024
# Payments released after the cut-off (bank's local time) settle on the next business day.
SWIFT_CUTOFF_DEFAULT = os.getenv("SWIFT_CUTOFF_DEFAULT", "15:00")
SWIFT_CUTOFFS = {"USD": os.getenv("SWIFT_CUTOFF_USD", "16:00"), "EUR": os.getenv("SWIFT_CUTOFF_EUR", "14:00")}
BANK_HOLIDAYS = env_list("BANK_HOLIDAYS", "")          # YYYY-MM-DD, comma-separated: no settlement on these days
# Sanctions screening of payment parties: name similarity (0-1) that counts as a possible match.
SANCTIONS_MATCH_THRESHOLD = float(os.getenv("SANCTIONS_MATCH_THRESHOLD", "0.88"))
# Countries whose payments are always held for compliance review (FATF "call for action"; review regularly).
HIGH_RISK_COUNTRIES = env_list("HIGH_RISK_COUNTRIES", "KP,IR,MM")
PAYMENT_DUPLICATE_WINDOW_HOURS = 48

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}

# Staff multi-factor authentication (authenticator app codes, once per session). Keep True in production.
STAFF_MFA_REQUIRED = env_bool("STAFF_MFA_REQUIRED", True)
MFA_ENCRYPTION_KEY = os.environ.get("MFA_ENCRYPTION_KEY", "")  # defaults to a key derived from SECRET_KEY
MFA_MAX_FAILURES = 5

# Lending policy
LOAN_MAX_DTI = int(os.environ.get("LOAN_MAX_DTI", "40"))                 # % of monthly income for all repayments
LOAN_LARGE_AMOUNT = os.environ.get("LOAN_LARGE_AMOUNT", "50000")         # from this amount CEO / CFO approve
LOAN_WRITE_OFF_MIN_DPD = int(os.environ.get("LOAN_WRITE_OFF_MIN_DPD", "180"))

# FX and treasury. Rates are base-currency units per 1 unit of the currency.
BANK_BASE_CURRENCY = os.environ.get("BANK_BASE_CURRENCY", "BIF")
FX_APPROVAL_LIMIT = os.environ.get("FX_APPROVAL_LIMIT", "30000000")   # base equivalent; staff exchanges from here need approval
MOBILE_FX_LIMIT = os.environ.get("MOBILE_FX_LIMIT", "10000000")       # base equivalent per mobile exchange
FX_RATE_MAX_MOVE = os.environ.get("FX_RATE_MAX_MOVE", "5")             # % move allowed without approval
FX_POSITION_LIMITS = {k.strip().upper(): Decimal(v) for k, v in (
    p.split(":") for p in os.environ.get("FX_POSITION_LIMITS", "USD:500000,EUR:300000").split(",") if ":" in p)}

# End of day: yearly deposit interest by account type and currency, and withholding tax on it.
DEPOSIT_INTEREST_RATES = os.environ.get("DEPOSIT_INTEREST_RATES", "savings:BIF:4,savings:USD:1.5,savings:EUR:0.5")
DEPOSIT_INTEREST_WHT_PERCENT = os.environ.get("DEPOSIT_INTEREST_WHT_PERCENT", "0")

# Regulatory reporting. Defaults are placeholders: set them to the central bank's and the FIU's current rules.
def _num_map(raw):
    return {k.strip(): Decimal(v) for k, v in (p.split(":") for p in raw.split(",") if ":" in p)}


REG_PROVISION_RATES = _num_map(os.environ.get(
    "REG_PROVISION_RATES", "standard:1,watch:5,substandard:20,doubtful:50,loss:100"))   # % of outstanding by class
REG_RISK_WEIGHTS = _num_map(os.environ.get(                                            # % by GL asset; others 100
    "REG_RISK_WEIGHTS", "1010:0,1011:0,1020:20,1030:20,1600:100,1601:0"))
REG_MIN_CAR_PERCENT = Decimal(os.environ.get("REG_MIN_CAR_PERCENT", "12.5"))
REG_MIN_LIQUIDITY_PERCENT = Decimal(os.environ.get("REG_MIN_LIQUIDITY_PERCENT", "20"))
REG_LARGE_EXPOSURE_PERCENT = Decimal(os.environ.get("REG_LARGE_EXPOSURE_PERCENT", "10"))
REG_SINGLE_BORROWER_LIMIT_PERCENT = Decimal(os.environ.get("REG_SINGLE_BORROWER_LIMIT_PERCENT", "25"))
REG_FX_OPEN_POSITION_LIMIT_PERCENT = Decimal(os.environ.get("REG_FX_OPEN_POSITION_LIMIT_PERCENT", "20"))
REG_CASH_REPORT_THRESHOLD = Decimal(os.environ.get("REG_CASH_REPORT_THRESHOLD", "10000000"))  # base currency

# Risk register: residual score (likelihood x impact, 1-25) above which accepting a risk needs the CEO.
RISK_APPETITE_SCORE = int(os.environ.get("RISK_APPETITE_SCORE", "9"))
# Key risk indicators: (amber from, red from). NPL and FX usage in %.
RISK_KRI_THRESHOLDS = {
    "till_variances": (3, 10), "failed_logins": (20, 50), "access_denied": (10, 30), "stale_approvals": (5, 20),
    "aml_backlog": (1, 5), "npl_percent": (5, 10), "fx_limit_usage": (80, 100), "overdue_actions": (1, 5),
    "loss_events": (3, 10),
}
