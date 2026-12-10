"""
Lightweight CSRF protection — session-bound token validated on every POST.

Token is generated per session (stored in the Flask session cookie) and
must be submitted either as a form field (HTML forms) or an
X-CSRF-Token header (fetch/JSON calls from JS).
"""

import hashlib
import hmac
import secrets

from flask import session

_CSRF_SESSION_KEY = "_csrf_token"


def generate_csrf_token() -> str:
    """Return the session's CSRF token, creating one if needed."""
    token = session.get(_CSRF_SESSION_KEY)
    if token is None:
        token = secrets.token_hex(32)
        session[_CSRF_SESSION_KEY] = token
    return token


def validate_csrf(submitted: str = None) -> bool:
    """Constant-time comparison of the submitted token against the session token."""
    expected = session.get(_CSRF_SESSION_KEY)
    if not expected or not submitted:
        return False
    return hmac.compare_digest(
        hashlib.sha256(expected.encode()).hexdigest(),
        hashlib.sha256(submitted.encode()).hexdigest(),
    )
