"""Tests for RaceDataManager._merge_driver_lists (API driver/standings merge)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.race_data_manager import RaceDataManager


def _driver(driver_id, given="G", family="F", code="COD", number="1"):
    return {
        "driverId": driver_id,
        "givenName": given,
        "familyName": family,
        "code": code,
        "permanentNumber": number,
    }


def _standing(driver_id, constructor="team_x"):
    return {"Driver": _driver(driver_id), "Constructors": [{"constructorId": constructor}]}


def test_standings_driver_missing_from_driver_table_is_included():
    """Regression: the API DriverTable omits some race drivers (e.g. max_verstappen)."""
    drivers = [_driver("norris", "Lando", "Norris", "NOR", "4")]
    standings = [_standing("max_verstappen", "red_bull"), _standing("norris", "mclaren")]
    out = RaceDataManager._merge_driver_lists(drivers, standings)
    ids = {d["driverId"] for d in out}
    assert ids == {"max_verstappen", "norris"}
    ver = next(d for d in out if d["driverId"] == "max_verstappen")
    assert ver["teamId"] == "red_bull"
    assert ver["name"] == "G" and ver["surname"] == "F"


def test_driver_table_extras_kept_with_unknown_team():
    """Reserve/test drivers only present in the DriverTable must not be dropped."""
    drivers = [_driver("reserve_ron"), _driver("norris", code="NOR")]
    standings = [_standing("norris", "mclaren")]
    out = RaceDataManager._merge_driver_lists(drivers, standings)
    ids = {d["driverId"] for d in out}
    assert ids == {"norris", "reserve_ron"}
    res = next(d for d in out if d["driverId"] == "reserve_ron")
    assert res["teamId"] == "Unknown"
    # shared driver keeps the standings team, not Unknown
    nor = next(d for d in out if d["driverId"] == "norris")
    assert nor["teamId"] == "mclaren"


def test_standing_without_constructor_gets_unknown_team():
    standings = [{"Driver": _driver("solo"), "Constructors": []}]
    out = RaceDataManager._merge_driver_lists([], standings)
    assert out[0]["teamId"] == "Unknown"


def test_no_duplicates():
    drivers = [_driver("a"), _driver("b")]
    standings = [_standing("a"), _standing("b")]
    out = RaceDataManager._merge_driver_lists(drivers, standings)
    assert len(out) == 2


class TestNormalizeDriverIds:
    def test_legacy_id_in_results_and_fastest_lap(self):
        from app.services.resolution_service import ResolutionService

        results = {
            "results": [
                {"position": "1", "driverId": "max_verstappen"},
                {"position": "8", "driverId": "lindblad"},
            ],
            "overall_fastest_lap": {"driverId": "lindblad"},
        }
        out = ResolutionService._normalize_driver_ids(results)
        assert out["results"][1]["driverId"] == "arvid_lindblad"
        assert out["overall_fastest_lap"]["driverId"] == "arvid_lindblad"
        assert out["results"][0]["driverId"] == "max_verstappen"  # untouched

    def test_no_aliases_is_noop(self):
        from app.services.resolution_service import ResolutionService

        results = {"results": [{"position": "1", "driverId": "norris"}]}
        out = ResolutionService._normalize_driver_ids(results)
        assert out["results"][0]["driverId"] == "norris"
