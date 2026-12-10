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

# Legacy JSON file -> store name. The document shape is normalized on import
# (see _normalize_legacy_shapes). race_results.json and push_subscriptions.json
# are NOT separate stores anymore — they are folded into the bets/users stores.
LEGACY_FILES = {
    "users.json": "users",
    "bets.json": "bets",
    "invites.json": "invites",
    "mail_config.json": "mail_config",
    "races.json": "races",
    "canceled.json": "canceled",
    "drivers.json": "drivers",
}


def _normalize_legacy_shapes(data_dir: str, db: "Database", imported: Dict[str, int]) -> None:
    """Reshape freshly imported legacy JSON documents into the current store
    shapes. Runs only for stores imported in this migration run (idempotent).

    - users: drop score/score_history/email_notifications/created_at (scores are
      derived from bets now), add anonymous=false, fold push_subscriptions.json
      into the user docs (skipping subscriptions of deleted users).
    - bets: pool keys get the ':Race' suffix, closed_at/results_notification_sent
      are dropped, bet picks become {driver, team, points} (team from drivers.json,
      points from the legacy points_breakdown), and resolved pools get their
      'results' (top3 + fastest lap) from race_results.json.
    """
    from .json_store import JsonStore

    if "users" in imported:
        users = db.load_doc("users")
        for u in users.get("users", {}).values():
            for legacy_key in ("score", "score_history", "email_notifications", "created_at"):
                u.pop(legacy_key, None)
            u.setdefault("anonymous", False)
        subs_path = os.path.join(data_dir, "push_subscriptions.json")
        if os.path.exists(subs_path):
            subs = JsonStore(subs_path).load().get("subscriptions", {})
            for uname, lst in subs.items():
                if uname in users.get("users", {}):
                    users["users"][uname]["push_subscriptions"] = lst
        db.save_doc("users", users)
        logger.info("Normalized legacy users store (scores derived, subscriptions folded in)")

    if "bets" in imported:
        bets = db.load_doc("bets")
        teams = {}
        # drivers.json may already be renamed to .migrated (import renames each
        # file right after importing it, normalization runs afterwards)
        drivers_path = os.path.join(data_dir, "drivers.json")
        if not os.path.exists(drivers_path):
            drivers_path += ".migrated"
        if os.path.exists(drivers_path):
            for d in JsonStore(drivers_path).load().get("drivers", []):
                if d.get("driverId"):
                    teams[d["driverId"]] = d.get("teamId")

        results = {}
        rr_path = os.path.join(data_dir, "race_results.json")
        if os.path.exists(rr_path):
            results = JsonStore(rr_path).load()

        pools = bets.get("race_bets", {})
        renamed = {}
        for key, pool in pools.items():
            new_key = key if ":" in key else f"{key}:Race"
            pool.pop("closed_at", None)
            pool.pop("results_notification_sent", None)
            for bet in pool.get("user_bets", {}).values():
                bd = bet.pop("points_breakdown", None) or {}
                bet["drivers"] = [
                    {
                        "driver": d,
                        "team": teams.get(d),
                        "points": bd.get(f"position_{i + 1}", 0),
                    }
                    for i, d in enumerate(bet.get("drivers", []))
                ]
                fl = bet.get("fastest_lap")
                if fl:
                    bet["fastest_lap"] = {"driver": fl, "points": bd.get("fastest_lap", 0)}
                bet.pop("actual_fastest_lap", None)
                bet.setdefault("perfect_podium", bd.get("perfect_podium", 0))
                bet.setdefault("points_awarded", 0)
            # Fold the cached race results into the pool
            race_id = new_key.partition(":")[0]
            raw = results.get(race_id)
            if pool.get("status") == "resolved" and raw and raw.get("results"):
                classified = sorted(
                    (r for r in raw["results"] if str(r.get("position", "")).isdigit()),
                    key=lambda r: int(r["position"]),
                )
                fl = raw.get("overall_fastest_lap") or {}
                pool["results"] = {
                    "top3": [
                        {"driver": r.get("driverId"), "team": r.get("teamId")}
                        for r in classified[:3]
                    ],
                    "fastest_lap": {"driver": fl["driverId"]} if fl.get("driverId") else None,
                }
            renamed[new_key] = pool
        bets["race_bets"] = renamed
        db.save_doc("bets", bets)
        logger.info("Normalized legacy bets store (%d pools, results folded in)", len(renamed))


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
        # Rename after a successful import so the legacy file can never be
        # re-imported (e.g. if the store row is ever deleted) — the has_doc
        # guard already prevents this, this makes it structural.
        os.rename(path, path + ".migrated")
        logger.info(
            "Migrated %s into store '%s' (%d top-level keys), renamed to .migrated",
            path, store_name, imported[store_name],
        )
    if imported:
        _normalize_legacy_shapes(data_dir, db, imported)
        logger.info("JSON -> SQLite migration imported %d stores", len(imported))
    return imported
