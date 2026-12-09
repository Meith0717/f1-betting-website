#!/usr/bin/env python3
"""
Integration test for the F1 Betting scoring system.
Tests the ScoringEngine with actual data files and real-world scenarios.
"""

import sys
import os
import json
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.scoring import ScoringEngine


def test_with_real_data():
    """Test the scoring system with the real dev database (app.db)."""
    import sqlite3

    data_dir = os.path.join(os.path.dirname(__file__), "..", "app", "data")
    db_file = os.path.join(data_dir, "app.db")

    if not os.path.exists(db_file):
        pytest.skip("app.db not found — start the dev server once (./build.sh) to create it")

    def load_store(name):
        conn = sqlite3.connect(db_file)
        try:
            row = conn.execute("SELECT doc FROM stores WHERE name = ?", (name,)).fetchone()
        finally:
            conn.close()
        return json.loads(row[0]) if row else {}

    driver_data = load_store("drivers")
    race_results_data = load_store("race_results")

    driver_teams = {}
    for driver in driver_data.get("drivers", []):
        driver_id = driver.get("driverId")
        team_id = driver.get("teamId")
        if driver_id and team_id:
            driver_teams[driver_id] = team_id

    if not driver_teams or not race_results_data:
        pytest.skip("app.db stores are empty — run update-drivers / update-races first")

    engine = ScoringEngine(driver_teams)

    test_race_id = list(race_results_data.keys())[0]
    test_results = race_results_data[test_race_id]

    # Build actual results from real data
    actual = ScoringEngine.build_actual_results(
        [r["driverId"] for r in test_results["results"][:3]],
        driver_teams,
        test_results.get("overall_fastest_lap", {}).get("driverId"),
    )

    # Perfect podium test
    perfect_bet = {
        "drivers": [r["driverId"] for r in test_results["results"][:3]],
        "fastest_lap": test_results["overall_fastest_lap"]["driverId"],
    }
    result = engine.calculate(perfect_bet, actual)
    assert result["total_points"] == 8, f"Perfect podium should give 8 pts, got {result['total_points']}"

    # Edge case: empty bet
    empty_bet = {"drivers": [], "fastest_lap": "ver"}
    result = engine.calculate(empty_bet, actual)
    assert result["total_points"] >= 0

    # Edge case: missing fastest lap in bet
    no_fl_bet = {"drivers": [r["driverId"] for r in test_results["results"][:3]], "fastest_lap": None}
    result = engine.calculate(no_fl_bet, actual)
    assert result["total_points"] == 7  # 6 for podium + 1 bonus, no FL point


if __name__ == "__main__":
    test_with_real_data()
    print("Integration test passed!")
