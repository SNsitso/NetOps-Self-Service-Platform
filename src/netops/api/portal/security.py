"""Portal session, CSRF protection and security headers (ADR-0007).

The session cookie holds the person's API key: it is authenticated on every request with the
same port as the X-API-Key header, so a revoked key is locked out at once.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from starlette.responses import Response

from netops.application.identity import Principal, Role

# __Host-: the browser only accepts the cookie if it is Secure, has Path=/ and no Domain.
SESSION_COOKIE = "__Host-netops-session"
LOGIN_CSRF_COOKIE = "__Host-netops-login-csrf"
SESSION_MAX_AGE = 8 * 3600
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
_CSRF_LABEL = b"netops-portal-csrf-v1"

SECURITY_HEADERS = {
    # No inline script or style, no third-party origin, no framing (clickjacking).
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


@dataclass(frozen=True, slots=True)
class PortalSession:
    principal: Principal
    csrf: str

    @property
    def is_approver(self) -> bool:
        return self.principal.has(Role.APPROVER)

    @property
    def is_requester(self) -> bool:
        return self.principal.has(Role.REQUESTER)


def csrf_token(api_key: str) -> str:
    """Only someone who knows the key can compute it; it never needs to be stored."""
    return hmac.new(api_key.encode(), _CSRF_LABEL, hashlib.sha256).hexdigest()


def same_token(expected: str, given: str | None) -> bool:
    return given is not None and hmac.compare_digest(expected.encode(), given.encode())


def new_login_token() -> str:
    return secrets.token_urlsafe(32)


def _set(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="strict"
    )


def start_session(response: Response, api_key: str) -> None:
    _set(response, SESSION_COOKIE, api_key, SESSION_MAX_AGE)
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/", secure=True, samesite="strict")


def end_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def set_login_token(response: Response, token: str) -> None:
    _set(response, LOGIN_CSRF_COOKIE, token, 3600)
