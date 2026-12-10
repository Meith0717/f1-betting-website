"""
SQLite-backed document storage — one JSON document per named store.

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
import threading
from contextlib import closing
from typing import Dict, List, Optional

from . import config
from .logger import get_logger

logger = get_logger(__name__)

# Process-wide lock serializing load-modify-save cycles across all services.
# All stores live in the same SQLite file, so one lock covers every service
# (including PushManager and UserService which share the "users" store).
# RLock so a service can nest acquisitions (e.g. recalculate_all calling
# resolve_with_results).
_store_lock = threading.RLock()


def store_lock() -> threading.RLock:
    """Return the shared store lock — wrap load-modify-save cycles with it."""
    return _store_lock

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    name TEXT PRIMARY KEY,
    doc TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
)
"""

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

    def delete_doc(self, name: str) -> bool:
        """Delete a store row entirely. Returns True if a row was removed."""
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute("DELETE FROM stores WHERE name = ?", (name,))
        return cur.rowcount > 0


class SqliteStore:
    """A named document in the SQLite database with a load()/save() API."""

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


