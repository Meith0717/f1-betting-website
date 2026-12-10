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
from typing import Dict, List, Optional

from itsdangerous import URLSafeTimedSerializer

from ..core import SqliteStore, config
from ..core.db import Database, store_lock
from ..core.logger import get_logger
from ..timezone_utils import timezone_utils

logger = get_logger(__name__)

# purpose -> (salt, max_age seconds); tried in order during validate()
PURPOSE_CONFIG: Dict[str, Dict] = {}


def register_purpose(purpose: str, salt: str, max_age: int) -> None:
    PURPOSE_CONFIG[purpose] = {"salt": salt, "max_age": max_age}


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


def migrate_link_stores(db: Database = None) -> int:
    """One-time merge of the legacy 'invites' / 'password_resets' stores into
    the unified 'links' store. Returns the number of links migrated."""
    db = db or Database()
    if not (db.has_doc("invites") or db.has_doc("password_resets")):
        return 0
    links_store = SqliteStore("links", default={"links": {}}, db=db)
    migrated = 0
    with store_lock():
        data = links_store.load()
        # legacy store name -> (inner key, purpose)
        for old_name, inner_key, purpose in (
            ("invites", "invites", "invite"),
            ("password_resets", "resets", "password-reset"),
        ):
            if not db.has_doc(old_name):
                continue
            old = db.load_doc(old_name, {})
            entries = old.get(inner_key, {}) if isinstance(old, dict) else {}
            for h, entry in entries.items():
                if h in data["links"]:
                    continue
                data["links"][h] = {**entry, "purpose": purpose}
                migrated += 1
            db.delete_doc(old_name)  # remove the legacy store row entirely
        if migrated:
            links_store.save(data)
    if migrated:
        logger.info("Merged %d legacy link entries into the 'links' store", migrated)
    return migrated
