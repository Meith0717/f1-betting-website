"""
Pure scoring engine for F1 race predictions.

Scoring rules (max 8 points per race):
  - +1 per correct driver in the correct podium position
  - +1 per correct team in the correct podium position
  - +1 for correct fastest lap prediction
  - +1 bonus for perfect podium (all 3 drivers AND teams correct)
"""

from typing import Dict, List, Optional


class ScoringEngine:
    """Calculates points for user bets against actual race results."""

    def __init__(self, driver_teams: Dict[str, str]):
        """
        Args:
            driver_teams: Mapping of driver_id -> team_id
        """
        self.driver_teams = driver_teams

    @staticmethod
    def _driver_id(entry) -> Optional[str]:
        """Driver id from a bet entry — plain id (legacy bet) or
        {"driver": id, "team": ..., "points": n} (stored bet)."""
        if isinstance(entry, dict):
            return entry.get("driver")
        return entry

    def _team_id(self, entry) -> Optional[str]:
        """Team of a bet pick: the team snapshotted at bet time if present,
        else derived from the current driver_teams mapping (legacy bets)."""
        if isinstance(entry, dict) and entry.get("team"):
            return entry["team"]
        return self.driver_teams.get(self._driver_id(entry))

    def calculate(
        self, user_bet: Dict, actual_results: Dict
    ) -> Dict:
        """
        Calculate points for a single user bet.

        Args:
            user_bet: {"drivers": [driver_id, ...], "fastest_lap": driver_id}
            actual_results: {"results": [{"driverId": ..., "teamId": ...}, ...],
                              "overall_fastest_lap": {"driverId": ...}}

        Returns:
            {"total_points": int, "breakdown": {"position_1": int, ...}}
        """
        points = 0
        breakdown = {
            "position_1": 0,
            "position_2": 0,
            "position_3": 0,
            "fastest_lap": 0,
            "perfect_podium": 0,
        }

        actual_positions: List[Optional[str]] = []
        actual_teams: List[Optional[str]] = []
        for result in actual_results.get("results", [])[:3]:
            actual_positions.append(result.get("driverId"))
            actual_teams.append(result.get("teamId"))

        actual_fastest_lap = (
            actual_results.get("overall_fastest_lap", {}).get("driverId")
        )

        perfect_podium = True
        bet_entries = user_bet.get("drivers", [])
        bet_fastest_lap = self._driver_id(user_bet.get("fastest_lap"))

        for i in range(3):
            if i >= len(bet_entries):
                continue

            entry = bet_entries[i]
            bet_driver = self._driver_id(entry)
            if i >= len(actual_positions):
                perfect_podium = False
                continue

            actual_driver = actual_positions[i]
            actual_team = actual_teams[i]
            # Team as snapshotted on the bet — a driver who changed teams
            # mid-season no longer matches the race-time team, by design.
            bet_team = self._team_id(entry)

            driver_ok = bet_driver == actual_driver
            team_ok = bet_team is not None and bet_team == actual_team

            if driver_ok:
                points += 1
                breakdown[f"position_{i + 1}"] += 1

            if team_ok:
                points += 1
                breakdown[f"position_{i + 1}"] += 1

            if not (driver_ok and team_ok):
                perfect_podium = False

        if bet_fastest_lap and bet_fastest_lap == actual_fastest_lap:
            points += 1
            breakdown["fastest_lap"] = 1

        if perfect_podium and len(bet_entries) >= 3:
            points += 1
            breakdown["perfect_podium"] = 1

        return {"total_points": points, "breakdown": breakdown}

    @staticmethod
    def build_actual_results(
        top3_drivers: List[str],
        driver_teams: Dict[str, str],
        fastest_lap_driver: Optional[str] = None,
    ) -> Dict:
        """
        Build the actual_results dict expected by calculate() from raw driver IDs.

        Args:
            top3_drivers: List of 3 driver IDs in finishing order
            driver_teams: Mapping of driver_id -> team_id
            fastest_lap_driver: Optional driver ID for fastest lap

        Returns:
            Dict in the format expected by calculate()
        """
        results = {
            "results": [
                {
                    "driverId": d,
                    "teamId": driver_teams.get(d),
                }
                for d in top3_drivers
            ]
        }
        if fastest_lap_driver:
            results["overall_fastest_lap"] = {
                "driverId": fastest_lap_driver,
                "teamId": driver_teams.get(fastest_lap_driver),
            }
        return results
