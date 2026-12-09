#!/usr/bin/env python3
"""
Legacy JSON -> SQLite migration: imports the old per-file stores and
normalizes them into the current document shapes (suffixed pool keys,
{driver, team, points} picks, results folded into pools, subscriptions on
user docs, derived-score fields dropped).
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.db import Database, migrate_json_to_db


def _write(data_dir, name, doc):
    with open(os.path.join(data_dir, name), "w") as f:
        json.dump(doc, f)


def _legacy_dataset(data_dir):
    _write(data_dir, "users.json", {"users": {
        "alice": {"password": "x", "email": None, "score": 7, "score_history": [],
                  "email_notifications": False, "created_at": "2026-01-01", "is_admin": True},
        "bob": {"password": "y", "email": "b@x", "score": 3, "score_history": [],
                "email_notifications": True, "created_at": "2026-01-02", "is_admin": False},
    }})
    _write(data_dir, "bets.json", {"race_bets": {
        "monaco_2026": {
            "status": "resolved", "closed_at": "t0", "results_notification_sent": True,
            "resolved_at": "t1",
            "user_bets": {
                "alice": {"drivers": ["ver", "ham", "lec"], "fastest_lap": "ver",
                          "created_at": "t", "points_awarded": 4,
                          "points_breakdown": {"position_1": 2, "position_2": 0,
                                               "position_3": 2, "fastest_lap": 0,
                                               "perfect_podium": 0}},
            },
        },
    }})
    _write(data_dir, "drivers.json", {"drivers": [
        {"driverId": "ver", "teamId": "red_bull"},
        {"driverId": "ham", "teamId": "mercedes"},
        {"driverId": "lec", "teamId": "ferrari"},
    ]})
    _write(data_dir, "race_results.json", {"monaco_2026": {
        "results": [
            {"position": "1", "driverId": "ver", "teamId": "red_bull"},
            {"position": "2", "driverId": "lec", "teamId": "ferrari"},
            {"position": "3", "driverId": "ham", "teamId": "mercedes"},
        ],
        "overall_fastest_lap": {"driverId": "ver"},
    }})
    _write(data_dir, "push_subscriptions.json", {"subscriptions": {
        "alice": [{"endpoint": "https://ep/1", "p256dh": "k", "auth": "a"}],
        "ghost": [{"endpoint": "https://ep/2", "p256dh": "k", "auth": "a"}],  # deleted user
    }})
    for name in ("invites.json", "mail_config.json", "races.json", "canceled.json"):
        _write(data_dir, name, {} if name != "races.json" else {"races": []})


def test_legacy_migration_normalizes_shapes(tmp_path):
    data_dir = str(tmp_path / "data")
    os.makedirs(data_dir)
    _legacy_dataset(data_dir)
    db = Database(str(tmp_path / "app.db"))

    imported = migrate_json_to_db(data_dir=data_dir, db=db)
    assert "bets" in imported and "users" in imported
    assert "race_results" not in imported and "push_subscriptions" not in imported

    # idempotent
    assert migrate_json_to_db(data_dir=data_dir, db=db) == {}

    users = db.load_doc("users")["users"]
    assert set(users["alice"]) == {"password", "email", "is_admin", "anonymous", "push_subscriptions"}
    assert users["alice"]["anonymous"] is False
    assert users["alice"]["push_subscriptions"][0]["endpoint"] == "https://ep/1"
    assert "ghost" not in users  # subscription of deleted user is not resurrected

    pools = db.load_doc("bets")["race_bets"]
    assert list(pools) == ["monaco_2026:Race"]
    pool = pools["monaco_2026:Race"]
    assert "closed_at" not in pool and "results_notification_sent" not in pool
    assert pool["results"]["top3"] == [
        {"driver": "ver", "team": "red_bull"},
        {"driver": "lec", "team": "ferrari"},
        {"driver": "ham", "team": "mercedes"},
    ]
    assert pool["results"]["fastest_lap"] == {"driver": "ver"}
    bet = pool["user_bets"]["alice"]
    assert bet["drivers"] == [
        {"driver": "ver", "team": "red_bull", "points": 2},
        {"driver": "ham", "team": "mercedes", "points": 0},
        {"driver": "lec", "team": "ferrari", "points": 2},
    ]
    assert bet["fastest_lap"] == {"driver": "ver", "points": 0}
    assert bet["points_awarded"] == 4
    assert "points_breakdown" not in bet
