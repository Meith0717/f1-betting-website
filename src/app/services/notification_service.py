"""
Notification service — builds race notification messages and dispatches them.

Extracted from EventManager so the scheduler only handles timing, not
message content.
"""

import json
import os
from typing import Dict, Optional, Tuple

from ..core import config
from ..core.logger import get_logger

logger = get_logger(__name__)


class _SafeDict(dict):
    """Leave unknown {placeholders} untouched instead of raising KeyError."""
    def __missing__(self, key):
        return "{" + key + "}"


_TEMPLATES_CACHE: Tuple[Optional[float], Optional[dict]] = (None, None)


def templates() -> dict:
    """Load message templates from the JSON config file (cached by mtime,
    so edits to the file are picked up without a restart)."""
    global _TEMPLATES_CACHE
    path = config.notification_messages_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _TEMPLATES_CACHE[0] == mtime and _TEMPLATES_CACHE[1] is not None:
        return _TEMPLATES_CACHE[1]
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("top level must be an object")
        data = {k: v for k, v in data.items()
                if not k.startswith("_") and isinstance(v, dict)}  # skip meta keys (_readme, _placeholders)
    except (OSError, ValueError) as e:
        logger.warning("Could not load notification message templates from %s: %s", path, e)
        return {}
    _TEMPLATES_CACHE = (mtime, data)
    return data


def message(key: str, **ctx) -> Tuple[str, str]:
    """Render the (title, body) template `key` with the given context values.
    Falls back to the `fallback` template, then to a generic message."""
    tpl = templates().get(key) or templates().get("fallback") or {
        "title": "F1 Notification: {race_name}",
        "body": "{session_type} event for {race_name}",
    }
    safe = _SafeDict(ctx)
    return tpl.get("title", "").format_map(safe), tpl.get("body", "").format_map(safe)


class NotificationService:
    """Builds and sends race-related push notifications."""

    def __init__(self, push_manager=None):
        self._push = push_manager  # injected to avoid circular import

    def set_push_manager(self, push_manager) -> None:
        self._push = push_manager

    @staticmethod
    def build_message(data: Dict) -> tuple:
        """
        Build (title, body) for a race notification event, using the
        templates from notification_messages.json.

        Args:
            data: Event data with race_name, session_type, offset

        Returns:
            (title, body) tuple
        """
        race_name = data.get("race_name", data.get("race_id", "Unknown"))
        session_type = data.get("session_type", "Session")
        offset = data.get("offset", "")
        ctx = dict(data)
        ctx.setdefault("race_name", race_name)
        ctx.setdefault("session_type", session_type)

        if offset == "start":
            key = "qualifying_start" if session_type == "Qualifying" else "race_start"
        elif offset == "1h_before":
            key = "bet_reminder"
        elif offset == "results_ready":
            key = "results_ready"
        elif offset == "new_season":
            key = "new_season" if data.get("season_year") else "new_season_no_year"
        elif offset == "season_closed":
            key = "season_closed"
        elif offset == "weekend_overview":
            key = "weekend_overview" if data.get("schedule") else "weekend_overview_no_schedule"
        else:
            key = "fallback"
        return message(key, **ctx)

    def send_race_notification(self, data: Dict) -> bool:
        """Build the message from event data and broadcast via push."""
        if not self._push:
            return False
        title, body = self.build_message(data)
        result = self._push.send_to_all(title, body)
        if not result.get("success") and result.get("failed", 0) > 0:
            logger.warning("Failed to send push notification: %s", title)
        return result.get("success", False)

    def send_admin_notification(self, title: str, body: str, url: str = "/admin/races") -> bool:
        """Push a notification to all subscribed admins (e.g. new season calendar pulled)."""
        if not self._push:
            return False
        result = self._push.send_to_admins(title, body, data={"type": "admin"}, url=url)
        if not result.get("success") and result.get("failed", 0) > 0:
            logger.warning("Failed to send admin push notification: %s", title)
        return result.get("success", False)

    def send_results_notification(self, race_id: str, race_name: str = None) -> bool:
        """Announce that official results for a race are available.
        Called once, at the moment a session transitions to resolved."""
        return self.send_race_notification({
            "race_id": race_id,
            "race_name": race_name or race_id,
            "session_type": "Results",
            "offset": "results_ready",
        })


notification_service = NotificationService()
