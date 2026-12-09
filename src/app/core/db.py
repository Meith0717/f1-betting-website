"""
SQLite-backed document storage — replaces the per-file JsonStore stores.

One SQLite database file (default: <src>/app/data/app.db, inside the
existing ./data bind mount in Docker) holds one JSON document per named
store in a single `stores` table. WAL journaling plus a fresh connection
per operation make it safe to use from Flask request threads, the event
manager's background threads, and — unlike the JSON files — from multiple
gunicorn workers.

Construction is lazy: no file is created until the first load/save, so
importing the app (e.g. in tests) never touches the real database.
"""

import json
import os
import sqlite3
from contextlib import closing
from typing import Dict, List, Optional

from . import config
from .logger import get_logger

logger = get_logger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    name TEXT PRIMARY KEY,
    doc TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
)
"""

# Legacy JSON file -> store name. The document shape is preserved as-is.
LEGACY_FILES = {
    "users.json": "users",
    "bets.json": "bets",
    "invites.json": "invites",
    "mail_config.json": "mail_config",
    "race_results.json": "race_results",
    "push_subscriptions.json": "push_subscriptions",
    "races.json": "races",
    "canceled.json": "canceled",
    "drivers.json": "drivers",
}


class Database:
    """A single SQLite file holding one JSON document per named store."""

    def __init__(self, path: str = None):
        self.path = os.path.normpath(path or config.database_path())

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute(_SCHEMA)
        return conn

    def load_doc(self, name: str, default: Optional[Dict] = None) -> Dict:
        """Load a store's JSON document, merging defaults for missing keys.

        A missing store yields the default; a corrupt row yields the
        default as well (logged), never an exception.
        """
        default = default if default is not None else {}
        try:
            with closing(self._connect()) as conn:
                with conn:
                    row = conn.execute(
                        "SELECT doc FROM stores WHERE name = ?", (name,)
                    ).fetchone()
        except sqlite3.Error as e:
            logger.error("Error loading store '%s': %s", name, e)
            return dict(default)
        if row is None:
            return dict(default)
        try:
            data = json.loads(row[0])
        except (json.JSONDecodeError, TypeError) as e:
            logger.error("Corrupt JSON in store '%s', using default: %s", name, e)
            return dict(default)
        if isinstance(data, dict) and isinstance(default, dict):
            for key, value in default.items():
                data.setdefault(key, value)
        return data

    def save_doc(self, name: str, data: Dict) -> None:
        """Atomically replace a store's document (single-row upsert)."""
        payload = json.dumps(data, indent=2)
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO stores (name, doc) VALUES (?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET "
                    "doc = excluded.doc, "
                    "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
                    (name, payload),
                )

    def has_doc(self, name: str) -> bool:
        with closing(self._connect()) as conn:
            with conn:
                row = conn.execute(
                    "SELECT 1 FROM stores WHERE name = ?", (name,)
                ).fetchone()
        return row is not None

    def doc_names(self) -> List[str]:
        with closing(self._connect()) as conn:
            with conn:
                rows = conn.execute("SELECT name FROM stores ORDER BY name").fetchall()
        return [r[0] for r in rows]


class SqliteStore:
    """Drop-in replacement for JsonStore: same load()/save() document API,
    backed by one named document in the SQLite database."""

    def __init__(self, name: str, default: Optional[Dict] = None, db: Database = None):
        self.name = name
        self.default = default if default is not None else {}
        self._db = db

    @property
    def db(self) -> Database:
        if self._db is None:
            self._db = Database()
        return self._db

    def load(self) -> Dict:
        return self.db.load_doc(self.name, self.default)

    def save(self, data: Dict) -> None:
        self.db.save_doc(self.name, data)


def migrate_json_to_db(data_dir: str = None, db: Database = None) -> Dict[str, int]:
    """Import legacy JSON data files into SQLite. Idempotent: a store is
    only imported when its row does not exist yet, so re-running after a
    successful migration is a no-op. Returns {store_name: top_level_key_count}.
    """
    from .json_store import JsonStore

    data_dir = data_dir or config.data_dir()
    db = db or Database()
    imported: Dict[str, int] = {}
    for filename, store_name in LEGACY_FILES.items():
        path = os.path.join(data_dir, filename)
        if not os.path.exists(path) or db.has_doc(store_name):
            continue
        data = JsonStore(path).load()  # tolerates a corrupt file via its .bak
        db.save_doc(store_name, data)
        imported[store_name] = len(data) if isinstance(data, dict) else 0
        logger.info(
            "Migrated %s into store '%s' (%d top-level keys)",
            path, store_name, imported[store_name],
        )
    if imported:
        logger.info("JSON -> SQLite migration imported %d stores", len(imported))
    return imported
