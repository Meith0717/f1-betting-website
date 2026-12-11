"""
User account management service.

Consolidates all user CRUD operations in one place.
"""

import hashlib
import re
import secrets
import uuid
from datetime import datetime
from typing import Dict, Optional

import pytz

from ..core import SqliteStore, get_logger
from ..core.db import store_lock

logger = get_logger(__name__)

# Pragmatic email check — account mail (password reset, deletion), not a spec-compliant validator
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserService:
    """Manages user accounts stored in the SQLite database.

    User docs hold only account + personal settings (password, email, admin
    flag, timestamps). Score and leaderboard are derived from bets — see
    _derived_scores().
    """

    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("users", default={"users": {}})
        self._bet_service = None  # injected to avoid circular import

    def set_bet_service(self, bet_service) -> None:
        """Inject the bet service (called after both are constructed)."""
        self._bet_service = bet_service

    # -- Password helpers --------------------------------------------------

    @staticmethod
    def hash_password(password: str) -> str:
        """Hash a password using PBKDF2+SHA256."""
        salt = secrets.token_hex(16)
        hashed = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
        )
        return f"pbkdf2_sha256${salt}${hashed.hex()}"

    @staticmethod
    def verify_password(stored_password: str, provided_password: str) -> bool:
        """Verify a password against a stored PBKDF2 hash."""
        if not stored_password.startswith("pbkdf2_sha256$"):
            return False
        _, salt, hashed = stored_password.split("$")
        new_hash = hashlib.pbkdf2_hmac(
            "sha256",
            provided_password.encode("utf-8"),
            salt.encode("utf-8"),
            100000,
        )
        return new_hash.hex() == hashed

    @staticmethod
    def is_valid_email(email: str) -> bool:
        """Basic email format check (used for the account email, not notifications)."""
        return bool(email) and bool(_EMAIL_RE.match(email)) and len(email) <= 254

    # -- CRUD ---------------------------------------------------------------

    def load_all(self) -> Dict[str, dict]:
        """Load all users as {username: user_data}."""
        return self._store.load().get("users", {})

    def save_all(self, users: Dict[str, dict]) -> None:
        """Save all users."""
        self._store.save({"users": users})

    def get(self, username: str) -> Optional[dict]:
        """Get a single user by username."""
        return self.load_all().get(username)

    def exists(self, username: str) -> bool:
        return username in self.load_all()

    def is_admin(self, username: str) -> bool:
        """Check if a user has admin privileges."""
        user = self.get(username)
        return bool(user and user.get("is_admin", False))

    def id_of(self, username: str) -> Optional[str]:
        """Stable id of a user (None if unknown)."""
        user = self.get(username)
        return user.get("id") if user else None

    def name_of(self, user_id: str) -> Optional[str]:
        """Username for a stable id (None if the account is gone)."""
        for name, u in self.load_all().items():
            if u.get("id") == user_id:
                return name
        return None

    def create(
        self,
        username: str,
        password: str,
        is_admin: bool = False,
        email: Optional[str] = None,
    ) -> dict:
        """Create a new user and return the user dict. Email is optional."""
        with store_lock():
            users = self.load_all()
            user = {
                # Stable reference id — bets and other data key off this, so
                # the username can change or be reused without collisions.
                "id": uuid.uuid4().hex,
                "password": self.hash_password(password),
                "email": email or None,
                "last_login": None,
                "is_admin": is_admin,
                "anonymous": False,
            }
            users[username] = user
            self.save_all(users)
        return user

    def rename(self, old: str, new: str) -> bool:
        """Rename a user (moves the doc to the new key; the stable id inside is
        unchanged, so bets/archive/logs keep pointing at the same user).
        Returns False if old is missing or new is taken."""
        new = (new or "").strip()
        if not new:
            return False
        with store_lock():
            users = self.load_all()
            if old not in users or (new != old and new in users):
                return False
            users[new] = users.pop(old)
            self.save_all(users)
        return True

    def update(self, username: str, **fields) -> bool:
        """Update fields on an existing user. Returns False if user not found."""
        with store_lock():
            users = self.load_all()
            if username not in users:
                return False
            users[username].update(fields)
            self.save_all(users)
        return True

    def delete(self, username: str) -> bool:
        """Delete a user. Returns False if not found."""
        with store_lock():
            users = self.load_all()
            if username not in users:
                return False
            del users[username]
            self.save_all(users)
        return True

    def record_login(self, username: str) -> None:
        """Update last_login timestamp."""
        self.update(username, last_login=datetime.now(pytz.UTC).isoformat())

    # -- Scoring (derived from bets — users store no score) ------------------

    def _derived_scores(self) -> Dict[str, tuple]:
        """{user_id: (total_points, reached_at)} computed from resolved bets.

        Bets reference users by their stable id. reached_at = resolved_at of
        the first race (in resolution order) at which the user's running total
        equalled their final total — the leaderboard tie-break.
        """
        if not self._bet_service:
            return {}
        per_user: Dict[str, list] = {}
        for entry in self._bet_service.load_all().get("race_bets", {}).values():
            if entry.get("status") != "resolved":
                continue
            resolved_at = entry.get("resolved_at", "")
            for user_id, bet in entry.get("user_bets", {}).items():
                per_user.setdefault(user_id, []).append(
                    (resolved_at, bet.get("points_awarded") or 0)
                )
        out = {}
        for user_id, items in per_user.items():
            items.sort(key=lambda x: x[0])
            total = sum(p for _, p in items)
            cum = 0
            reached = ""
            for ts, points in items:
                cum += points
                if not reached and cum == total:
                    reached = ts
            out[user_id] = (total, reached)
        return out

    def get_score(self, username: str) -> int:
        """User's total points, derived from their resolved bets."""
        uid = self.id_of(username)
        return self._derived_scores().get(uid, (0, ""))[0] if uid else 0

    def total_points(self) -> int:
        """Sum of all derived scores (admin dashboard stat)."""
        return sum(total for total, _ in self._derived_scores().values())

    # -- Admin helpers ------------------------------------------------------

    def count_admins(self) -> int:
        """Count how many users have admin privileges."""
        return sum(1 for u in self.load_all().values() if u.get("is_admin", False))

    def ensure_first_admin(self) -> Dict[str, dict]:
        """Promote the first user to admin if no admins exist."""
        with store_lock():
            users = self.load_all()
            if users and not any(u.get("is_admin", False) for u in users.values()):
                first = next(iter(users))
                users[first]["is_admin"] = True
                self.save_all(users)
        return users

    def get_leaderboard(self) -> list:
        """[(username, user_data)] sorted by derived score desc; ties broken by
        who reached the score first. The returned user dicts carry the derived
        "score" key for templates (copies — never persisted). Deleted accounts
        (uuid in bets but no user doc) appear as "Deleted User" with deleted=True."""
        scores = self._derived_scores()
        users = self.load_all()

        rows = [(name, user.get("id"), user) for name, user in users.items()]
        known = {uid for _, uid, _ in rows}
        for uid in scores:
            if uid not in known:
                rows.append(("Deleted User", uid, {"id": uid, "deleted": True}))

        def key(item):
            _, uid, _ = item
            total, reached = scores.get(uid, (0, ""))
            return (-total, reached)

        rows.sort(key=key)
        return [
            (name, {**user, "score": scores.get(uid, (0, ""))[0]})
            for name, uid, user in rows
        ]

    def get_rank(self, username: str) -> Optional[int]:
        """Get a user's 1-based rank on the leaderboard."""
        leaderboard = self.get_leaderboard()
        for i, (name, _) in enumerate(leaderboard):
            if name == username:
                return i + 1
        return None


