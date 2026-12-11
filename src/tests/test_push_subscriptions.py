#!/usr/bin/env python3
"""
Push subscriptions live on the user document in the shared 'users' store —
there is no separate push_subscriptions store anymore.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.push_manager import push_manager
from app.services import user_service


def _setup():
    user_service.save_all({"users": {}})
    user_service.create("push_user", "pw")


def _cleanup():
    user_service.save_all({"users": {}})


def test_subscriptions_stored_on_user_doc(app):
    with app.app_context():
        _setup()
        try:
            assert push_manager.add_subscription("push_user", "https://ep/1", "k1", "a1")
            assert push_manager.add_subscription("push_user", "https://ep/2", "k2", "a2")

            user_doc = user_service.get("push_user")
            assert len(user_doc["push_subscriptions"]) == 2
            assert push_manager.get_user_subscriptions("push_user")[0]["endpoint"] == "https://ep/1"
            assert push_manager.count_subscriptions() == 2
            assert set(push_manager.get_all_subscriptions()) == {"push_user"}

            # update same endpoint, not duplicate
            push_manager.add_subscription("push_user", "https://ep/1", "k1b", "a1b")
            assert len(push_manager.get_user_subscriptions("push_user")) == 2

            assert push_manager.remove_subscription("push_user", "https://ep/1")
            assert [s["endpoint"] for s in push_manager.get_user_subscriptions("push_user")] == ["https://ep/2"]

            assert push_manager.remove_all_subscriptions("push_user") == 1
            assert "push_subscriptions" not in user_service.get("push_user")
        finally:
            _cleanup()


def test_subscription_stores_device_label(app, client):
    """Device label sent on subscribe is stored and returned by /api/my-subscriptions;
    re-subscribing the same endpoint updates the label; deletion removes it with the account."""
    from app.services.user_service import user_service
    from app.push_manager import push_manager
    with app.app_context():
        user_service.create("devuser", "pw")
        client.post("/login", data={"username": "devuser", "password": "pw"})
        sub = {"endpoint": "https://push.example/dev1", "keys": {"p256dh": "k", "auth": "a"}}
        r = client.post("/api/save-subscription", json={"subscription": sub, "device": "iOS — Safari"})
        assert r.get_json()["success"] is True
        stored = push_manager.get_user_subscriptions("devuser")
        assert stored[0]["device"] == "iOS — Safari"
        # same endpoint, new label -> updated, not duplicated
        client.post("/api/save-subscription", json={"subscription": sub, "device": "iOS — Chrome"})
        stored = push_manager.get_user_subscriptions("devuser")
        assert len(stored) == 1 and stored[0]["device"] == "iOS — Chrome"
        # listed via API
        r = client.get("/api/my-subscriptions")
        assert r.get_json()["subscriptions"][0]["device"] == "iOS — Chrome"
        # account deletion removes the subscription with it
        user_service.delete("devuser")
        assert push_manager.get_user_subscriptions("devuser") in ([], None)
