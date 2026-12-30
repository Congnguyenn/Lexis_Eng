"""Who may reach the app, and whose collection a request works on.

Locally nothing is set and the app stays localhost-only. Hosted, the public
hostname is allowed and VOCAB_PASSWORD (HTTP Basic auth) is required; a public
host with a weak password refuses to start. Profiles are not accounts: they only
choose whose words a request touches, via a cookie (which <audio> and
EventSource send too, unlike custom headers).
"""
import base64
import hmac
import os
from urllib.parse import unquote

from fastapi import Request

from . import db as _db  # noqa: F401 - loads .env before the settings below are read

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}

PASSWORD = os.environ.get("VOCAB_PASSWORD", "")
PUBLIC_HOST = (
    os.environ.get("VOCAB_PUBLIC_HOST") or os.environ.get("RENDER_EXTERNAL_HOSTNAME") or ""
).strip().lower()

# RENDER is set on every Render service: demand a password there even if the
# hostname variable were missing.
if (PUBLIC_HOST or os.environ.get("RENDER")) and len(PASSWORD) < 12:
    raise SystemExit(
        "VOCAB_PASSWORD must be at least 12 characters when the app is public:\n"
        "  python -c \"import secrets; print(secrets.token_urlsafe(18))\""
    )

ALLOWED_HOSTS = LOCAL_HOSTS | ({PUBLIC_HOST} if PUBLIC_HOST else set())

PROFILES = [
    name.strip() for name in os.environ.get("VOCAB_PROFILES", "").split(",") if name.strip()
] or ["Me"]


# Handed out once the password is accepted, so a logged-in browser is never
# caught by the wrong-guess limit. Derived from the password: changing the
# password logs everyone out.
LOGIN_COOKIE = "lexis_auth"
LOGIN_TOKEN = hmac.new(PASSWORD.encode("utf-8"), b"lexis-login-v1", "sha256").hexdigest()


def login_ok(cookie: str) -> bool:
    return hmac.compare_digest(cookie.encode("utf-8"), LOGIN_TOKEN.encode("utf-8"))


def password_ok(header: str) -> bool:
    """Check an Authorization header against VOCAB_PASSWORD. Any username works."""
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True)
    except ValueError:  # binascii.Error is a ValueError
        return False
    # Constant-time, so response timing does not reveal how much of a guess matched.
    return hmac.compare_digest(decoded.partition(b":")[2], PASSWORD.encode("utf-8"))


def current_profile(request: Request) -> str:
    """FastAPI dependency: the stored profile key for this browser.

    The first profile is stored as "" (it owns the pre-profile collection), and
    anything unknown, including no cookie, falls back to it.
    """
    name = unquote(request.cookies.get("lexis_profile", ""))
    return name if name in PROFILES[1:] else ""
