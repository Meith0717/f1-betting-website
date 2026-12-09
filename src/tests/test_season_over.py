#!/usr/bin/env python3
"""Season-over detection is derived from the race schedule, never stored."""

import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.race_data_manager import race_data_manager
from app.timezone_utils import timezone_utils


def _race(rid, days_from_now):
    dt = timezone_utils.utc_now() + timedelta(days=days_from_now)
    return {
        "id": rid,
        "name": rid,
        "sessions": [{"type": "Race", "date": dt.date().isoformat(), "time": dt.strftime("%H:%M:%SZ")}],
        "date": dt.date().isoformat(),
        "time": dt.strftime("%H:%M:%SZ"),
    }


def test_season_over_derived(app):
    with app.app_context():
        race_data_manager.save_races({"races": []})
        assert race_data_manager.is_season_over() is False  # empty schedule ≠ season over
        assert race_data_manager.get_season_year() is None

        race_data_manager.save_races({"races": [_race("bahrain_2027", 10)]})
        assert race_data_manager.is_season_over() is False
        assert race_data_manager.get_season_year() == "2027"

        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        assert race_data_manager.is_season_over() is True
        assert race_data_manager.get_season_year() == "2026"

        race_data_manager.save_races({"races": []})


def _api_season(season, round_num=1, name="Bahrain Grand Prix", date=None):
    return {"MRData": {"RaceTable": {"Races": [{
        "season": str(season), "round": str(round_num), "raceName": name,
        "date": date or f"{season}-03-01", "time": "15:00:00Z",
        "Circuit": {"circuitName": "Sakhir", "Location": {"locality": "Sakhir", "country": "Bahrain"}},
    }]}}}


def test_race_ids_not_reused_across_seasons(app):
    """Regression: id reuse must be scoped to (season, round) — a new season
    gets fresh *_<year> ids, otherwise its races would collide with last
    season's resolved pools."""
    with app.app_context():
        race_data_manager.save_races({"races": [{
            "id": "bahrain_2026", "name": "Bahrain Grand Prix", "round": 1,
            "date": "2026-03-01", "time": "15:00:00Z", "sessions": [],
        }]})
        # same-season refresh keeps the id
        out = race_data_manager.transform_api_data(_api_season(2026))
        assert out["races"][0]["id"] == "bahrain_2026"
        # new season must NOT reuse it
        out27 = race_data_manager.transform_api_data(_api_season(2027, date="2027-03-07"))
        assert out27["races"][0]["id"] != "bahrain_2026"
        assert out27["races"][0]["id"].endswith("_2027")
        race_data_manager.save_races({"races": []})


def test_maintenance_job_idles_when_season_over(app):
    """Season over: the 12h maintenance job schedules no race events (no
    notifications, no resolve attempts) — only the weekly refresh keeps
    ticking to detect a new season."""
    from app.event_manager import event_manager
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {"abu_dhabi_2026:Race": {"status": "closed", "user_bets": {}}}, "metadata": {}})
        event_manager._events = {}  # isolate
        event_manager.run_maintenance_job()
        assert event_manager.list_events() == []
        race_data_manager.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_archive_and_reset_on_new_season(app):
    """New season: bets are archived under the old year and the store resets."""
    from app.services import bet_service

    with app.app_context():
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        bet_service.place_bet("u1", "abu_dhabi_2026", ["ver", "ham", "lec"], "ver")
        assert bet_service.archive_and_reset("2026") is True
        assert bet_service.load_all()["race_bets"] == {}
        assert bet_service.list_archived_seasons() == ["2026"]
        # archive holds the old doc; nothing to archive anymore
        assert bet_service.archive_and_reset("2026") is False
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        bet_service._archive_store.save({})


def test_close_expired_with_empty_bets_store(app):
    """Regression: after archive-and-reset the bets store is empty — closing
    expired races must not crash on missing pools."""
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        assert bet_service.check_and_close_expired() >= 0  # no AttributeError
        race_data_manager.save_races({"races": []})


def test_archive_never_overwrites_existing_season(app):
    """Regression: a second archive_and_reset for the same year must NOT
    overwrite the real archived data with freshly created empty pools."""
    from app.services import bet_service

    with app.app_context():
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        bet_service.place_bet("u1", "abu_dhabi_2026", ["ver", "ham", "lec"], "ver")
        assert bet_service.archive_and_reset("2026") is True
        # simulate maintenance creating empty pools, then archiving again
        bet_service.save_all({"race_bets": {"x_2026:Race": {"status": "closed", "user_bets": {}}}, "metadata": {}})
        assert bet_service.archive_and_reset("2026") is False
        arch = bet_service._archive_store.load()["2026"]
        assert "abu_dhabi_2026:Race" in arch["race_bets"]  # original data intact
        assert "x_2026:Race" not in arch["race_bets"]
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        bet_service._archive_store.save({})


def test_no_empty_pools_created_at_season_end(app):
    """At season end, check_and_close_expired must not create empty pools."""
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        assert bet_service.check_and_close_expired() == 0
        assert bet_service.load_all()["race_bets"] == {}
        race_data_manager.save_races({"races": []})
