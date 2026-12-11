"""
Unified link-token service — signed, expiring, single-use links (invites,
password resets) in ONE store.

All generated links live in the SQLite 'links' store as one document:
    {"links": {sha256(token): {"purpose": ..., ..., "created_at": ..., "used": bool}}}
The hash is the single-use tracking key; the payload's purpose decides which
endpoint may redeem the token. Per-purpose salt + max_age live on the
subclasses (InviteService / PasswordResetService); validation tries all known
salts so tokens issued before a salt change still verify.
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

# purpose -> (salt, max_age seconds); tried in order during validate()
PURPOSE_CONFIG: Dict[str, Dict] = {}


def register_purpose(purpose: str, salt: str, max_age: int) -> None:
    PURPOSE_CONFIG[purpose] = {"salt": salt, "max_age": max_age}


def drop_legacy_invites_store(db=None) -> bool:
    """Delete the legacy 'invites' store row if present. Invite tokens moved to
    the unified 'links' store; nothing reads 'invites' anymore. Idempotent."""
    legacy = SqliteStore("invites", default={"invites": {}}, db=db)
    if legacy.db.has_doc("invites"):
        legacy.db.delete_doc("invites")
        logger.info("Dropped legacy 'invites' store (superseded by 'links')")
        return True
    return False


class LinkService:
    """Base for purpose-bound link tokens sharing the 'links' store."""

    purpose: str = ""  # set by subclass

    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("links", default={"links": {}})

    @staticmethod
    def _serializer() -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(config.secret_key())

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _max_age(self) -> int:
        return PURPOSE_CONFIG[self.purpose]["max_age"]

    def create(self, **fields) -> str:
        """Create a single-use token for this service's purpose."""
        payload = {"purpose": self.purpose, "created_at": timezone_utils.now_iso(), **fields}
        token = self._serializer().dumps(payload, salt=PURPOSE_CONFIG[self.purpose]["salt"])
        with store_lock():
            data = self._store.load()
            data["links"][self._hash(token)] = {**payload, "used": False}
            self._prune(data["links"])
            self._store.save(data)
        logger.info("%s link created", self.purpose)
        return token

    def _prune(self, links: Dict[str, Dict]) -> None:
        """Drop entries older than their purpose's lifetime — their signatures
        are expired anyway, so they can never validate again (used or not)."""
        now = timezone_utils.utc_now()
        for h, entry in list(links.items()):
            max_age = PURPOSE_CONFIG.get(entry.get("purpose", ""), {}).get("max_age", 0)
            try:
                created = datetime.fromisoformat(entry.get("created_at", ""))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=now.tzinfo)
                stale = not max_age or created < now - timedelta(seconds=max_age)
            except (ValueError, TypeError):
                stale = True
            if stale:
                del links[h]

    def validate(self, token: str) -> Optional[Dict]:
        """Return the payload if the token is valid, unused and of this service's purpose."""
        if not token:
            return None
        payload = None
        for cfg in PURPOSE_CONFIG.values():
            try:
                payload = self._serializer().loads(token, salt=cfg["salt"], max_age=cfg["max_age"])
                break
            except Exception:
                continue
        if not isinstance(payload, dict) or payload.get("purpose") != self.purpose:
            return None
        entry = self._store.load()["links"].get(self._hash(token))
        if entry is None or entry.get("used"):
            return None
        return payload

    def consume(self, token: str) -> None:
        """Mark a token as used (call after it was redeemed)."""
        with store_lock():
            data = self._store.load()
            entry = data["links"].get(self._hash(token))
            if entry is not None:
                entry["used"] = True
                entry["used_at"] = timezone_utils.now_iso()
                self._store.save(data)

    def revoke_for(self, **fields) -> int:
        """Delete all unused tokens of this purpose matching the given fields
        (e.g. username=... when the account is deleted). Returns count removed."""
        with store_lock():
            data = self._store.load()
            removed = 0
            for h, entry in list(data["links"].items()):
                if entry.get("purpose") != self.purpose or entry.get("used"):
                    continue
                if all(entry.get(k) == v for k, v in fields.items()):
                    del data["links"][h]
                    removed += 1
            if removed:
                self._store.save(data)
        return removed

    def list(self) -> Dict[str, Dict]:
        """This purpose's tracked links: {token_hash: entry}. Newest first."""
        with store_lock():
            links = {
                h: e for h, e in self._store.load().get("links", {}).items()
                if e.get("purpose") == self.purpose
            }
        def created(entry):
            try:
                return datetime.fromisoformat(entry.get("created_at", ""))
            except (ValueError, TypeError):
                return datetime.min.replace(tzinfo=timezone_utils.utc_now().tzinfo)
        return dict(sorted(links.items(), key=lambda kv: created(kv[1]), reverse=True))


def purge_all_links(store: SqliteStore = None) -> int:
    """Delete the whole 'links' document (admin purge). Returns links removed."""
    store = store or SqliteStore("links", default={"links": {}})
    with store_lock():
        count = len(store.load().get("links", {}))
        store.save({"links": {}})
    if count:
        logger.info("Purged %d link entries", count)
    return count
