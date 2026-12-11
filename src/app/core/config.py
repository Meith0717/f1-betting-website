"""
Centralized configuration — all environment variable access in one place.

Eliminates scattered os.environ.get() calls across the codebase.
Falls back to reading the project-root .env file for VAPID keys.
"""

import os
from typing import Optional, Tuple

_PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..")
# Runtime state (logs, .secret_key) lives in <src>/instance — NOT the repo-root
# instance/. In Docker the code sits at /app/src/app, so this resolves to
# /app/src/instance, which is exactly where docker-compose bind-mounts ./instance.
_INSTANCE_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "instance")


def _read_env_file() -> dict:
    """Read key=value pairs from the project-root .env file."""
    env_path = os.path.join(_PROJECT_ROOT, ".env")
    values = {}
    if not os.path.exists(env_path):
        return values
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    key, _, val = line.partition("=")
                    values[key.strip()] = val.strip()
    except Exception:
        pass
    return values


_ENV_FILE = _read_env_file()


def _get(key: str, default: Optional[str] = None) -> Optional[str]:
    """Get a config value from environment, falling back to .env file."""
    return os.environ.get(key) or _ENV_FILE.get(key) or default


# -- VAPID (Web Push) --------------------------------------------------------

def vapid_public_key() -> Optional[str]:
    return _get("VAPID_PUBLIC_KEY")


def vapid_private_key() -> Optional[str]:
    return _get("VAPID_PRIVATE_KEY")


def vapid_claim_email() -> str:
    return _get("VAPID_CLAIM_EMAIL", "mailto:f1betting@icloud.com")


def vapid_keys() -> Tuple[Optional[str], Optional[str], str]:
    """Return (public_key, private_key, claim_email)."""
    return vapid_public_key(), vapid_private_key(), vapid_claim_email()


# -- Flask ----------------------------------------------------------------

def secret_key() -> str:
    """Persistent Flask SECRET_KEY — env var, then a generated file in instance/."""
    key = _get("SECRET_KEY")
    if key:
        return key
    key_file = os.path.join(_INSTANCE_DIR, ".secret_key")
    if os.path.exists(key_file):
        with open(key_file) as f:
            key = f.read().strip()
        if key:
            return key
    import secrets
    key = secrets.token_hex(32)
    os.makedirs(os.path.dirname(key_file), exist_ok=True)
    with open(key_file, "w") as f:
        f.write(key)
    os.chmod(key_file, 0o600)
    return key


def public_base_url() -> Optional[str]:
    """Public base URL of the app (e.g. 'https://f1.example.com') for building
    absolute links (invite emails). Read from the PUBLIC_BASE_URL env var.
    Returns None if unset — callers then fall back to url_for(_external=True)."""
    url = _get("PUBLIC_BASE_URL")
    return url.rstrip("/") if url else None


# -- Timezone ---------------------------------------------------------------

def display_timezone() -> Optional[str]:
    """IANA timezone name used to display race times (e.g. 'Europe/Luxembourg').

    Read from the APP_TIMEZONE env var, then the project-root .env file.
    Returns None if unset — callers then fall back to auto-detection.
    """
    return _get("APP_TIMEZONE")


# -- Data storage ---------------------------------------------------------------

# <src>/app/data — in Docker this is /app/src/app/data, exactly where
# docker-compose bind-mounts ./data, so the SQLite file is backed up with it.
_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")


def data_dir() -> str:
    """Directory holding the SQLite database file. Env override: DATA_DIR."""
    return os.path.normpath(_get("DATA_DIR") or _DATA_DIR)


def database_path() -> str:
    """Path of the SQLite database. Env override: DATABASE_PATH."""
    return os.path.normpath(_get("DATABASE_PATH") or os.path.join(data_dir(), "app.db"))


# -- Push notification message templates --------------------------------------

_MESSAGES_FILE = os.path.join(os.path.dirname(__file__), "..", "notification_messages.json")


def notification_messages_path() -> str:
    """Path of the push-notification message templates JSON.
    Env override: NOTIFICATION_MESSAGES_PATH."""
    return os.path.normpath(_get("NOTIFICATION_MESSAGES_PATH") or _MESSAGES_FILE)


# -- Mail (SMTP) --------------------------------------------------------------

def mail_host() -> Optional[str]:
    return _get("MAIL_HOST")


def mail_port() -> Optional[str]:
    return _get("MAIL_PORT")


def mail_user() -> Optional[str]:
    return _get("MAIL_USER")


def mail_password() -> Optional[str]:
    return _get("MAIL_PASSWORD")


def mail_from() -> Optional[str]:
    return _get("MAIL_FROM")


def mail_use_tls() -> bool:
    return (_get("MAIL_USE_TLS", "true") or "true").lower() in ("1", "true", "yes")

