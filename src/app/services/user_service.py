"""
User account management service.

Consolidates all user CRUD operations in one place.
"""

import hashlib
import re
import secrets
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
                "password": self.hash_password(password),
                "email": email or None,
                "last_login": None,
                "is_admin": is_admin,
                "anonymous": False,
            }
            users[username] = user
            self.save_all(users)
        return user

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
        """{username: (total_points, reached_at)} computed from resolved bets.

        reached_at = resolved_at of the first race (in resolution order) at
        which the user's running total equalled their final total — this is
        the leaderboard tie-break ("who reached the score first").
        """
        if not self._bet_service:
            return {}
        per_user: Dict[str, list] = {}
        for entry in self._bet_service.load_all().get("race_bets", {}).values():
            if entry.get("status") != "resolved":
                continue
            resolved_at = entry.get("resolved_at", "")
            for username, bet in entry.get("user_bets", {}).items():
                per_user.setdefault(username, []).append(
                    (resolved_at, bet.get("points_awarded") or 0)
                )
        out = {}
        for username, items in per_user.items():
            items.sort(key=lambda x: x[0])
            total = sum(p for _, p in items)
            cum = 0
            reached = ""
            for ts, points in items:
                cum += points
                if not reached and cum == total:
                    reached = ts
            out[username] = (total, reached)
        return out

    def get_score(self, username: str) -> int:
        """User's total points, derived from their resolved bets."""
        return self._derived_scores().get(username, (0, ""))[0]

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
        "score" key for templates (copies — never persisted)."""
        scores = self._derived_scores()
        users = self.load_all()

        def key(item):
            name, user = item
            total, reached = scores.get(name, (0, ""))
            return (-total, reached)

        board = sorted(users.items(), key=key)
        return [
            (name, {**user, "score": scores.get(name, (0, ""))[0]})
            for name, user in board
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
