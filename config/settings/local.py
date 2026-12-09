"""Settings for a single server or a developer machine.

Nothing here is machine-specific any more: hosts, debug and secrets come from `.envs/.env.local`
(never committed), so `git pull` never overwrites a server's configuration.
"""

import os

from .base import *  # noqa: F401,F403
from .base import env_bool, env_list

DEBUG = env_bool("DEBUG", True)
# The server's own addresses are always allowed; ALLOWED_HOSTS in .env.local adds more (e.g. a domain name).
_DEFAULT_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver", "196.2.8.132", "core.marovgroup.com"]
ALLOWED_HOSTS = list(dict.fromkeys(_DEFAULT_HOSTS + env_list("ALLOWED_HOSTS", "")))
_DEFAULT_CSRF_ORIGINS = [
    "https://core.marovgroup.com",
    "http://core.marovgroup.com",
    "https://196.2.8.132",
    "http://196.2.8.132",
]
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(_DEFAULT_CSRF_ORIGINS + env_list("CSRF_TRUSTED_ORIGINS", "")))
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", not DEBUG)
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)

if not DEBUG and os.getenv("SECRET_KEY", "").startswith("insecure-"):
    raise RuntimeError("Set a real SECRET_KEY in .envs/.env.local before running with DEBUG=False.")
