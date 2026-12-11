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


def test_race_push_job_idles_when_season_over(app):
    """Season over: the 12h race push job schedules no race events (no
    notifications, no resolve attempts) — only the weekly refresh keeps
    ticking to detect a new season."""
    from app.event_manager import event_manager
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {"abu_dhabi_2026:Race": {"status": "closed", "user_bets": {}}}, "metadata": {}})
        event_manager._events = {}  # isolate
        event_manager.run_race_push_job()
        assert event_manager.list_events() == []
        race_data_manager.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_switch_season_archives_resets_and_pins(app, monkeypatch):
    """Season over + switch: bets archived, bets doc cleared (incl. stale empty
    pools), schedule cleared, pin incremented. A second switch is a no-op."""
    from app.services import bet_service, archive_service
    from app.services.settings_service import settings_service
    from app.race_data_manager import race_data_manager as rdm

    with app.app_context():
        settings_service._store.save({"season": "2026", "mail": {}})
        rdm.save_races({"races": [_race("abu_dhabi_2026", -5)]})  # past -> not upcoming
        bet_service.save_all({"race_bets": {"x_2026:Race": {"status": "closed", "user_bets": {}}}, "metadata": {}})
        bet_service.place_bet("u1", "abu_dhabi_2026", ["ver", "ham", "lec"], "ver")
        # resolve the pool so it is archived
        data = bet_service.load_all()
        data["race_bets"]["abu_dhabi_2026:Race"]["status"] = "resolved"
        data["race_bets"]["abu_dhabi_2026:Race"]["resolved_at"] = "2026-12-08T00:00:00+00:00"
        for ub in data["race_bets"]["abu_dhabi_2026:Race"]["user_bets"].values():
            ub["points_awarded"] = 4
        bet_service.save_all(data)
        monkeypatch.setattr(rdm, "fetch_season_schedule", lambda year: None)  # no 2027 data yet
        assert bet_service.switch_season() == "opened"
        assert bet_service.load_all()["race_bets"] == {}
        assert rdm.get_all_races() == []           # season data cleared
        assert settings_service.get_season() == "2027"
        assert archive_service.get_season_years() == ["2026"]  # archived under old year
        # second switch on empty schedule -> no-op (no double jump)
        assert bet_service.switch_season() == "no-new-data"
        assert settings_service.get_season() == "2027"
        archive_service._store.save({"seasons": {}})
        settings_service._store.save({"season": None, "mail": {}})
        rdm.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_close_expired_with_empty_bets_store(app):
    """Regression: after archive-and-reset the bets store is empty — closing
    expired races must not crash on missing pools."""
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        assert bet_service.check_and_close_expired() >= 0  # no AttributeError
        race_data_manager.save_races({"races": []})


def test_no_empty_pools_created_at_season_end(app):
    """At season end, check_and_close_expired must not create empty pools."""
    from app.services import bet_service

    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        assert bet_service.check_and_close_expired() == 0
        assert bet_service.load_all()["race_bets"] == {}
        race_data_manager.save_races({"races": []})


def test_clear_schedule_wipes_calendar(app):
    """Manual season reset also deletes races, drivers and canceled ids."""
    with app.app_context():
        race_data_manager.save_races({"races": [_race("abu_dhabi_2026", -5)]})
        from app.race_data_manager import race_data_manager as rdm
        rdm.save_drivers({"drivers": [{"driverId": "ver", "teamId": "red_bull"}]})
        rdm.set_canceled_race_ids(["abu_dhabi_2026"])
        rdm.clear_schedule()
        assert rdm.get_all_races() == []
        assert rdm.load_drivers()["drivers"] == []
        assert rdm.get_canceled_race_ids() == []
        assert rdm.is_season_over() is False  # empty schedule is not "season over"


def test_maintenance_job_notifies_admins_when_new_season_pulled(app, monkeypatch):
    """Weekly maintenance job: empty schedule + successful pull of the pinned
    season -> admin push notification fires exactly once."""
    from app.event_manager import event_manager
    from app.race_data_manager import race_data_manager as rdm
    from app.services.settings_service import settings_service
    from app.services import notification_service

    with app.app_context():
        settings_service._store.save({"season": "2027", "mail": {}})
        rdm.save_races({"races": []})  # empty after a manual switch
        sent = []
        monkeypatch.setattr(notification_service, "send_admin_notification",
                            lambda title, body, url="/admin/races": sent.append(title) or True)
        monkeypatch.setattr(rdm, "update_races_from_api", lambda: rdm.save_races({"races": [
            {"id": "bahrain_gp_2027", "name": "Bahrain GP", "round": 1, "date": "2027-03-01", "time": "15:00:00Z", "sessions": []}]}) or True)
        monkeypatch.setattr(rdm, "update_drivers_from_api", lambda: False)
        event_manager.run_maintenance_job()
        assert len(sent) == 1 and "2027" in sent[0]
        # second run with data already present -> no notification
        event_manager.run_maintenance_job()
        assert len(sent) == 1
        settings_service._store.save({"season": None, "mail": {}})
        rdm.save_races({"races": []})
