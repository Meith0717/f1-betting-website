"""
Invite service — signed, expiring, single-use invite tokens.

Tokens are self-contained (itsdangerous, signed with SECRET_KEY) and
additionally tracked by hash in the SQLite 'invites' store so each link works once.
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

INVITE_SALT = "f1betting-invite-v1"
INVITE_MAX_AGE = 24 * 3600  # 24 hours


class InviteService:
    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("invites", default={"invites": {}})

    @staticmethod
    def _serializer() -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(config.secret_key())

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create(self, email: str = "") -> str:
        """Create a new single-use invite token, optionally bound to an email."""
        payload = {
            "purpose": "invite",
            "email": email or "",
            "created_at": timezone_utils.now_iso(),
        }
        token = self._serializer().dumps(payload, salt=INVITE_SALT)
        with store_lock():
            data = self._store.load()
            data["invites"][self._hash(token)] = {
                "email": email or "",
                "created_at": payload["created_at"],
                "used": False,
            }
            self._prune(data["invites"])
            self._store.save(data)
        logger.info("Invite created (email=%s)", email or "-")
        return token

    def _prune(self, invites: Dict[str, Dict]) -> None:
        """Drop entries older than the token lifetime — their signatures are
        expired anyway, so they can never validate again (used or not)."""
        cutoff = timezone_utils.utc_now() - timedelta(seconds=INVITE_MAX_AGE)
        for h, entry in list(invites.items()):
            try:
                created = datetime.fromisoformat(entry.get("created_at", ""))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=cutoff.tzinfo)
                stale = created < cutoff
            except (ValueError, TypeError):
                stale = True
            if stale:
                del invites[h]

    def validate(self, token: str) -> Optional[Dict]:
        """Return the payload if the token is valid and unused, else None."""
        if not token:
            return None
        try:
            payload = self._serializer().loads(token, salt=INVITE_SALT, max_age=INVITE_MAX_AGE)
        except Exception:
            return None
        if not isinstance(payload, dict) or payload.get("purpose") != "invite":
            return None
        entry = self._store.load()["invites"].get(self._hash(token))
        if entry is None or entry.get("used"):
            return None
        return payload

    def consume(self, token: str) -> None:
        """Mark a token as used (call after successful registration)."""
        with store_lock():
            data = self._store.load()
            entry = data["invites"].get(self._hash(token))
            if entry is not None:
                entry["used"] = True
                entry["used_at"] = timezone_utils.now_iso()
                self._store.save(data)

    def list_invites(self) -> Dict[str, Dict]:
        """All tracked invites: {token_hash: entry}. Newest first."""
        with store_lock():
            invites = self._store.load().get("invites", {})
        def created(entry):
            try:
                return datetime.fromisoformat(entry.get("created_at", ""))
            except (ValueError, TypeError):
                return datetime.min.replace(tzinfo=timezone_utils.utc_now().tzinfo)
        return dict(sorted(invites.items(), key=lambda kv: created(kv[1]), reverse=True))

    def delete_by_hash(self, token_hash: str) -> bool:
        """Manually delete a tracked invite by its hash (admin invite management)."""
        if not token_hash:
            return False
        with store_lock():
            data = self._store.load()
            if token_hash in data["invites"]:
                del data["invites"][token_hash]
                self._store.save(data)
                logger.info("Invite deleted manually (hash=%s…)", token_hash[:8])
                return True
        return False


invite_service = InviteService()
