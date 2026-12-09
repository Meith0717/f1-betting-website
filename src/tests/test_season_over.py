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
