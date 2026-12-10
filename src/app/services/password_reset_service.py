"""
Password reset service — signed, expiring, single-use reset tokens.

Mirrors the invite service: tokens are self-contained (itsdangerous, signed
with SECRET_KEY) and tracked by hash in the SQLite 'password_resets' store so
each link works once. Reset links are valid for 1 hour.
"""

import hashlib
from datetime import datetime, timedelta
from typing import Dict, Optional

from itsdangerous import URLSafeTimedSerializer

from ..core import SqliteStore, config
from ..core.db import store_lock
from ..core.logger import get_logger
from ..timezone_utils import timezone_utils

logger = get_logger(__name__)

RESET_SALT = "f1betting-password-reset-v1"
RESET_MAX_AGE = 3600  # 1 hour


class PasswordResetService:
    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("password_resets", default={"resets": {}})

    @staticmethod
    def _serializer() -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(config.secret_key())

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create(self, username: str) -> str:
        """Create a single-use password reset token for a user."""
        payload = {
            "purpose": "password-reset",
            "username": username,
            "created_at": timezone_utils.now_iso(),
        }
        token = self._serializer().dumps(payload, salt=RESET_SALT)
        with store_lock():
            data = self._store.load()
            data["resets"][self._hash(token)] = {
                "username": username,
                "created_at": payload["created_at"],
                "used": False,
            }
            self._prune(data["resets"])
            self._store.save(data)
        logger.info("Password reset token created for %s", username)
        return token

    def _prune(self, resets: Dict[str, Dict]) -> None:
        """Drop entries older than the token lifetime — expired signatures can
        never validate again (used or not)."""
        cutoff = timezone_utils.utc_now() - timedelta(seconds=RESET_MAX_AGE)
        for h, entry in list(resets.items()):
            try:
                created = datetime.fromisoformat(entry.get("created_at", ""))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=cutoff.tzinfo)
                stale = created < cutoff
            except (ValueError, TypeError):
                stale = True
            if stale:
                del resets[h]

    def validate(self, token: str) -> Optional[Dict]:
        """Return the payload if the token is valid and unused, else None."""
        if not token:
            return None
        try:
            payload = self._serializer().loads(token, salt=RESET_SALT, max_age=RESET_MAX_AGE)
        except Exception:
            return None
        if not isinstance(payload, dict) or payload.get("purpose") != "password-reset":
            return None
        entry = self._store.load()["resets"].get(self._hash(token))
        if entry is None or entry.get("used"):
            return None
        return payload

    def consume(self, token: str) -> None:
        """Mark a token as used (call after the password was changed)."""
        with store_lock():
            data = self._store.load()
            entry = data["resets"].get(self._hash(token))
            if entry is not None:
                entry["used"] = True
                entry["used_at"] = timezone_utils.now_iso()
                self._store.save(data)

    def list_resets(self) -> Dict[str, Dict]:
        """All tracked reset tokens: {token_hash: entry}. Newest first."""
        with store_lock():
            resets = self._store.load().get("resets", {})
        def created(entry):
            try:
                return datetime.fromisoformat(entry.get("created_at", ""))
            except (ValueError, TypeError):
                return datetime.min.replace(tzinfo=timezone_utils.utc_now().tzinfo)
        return dict(sorted(resets.items(), key=lambda kv: created(kv[1]), reverse=True))

    def delete_by_hash(self, token_hash: str) -> bool:
        """Manually delete a tracked reset token by its hash (admin link management)."""
        if not token_hash:
            return False
        with store_lock():
            data = self._store.load()
            if token_hash in data["resets"]:
                del data["resets"][token_hash]
                self._store.save(data)
                logger.info("Password reset token deleted manually (hash=%s…)", token_hash[:8])
                return True
        return False


password_reset_service = PasswordResetService()
