"""
Race resolution service.

Handles resolving races (manual entry or F1 API fetch), calculating points
via the ScoringEngine, and updating user scores. Extracted from the
monolithic BettingManager.resolve_* methods.
"""

import json
from datetime import timedelta
from typing import Dict, List, Optional

from ..core.db import store_lock
from ..core.logger import get_logger
from ..core.scoring import ScoringEngine
from ..timezone_utils import timezone_utils

logger = get_logger(__name__)

# Legacy API driverIds mapped to the ids the current API (and drivers.json) use.
# Cached results fetched earlier may still carry the old ids.
DRIVER_ID_ALIASES = {
    "lindblad": "arvid_lindblad",
}


class ResolutionService:
    """Resolves races and awards points to users."""

    def __init__(
        self,
        bet_service=None,
        race_manager=None,
    ):
        self._bet_service = bet_service
        self._race_manager = race_manager
        self._scoring: Optional[ScoringEngine] = None

    def set_dependencies(self, bet_service, race_manager) -> None:
        """Inject dependencies after construction to avoid circular imports."""
        self._bet_service = bet_service
        self._race_manager = race_manager
        self._scoring = ScoringEngine(self._load_driver_teams())

    def _load_driver_teams(self) -> Dict[str, str]:
        """Build driver_id -> team_id mapping from the drivers store."""
        if not self._race_manager:
            return {}
        teams = {}
        for d in self._race_manager.load_drivers().get("drivers", []):
            did, tid = d.get("driverId"), d.get("teamId")
            if did and tid:
                teams[did] = tid
        return teams

    def refresh_driver_teams(self) -> None:
        """Rebuild the scoring engine's driver team mapping."""
        self._scoring = ScoringEngine(self._load_driver_teams())

    def set_driver_teams(self, teams: Dict[str, str]) -> None:
        """Override the driver team mapping (used by tests)."""
        self._scoring = ScoringEngine(teams)

    # -- Resolution ---------------------------------------------------------

    def resolve_with_results(
        self,
        race_id: str,
        top3_drivers: List[str],
        fastest_lap_driver: Optional[str] = None,
        session: str = "Race",
        top3_teams: Optional[List[Optional[str]]] = None,
    ) -> Dict[str, dict]:
        """
        Resolve a session of a race given the actual top-3 drivers and fastest lap.

        top3_teams: race-time constructor per podium driver (from the results
        API), parallel to top3_drivers. Falls back to the drivers store mapping.

        Returns:
            {username: {"total": int, "breakdown": {...}}}
        """
        if len(top3_drivers) != 3:
            logger.warning("Invalid results for %s/%s: %d drivers", race_id, session, len(top3_drivers))
            return {}

        if not self._scoring:
            self.refresh_driver_teams()

        teams = self._scoring.driver_teams
        if top3_teams is None:
            top3_teams = [teams.get(d) for d in top3_drivers]
        actual = {
            "results": [
                {"driverId": d, "teamId": t}
                for d, t in zip(top3_drivers, top3_teams)
            ],
        }
        if fastest_lap_driver:
            actual["overall_fastest_lap"] = {"driverId": fastest_lap_driver}

        key = self._bet_service.bet_key(race_id, session)
        with store_lock():
            data = self._bet_service.load_all()
            entry = data["race_bets"].get(key, {})
            user_bets = entry.get("user_bets", {})

            summary = {}
            for user_id, bet in user_bets.items():  # pools key off the stable user id
                result = self._scoring.calculate(bet, actual)
                bd = result["breakdown"]
                # Enrich the stored bet in place: points live next to each pick
                # (drivers/fastest_lap become {driver, points} objects) instead of
                # a separate points_breakdown dict. Idempotent on re-resolve.
                bet["drivers"] = [
                    {
                        "driver": ScoringEngine._driver_id(d),
                        "team": (d.get("team") if isinstance(d, dict) else None) or teams.get(ScoringEngine._driver_id(d)),
                        "points": bd.get(f"position_{i + 1}", 0),
                    }
                    for i, d in enumerate(bet.get("drivers", []))
                ]
                fl = bet.get("fastest_lap")
                bet["fastest_lap"] = (
                    {"driver": ScoringEngine._driver_id(fl), "points": bd.get("fastest_lap", 0)}
                    if fl else None
                )
                bet["perfect_podium"] = bd.get("perfect_podium", 0)
                bet["points_awarded"] = result["total_points"]
                bet.pop("points_breakdown", None)
                entry["user_bets"][user_id] = bet
                summary[user_id] = result

            # Mark the session pool as resolved and store the official results
            # (top 3 + fastest lap only) beside the user_bets — no separate cache
            if key in data["race_bets"]:
                data["race_bets"][key]["status"] = "resolved"
                data["race_bets"][key]["resolved_at"] = timezone_utils.now_iso()
                data["race_bets"][key]["results"] = {
                    "top3": [
                        {"driver": d, "team": t}
                        for d, t in zip(top3_drivers, top3_teams)
                    ],
                    "fastest_lap": (
                        {"driver": fastest_lap_driver} if fastest_lap_driver else None
                    ),
                }

            self._bet_service.save_all(data)
        # Scores are not stored on users — the leaderboard derives them from
        # the points_awarded values just written into the bets.

        return summary

    def recalculate_all(self) -> int:
        """Re-resolve every resolved pool from its stored results (e.g. after an
        FIA correction changed a race result). Returns the number of pools
        recalculated. Does not touch the API — uses the stored 'results'."""
        if not self._scoring:
            self.refresh_driver_teams()
        data = self._bet_service.load_all()
        count = 0
        for key, pool in data.get("race_bets", {}).items():
            res = pool.get("results") or {}
            top3 = res.get("top3") or []
            if pool.get("status") != "resolved" or len(top3) < 3:
                continue
            race_id, _, session = key.partition(":")
            self.resolve_with_results(
                race_id,
                [e["driver"] for e in top3],
                (res.get("fastest_lap") or {}).get("driver"),
                session=session or "Race",
                top3_teams=[e.get("team") for e in top3],
            )
            count += 1
        if count:
            logger.info("Recalculated points for %d resolved pools", count)
        return count

    # -- F1 API integration -------------------------------------------------

    def fetch_from_api(self, race_id: str) -> Optional[Dict]:
        """Fetch race results from Jolpica (api.jolpi.ca).

        Results are not cached separately: on a successful resolve only the
        top 3 + fastest lap are stored in the bet pool (see resolve_with_results).
        Failures/empty responses are never persisted, so a transient error does
        not block future resolution attempts."""
        import requests

        if not self._race_manager:
            return None

        race = self._race_manager.get_race_by_id(race_id)
        if not race or not race.get("round"):
            logger.error("Cannot fetch results for %s: missing race/round", race_id)
            return None

        year = race_id.rsplit("_", 1)[-1]
        url = f"https://api.jolpi.ca/ergast/f1/{year}/{race['round']}/results.json"
        logger.info("Fetching race results from %s", url)

        try:
            resp = requests.get(
                url, timeout=10,
                headers={"User-Agent": "F1BettingApp/1.0 (https://github.com/Meith0717/f1-betting-website)"},
            )
            if resp.status_code != 200:
                logger.error("API returned %s for %s", resp.status_code, race_id)
                return None
            transformed = self._transform(resp.json(), race_id, url)
            if not transformed.get("results"):
                logger.error("No results in API response for %s", race_id)
                return None
            return transformed
        except Exception as e:
            logger.error("Error fetching results for %s: %s", race_id, e)
            return None

    def get_pool_results(self, race_id: str, session: str = "Race") -> Optional[Dict]:
        """The stored top-3 + fastest-lap results of a resolved pool, or None."""
        if not self._bet_service:
            return None
        key = self._bet_service.bet_key(race_id, session)
        entry = self._bet_service.load_all().get("race_bets", {}).get(key, {})
        if entry.get("status") != "resolved":
            return None
        return entry.get("results") or None

    @staticmethod
    def _normalize_driver_ids(results: Dict) -> Dict:
        """Map legacy driverIds to the current canonical ones (see DRIVER_ID_ALIASES)."""
        changed = False
        for r in results.get("results", []):
            old = r.get("driverId")
            if old in DRIVER_ID_ALIASES:
                r["driverId"] = DRIVER_ID_ALIASES[old]
                changed = True
        fl = results.get("overall_fastest_lap") or {}
        if fl.get("driverId") in DRIVER_ID_ALIASES:
            fl["driverId"] = DRIVER_ID_ALIASES[fl["driverId"]]
            changed = True
        if changed:
            logger.info("Normalized legacy driverIds in cached results")
        return results

    @staticmethod
    def _position(r: Dict):
        """Numeric finishing position, or None for NC/DNF/'-' entries."""
        try:
            return int(r.get("position"))
        except (TypeError, ValueError):
            return None

    @classmethod
    def classified_results(cls, results: Optional[Dict]) -> List[Dict]:
        """Classified finishers sorted by numeric position (NC/DNF skipped).

        Never trust the raw array order of API results.
        """
        return sorted(
            (r for r in (results or {}).get("results", []) if cls._position(r) is not None),
            key=cls._position,
        )

    def resolve_from_api(self, race_id: str, session: str = "Race") -> bool:
        """Resolve a session of a race using F1 API results. On the transition to
        'resolved', announce the results once (recent races only)."""
        results = self.fetch_from_api(race_id)
        if not results or len(results.get("results", [])) < 3:
            logger.error("Insufficient results for %s", race_id)
            return False
        results = self._normalize_driver_ids(results)

        classified = [r for r in self.classified_results(results) if r.get("driverId")][:3]
        top3 = [r["driverId"] for r in classified]
        if len(top3) < 3:
            return False
        # Race-time constructor straight from the results API
        top3_teams = [r.get("teamId") for r in classified]

        fl = None
        if results.get("overall_fastest_lap"):
            fl = results["overall_fastest_lap"].get("driverId")

        data = self._bet_service.load_all()
        entry = data.get("race_bets", {}).get(self._bet_service.bet_key(race_id, session), {})
        was_resolved = entry.get("status") == "resolved"

        summary = self.resolve_with_results(
            race_id, top3, fl, session=session, top3_teams=top3_teams
        )
        if not was_resolved:
            self._notify_results_if_recent(race_id)
        return True  # resolved (even if no bets)

    def _notify_results_if_recent(self, race_id: str) -> None:
        """Send the results notification at the resolve transition — but only for
        recent races, so backfilled resolutions (app was down) stay silent."""
        from .notification_service import notification_service

        race = self._race_manager.get_race_by_id(race_id) if self._race_manager else None
        race_dt = self._race_manager.get_race_datetime(race) if race else None
        if race_dt and timezone_utils.utc_now() - race_dt <= timedelta(hours=24):
            notification_service.send_results_notification(
                race_id, race.get("name", race_id) if race else race_id
            )

    def _transform(self, api_response: Dict, race_id: str, api_url: str) -> Dict:
        """Transform Ergast-format results response into our standard format."""
        try:
            raw = (
                api_response.get("MRData", {})
                .get("RaceTable", {})
                .get("Races", [{}])[0]
                .get("Results", [])
            )

            results = []
            for r in raw:
                driver = r.get("Driver", {})
                constructor = r.get("Constructor", {})
                fl = r.get("FastestLap", {})
                fl_time = fl.get("Time", {}).get("time") if fl else None
                entry = {
                    "position": r.get("position"),
                    "driverId": driver.get("driverId"),
                    "driverName": f"{driver.get('givenName', '')} {driver.get('familyName', '')}".strip(),
                    "driverNumber": r.get("number"),
                    "teamId": constructor.get("constructorId"),
                    "points": r.get("points", 0),
                    "fastLapTime": fl_time,
                    "fastLapRank": fl.get("rank") if fl else None,
                }
                results.append(entry)

            # Overall fastest lap = the rank-1 FastestLap entry
            fl_driver, fl_time = None, None
            for r in results:
                if r.get("fastLapRank") == "1":
                    fl_driver = r["driverId"]
                    fl_time = r.get("fastLapTime")
                    break
            if fl_driver is None:
                for r in results:
                    if r.get("fastLapTime") and (fl_time is None or r["fastLapTime"] < fl_time):
                        fl_time = r["fastLapTime"]
                        fl_driver = r["driverId"]

            out = {
                "fetched_at": timezone_utils.now_iso(),
                "api_url": api_url,
                "race_id": race_id,
                "results": results,
            }
            if fl_driver:
                out["overall_fastest_lap"] = {"driverId": fl_driver, "time": fl_time}
            return out

        except Exception as e:
            logger.error("Error transforming results for %s: %s", race_id, e)
            return {"race_id": race_id, "results": [], "error": str(e)}


# Singleton — dependencies injected after construction
resolution_service = ResolutionService()