# Singleton
user_service = UserService()


_UUID_HEX_RE = re.compile(r"[0-9a-f]{32}")


def backfill_user_ids(bet_service, user_service) -> int:
    """One-time backfill: give every user a stable id and re-key all bet pools'
    user_bets from username to that id. Id-shaped keys whose owner has no user
    doc (deleted account) are KEPT — they render as "Deleted User". Only legacy
    username keys of deleted accounts are dropped. Idempotent. Returns users backfilled."""
    with store_lock():
        users = user_service.load_all()
        name_to_id = {}
        backfilled = 0
        for name, u in users.items():
            if not u.get("id"):
                u["id"] = uuid.uuid4().hex
                backfilled += 1
            name_to_id[name] = u["id"]
        if backfilled:
            user_service.save_all(users)

        id_set = set(name_to_id.values())
        data = bet_service.load_all()
        pools = data.get("race_bets", {})
        changed = False
        for entry in pools.values():
            ub = entry.get("user_bets")
            if not ub:
                continue
            new_ub = {}
            for k, bet in ub.items():
                if k in name_to_id:        # legacy username key -> id
                    new_ub[name_to_id[k]] = bet
                elif k in id_set or _UUID_HEX_RE.fullmatch(k):
                    new_ub[k] = bet        # current id, or orphan uuid (deleted account) — keep
                # else: legacy username of a deleted account -> drop
            if set(new_ub) != set(ub):
                changed = True
                entry["user_bets"] = new_ub
        if changed:
            bet_service.save_all(data)
    if backfilled or changed:
        logger.info("Backfilled user ids (%d users, bet pools re-keyed)", backfilled)
    return backfilled
