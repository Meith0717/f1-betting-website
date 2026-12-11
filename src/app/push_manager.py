"""
Push Notification Manager for F1 Betting Website.
Manages Web Push subscriptions — stored inside the SQLite 'users' store,
on each user document:

{
  "users": {
    "username1": {
      ...,
      "push_subscriptions": [
        {"endpoint": "...", "p256dh": "...", "auth": "..."},
        ...
      ]
    }
  }
}
"""

import json
from typing import Dict, List

from .core import SqliteStore, config
from .core.db import store_lock
from .core.logger import get_logger
from .timezone_utils import timezone_utils

logger = get_logger(__name__)

try:
    import pywebpush
    from pywebpush import webpush, WebPushException

    PYWEBPUSH_AVAILABLE = True
except ImportError:
    PYWEBPUSH_AVAILABLE = False


class PushManager:
    """Manager for Web Push subscriptions stored in SQLite."""

    def __init__(self, store: SqliteStore = None):
        # Shares the 'users' store with user_service (same store name = same
        # SQLite row) — subscriptions live on the user document itself.
        self._store = store or SqliteStore("users", default={"users": {}})

    def _load(self) -> Dict:
        data = self._store.load()
        data.setdefault("users", {})
        return data

    def _save(self, data: Dict) -> None:
        self._store.save(data)

    # -- Subscription CRUD --------------------------------------------------

    def _log_ref(self, username: str) -> str:
        """Stable user id for log lines — never log the username itself, so a
        deleted account leaves no name behind in the logs."""
        return self._load().get("users", {}).get(username, {}).get("id") or "unknown"

    def add_subscription(self, username: str, endpoint: str, p256dh: str, auth: str,
                         device: str = "") -> bool:
        """Add or update a push subscription on the user's document. `device` is an
        optional client-supplied label (e.g. "iPhone — Safari"); it is personal data
        and dies with the account (subscriptions live on the user doc)."""
        try:
            with store_lock():
                data = self._load()
                user = data["users"].setdefault(username, {})
                subs = user.setdefault("push_subscriptions", [])

                existing = next((s for s in subs if s.get("endpoint") == endpoint), None)
                if existing:
                    existing["p256dh"] = p256dh
                    existing["auth"] = auth
                    if device:
                        existing["device"] = device
                    existing["updated_at"] = timezone_utils.now_iso()
                else:
                    subs.append({
                        "endpoint": endpoint,
                        "p256dh": p256dh,
                        "auth": auth,
                        "device": device or "Unknown device",
                        "created_at": timezone_utils.now_iso(),
                        "updated_at": timezone_utils.now_iso(),
                    })
                    logger.info("Added push subscription for user %s", self._log_ref(username))

                self._save(data)
            return True
        except Exception as e:
            logger.error("Error adding subscription for user %s: %s", self._log_ref(username), e)
            return False

    def remove_subscription(self, username: str, endpoint: str) -> bool:
        """Remove a specific subscription by endpoint."""
        try:
            with store_lock():
                data = self._load()
                user = data["users"].get(username)
                if not user or not user.get("push_subscriptions"):
                    return False

                user["push_subscriptions"] = [
                    s for s in user["push_subscriptions"] if s.get("endpoint") != endpoint
                ]
                if not user["push_subscriptions"]:
                    del user["push_subscriptions"]

                self._save(data)
            logger.info("Removed push subscription for user %s", self._log_ref(username))
            return True
        except Exception as e:
            logger.error("Error removing subscription for user %s: %s", self._log_ref(username), e)
            return False

    def remove_all_subscriptions(self, username: str) -> int:
        """Remove all subscriptions of a user. Returns count removed."""
        try:
            with store_lock():
                data = self._load()
                user = data["users"].get(username)
                if not user or not user.get("push_subscriptions"):
                    return 0
                count = len(user["push_subscriptions"])
                del user["push_subscriptions"]
                self._save(data)
            logger.info("Removed %d push subscriptions for user %s", count, self._log_ref(username))
            return count
        except Exception as e:
            logger.error("Error removing all subscriptions for user %s: %s", self._log_ref(username), e)
            return 0

    # -- Queries ------------------------------------------------------------

    def get_user_subscriptions(self, username: str) -> List[Dict]:
        return self._load().get("users", {}).get(username, {}).get("push_subscriptions", [])

    def get_all_subscriptions(self) -> Dict[str, List[Dict]]:
        return {
            u: ud["push_subscriptions"]
            for u, ud in self._load().get("users", {}).items()
            if ud.get("push_subscriptions")
        }

    def count_subscriptions(self) -> int:
        return sum(len(s) for s in self.get_all_subscriptions().values())

    # -- Sending ------------------------------------------------------------

    def send_to_user(
        self,
        username: str,
        title: str,
        body: str,
        data: Dict = None,
        url: str = None,
    ) -> Dict:
        """
        Send a push notification to a single user's subscriptions.

        Returns:
            {"success": bool, "sent": int, "failed": int, "errors": list}
        """
        if not PYWEBPUSH_AVAILABLE:
            return {"success": False, "sent": 0, "failed": 0, "error": "pywebpush not installed"}

        _, private_key, claim = config.vapid_keys()
        if not private_key:
            return {"success": False, "sent": 0, "failed": 0, "error": "VAPID_PRIVATE_KEY not configured"}

        subs = self.get_user_subscriptions(username)
        if not subs:
            return {"success": True, "sent": 0, "failed": 0, "message": f"No subscriptions for {username}"}

        payload = json.dumps({
            "title": title,
            "body": body,
            "data": data or {},
            "url": url or "/",
        })

        sent = failed = 0
        errors = []
        for sub in subs:
            try:
                webpush(
                    subscription_info={
                        "endpoint": sub["endpoint"],
                        "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                    },
                    data=payload,
                    vapid_private_key=private_key,
                    vapid_claims={"sub": claim},
                    ttl=3600,
                )
                sent += 1
            except WebPushException as e:
                # 404/410 = subscription expired/gone; 400 (e.g. VapidPkHashMismatch)
                # = stale subscription after key rotation — remove it either way
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status in (400, 404, 410):
                    self.remove_subscription(username, sub["endpoint"])
                    failed += 1
                    errors.append({"endpoint": sub["endpoint"], "error": f"stale subscription (HTTP {status})", "action": "removed"})
                    logger.warning("Removed stale push subscription for user %s (HTTP %s)", self._log_ref(username), status)
                else:
                    failed += 1
                    errors.append({"endpoint": sub["endpoint"], "error": str(e)})
                    logger.error("Push failed for user %s: %s", self._log_ref(username), e)
            except Exception as e:
                failed += 1
                errors.append({"endpoint": sub["endpoint"], "error": str(e)})
                logger.error("Push failed for user %s: %s", self._log_ref(username), e)

        return {"success": failed == 0, "sent": sent, "failed": failed, "errors": errors}

    def send_to_admins(self, title: str, body: str, data: Dict = None, url: str = None) -> Dict:
        """Send a push notification to all subscribed admin users."""
        from .services.user_service import user_service
        if not PYWEBPUSH_AVAILABLE:
            return {"success": False, "sent": 0, "failed": 0, "error": "pywebpush not installed"}
        sent_total = failed_total = 0
        errors_total = []
        for name, u in user_service.load_all().items():
            if not u.get("is_admin"):
                continue
            r = self.send_to_user(name, title, body, data, url)
            sent_total += r.get("sent", 0)
            failed_total += r.get("failed", 0)
            errors_total.extend(r.get("errors", []))
        return {"success": failed_total == 0, "sent": sent_total, "failed": failed_total, "errors": errors_total}

    def send_to_all(self, title: str, body: str, data: Dict = None, url: str = None) -> Dict:
        """Send a push notification to all subscribed users."""
        if not PYWEBPUSH_AVAILABLE:
            return {"success": False, "sent": 0, "failed": 0, "error": "pywebpush not installed"}

        all_subs = self.get_all_subscriptions()
        if not all_subs:
            return {"success": True, "sent": 0, "failed": 0, "message": "No active subscriptions"}

        sent_total = failed_total = 0
        errors_total = []
        for username in all_subs:
            r = self.send_to_user(username, title, body, data, url)
            sent_total += r.get("sent", 0)
            failed_total += r.get("failed", 0)
            errors_total.extend(r.get("errors", []))

        return {
            "success": failed_total == 0,
            "sent": sent_total,
            "failed": failed_total,
            "errors": errors_total,
        }


push_manager = PushManager()
