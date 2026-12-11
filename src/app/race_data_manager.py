"""
Race data manager — race schedule, drivers, and canceled race tracking.

All persistence goes through SqliteStore (one document per store in the
SQLite database). Timezone helpers delegate to TimezoneUtils. F1 API
fetching is isolated in the fetch/transform methods.
"""

from datetime import datetime
from typing import Dict, List, Optional

import pytz

from .core import Database, SqliteStore
from .services.settings_service import settings_service
from .core.db import store_lock
from .core.logger import get_logger
from .timezone_utils import timezone_utils

logger = get_logger(__name__)


class RaceDataManager:
    """Manages F1 race, driver, and cancellation data stored in SQLite."""

    def __init__(self, db_path: str = None):
        db = Database(db_path)  # lazy — no file is created until first use
        self._races_store = SqliteStore("races", default={"races": []}, db=db)
        self._canceled_store = SqliteStore(
            "canceled", default={"canceled_race_ids": []}, db=db
        )
        self._drivers_store = SqliteStore("drivers", default={"drivers": []}, db=db)

    # -- Timezone delegation -------------------------------------------------

    def get_race_datetime(self, race: Dict) -> Optional[datetime]:
        return timezone_utils.get_race_datetime(race)

    def get_session_datetime(self, session: Dict) -> datetime:
        return timezone_utils.get_session_datetime(session)

    def add_timezone_info_to_race(self, race: Dict) -> Dict:
        return timezone_utils.add_timezone_info_to_race(race)

    def add_timezone_info_to_session(self, session: Dict) -> Dict:
        return timezone_utils.add_timezone_info_to_session(session)

    def add_timezone_info_to_races(self, races: List[Dict]) -> List[Dict]:
        return timezone_utils.add_timezone_info_to_races(races)

    # -- Races CRUD ---------------------------------------------------------

    def load_races(self) -> Dict:
        """Load races with canceled status merged in."""
        data = self._races_store.load()
        data.setdefault("races", [])
        return self._add_canceled_status(data)

    def save_races(self, data: Dict) -> None:
        self._races_store.save(data)

    def _add_canceled_status(self, races_data: Dict) -> Dict:
        canceled_ids = set(self.get_canceled_race_ids())
        for race in races_data.get("races", []):
            race["canceled"] = race.get("id") in canceled_ids
        return races_data

    def get_all_races(self) -> List[Dict]:
        return self.load_races().get("races", [])

    def get_race_by_id(self, race_id: str) -> Optional[Dict]:
        for race in self.get_all_races():
            if race.get("id") == race_id:
                return race
        return None

    def add_race(self, race_data: Dict) -> None:
        with store_lock():
            data = self.load_races()
            data.setdefault("races", []).append(race_data)
            self.save_races(data)

    # -- Race queries -------------------------------------------------------

    def _upcoming(self) -> List[Dict]:
        """Non-canceled races with a future race datetime, sorted ascending."""
        now = timezone_utils.utc_now()
        upcoming = []
        for race in self.get_all_races():
            if race.get("canceled"):
                continue
            dt = self.get_race_datetime(race)
            if dt and dt > now:
                upcoming.append(race)
        upcoming.sort(key=lambda r: self.get_race_datetime(r) or datetime.max.replace(tzinfo=pytz.UTC))
        return upcoming

    def get_next_race(self) -> Optional[Dict]:
        upcoming = self._upcoming()
        return upcoming[0] if upcoming else None

    def is_season_over(self) -> bool:
        """True when a schedule exists but no non-canceled race is upcoming.
        Derived from the race data — never stored, so it can't drift from
        the schedule. An empty schedule (fresh install) is NOT season over."""
        if not self.get_all_races():
            return False
        return self.get_next_race() is None

    @staticmethod
    def year_from_races(races: List[Dict]) -> Optional[str]:
        """Season year from race ids ('<slug>_<year>'), or None."""
        years = [
            r["id"].rsplit("_", 1)[-1]
            for r in races
            if r.get("id") and r["id"].rsplit("_", 1)[-1].isdigit()
        ]
        return max(years) if years else None

    def season(self) -> str:
        """The pinned season year (settings store); falls back to the stored
        schedule's year during migration, then to 'current' for the very
        first pull on a fresh install."""
        return settings_service.get_season() or self.year_from_races(self.get_all_races()) or "current"

    def get_season_year(self) -> Optional[str]:
        """The pinned season year, or None on a fresh install."""
        return settings_service.get_season() or self.year_from_races(self.get_all_races())

    def get_upcoming_races(self, limit: int = 5) -> List[Dict]:
        return self._upcoming()[:limit]

    def get_next_session(self) -> Optional[Dict]:
        now = timezone_utils.utc_now()
        all_sessions = []
        for race in self.get_all_races():
            if race.get("canceled"):
                continue
            for session in race.get("sessions", []):
                if session.get("date") is None:
                    continue
                if self.get_session_datetime(session) > now:
                    s = session.copy()
                    s.update({
                        "race_name": race.get("name"),
                        "race_id": race.get("id", "unknown"),
                        "country": race.get("country", "Unknown"),
                        "circuit": race.get("circuit", "Unknown Circuit"),
                    })
                    all_sessions.append(s)
        if all_sessions:
            return min(all_sessions, key=lambda x: self.get_session_datetime(x))
        return None

    # -- Canceled races -----------------------------------------------------

    def clear_schedule(self) -> None:
        """Delete the whole calendar (races, drivers, canceled) — used at
        season rollover. The weekly refresh re-pulls the new season's data."""
        with store_lock():
            self.save_races({"races": []})
            self.save_drivers({"drivers": []})
            self.set_canceled_race_ids([])
        logger.info("Race schedule and drivers cleared for the new season")

    def get_canceled_race_ids(self) -> List[str]:
        return self._canceled_store.load().get("canceled_race_ids", [])

    def set_canceled_race_ids(self, race_ids: List[str]) -> bool:
        self._canceled_store.save({"canceled_race_ids": race_ids})
        return True

    def cancel_race(self, race_id: str) -> bool:
        if not race_id:
            return False
        with store_lock():
            ids = self.get_canceled_race_ids()
            if race_id not in ids:
                ids.append(race_id)
                return self.set_canceled_race_ids(ids)
        return True

    def uncancel_race(self, race_id: str) -> bool:
        if not race_id:
            return False
        with store_lock():
            ids = self.get_canceled_race_ids()
            if race_id in ids:
                ids.remove(race_id)
                return self.set_canceled_race_ids(ids)
        return True

    # -- Drivers ------------------------------------------------------------

    def load_drivers(self) -> Dict:
        return self._drivers_store.load()

    def save_drivers(self, data: Dict) -> bool:
        self._drivers_store.save(data)
        return True

    def get_all_drivers(self) -> List[Dict]:
        return self.load_drivers().get("drivers", [])

    def get_driver_teams(self) -> Dict[str, str]:
        """driver_id -> team_id."""
        return {
            d["driverId"]: d["teamId"]
            for d in self.get_all_drivers()
            if d.get("driverId") and d.get("teamId")
        }

    def get_driver_short_names(self) -> Dict[str, str]:
        """driver_id -> shortName."""
        return {
            d["driverId"]: d["shortName"]
            for d in self.get_all_drivers()
            if d.get("driverId") and d.get("shortName")
        }

    # -- F1 API (Jolpica / Ergast-compatible, api.jolpi.ca) -------------------

    API_BASE = "https://api.jolpi.ca/ergast/f1"
    # Custom User-Agent required by the Jolpica API ToS
    API_HEADERS = {"User-Agent": "F1BettingApp/1.0 (https://github.com/Meith0717/f1-betting-website)"}

    # Ergast session key -> our session type label (main race uses top-level date/time)
    _SESSION_MAP = [
        ("FirstPractice", "FP1"),
        ("SecondPractice", "FP2"),
        ("ThirdPractice", "FP3"),
        ("SprintQualifying", "Sprint Qualifying"),
        ("Sprint", "Sprint Race"),
        ("Qualifying", "Qualifying"),
    ]

    def fetch_f1_api_data(self) -> Optional[Dict]:
        try:
            import requests
            resp = requests.get(f"{self.API_BASE}/{self.season()}.json", timeout=10, headers=self.API_HEADERS)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.error("Error fetching F1 API data: %s", e)
            return None

    def transform_api_data(self, api_data: Dict) -> Dict:
        """Transform Ergast-format season schedule into our race format.

        Reuses existing race IDs (matched by season+round, season taken from the
        stored race date) so stored bets keep pointing at the right race across
        API updates — but a NEW season must get fresh ids, never reuse last
        season's (their pools are already resolved).
        """
        existing = {
            (r.get("round"), str(r.get("date", ""))[:4]): r.get("id")
            for r in self.get_all_races()
        }
        races = []
        for api_race in api_data.get("MRData", {}).get("RaceTable", {}).get("Races", []):
            sessions = []
            for key, label in self._SESSION_MAP:
                sd = api_race.get(key)
                if sd and sd.get("date"):
                    sessions.append({
                        "type": label,
                        "date": sd["date"],
                        "time": sd.get("time", "00:00:00Z"),
                    })

            # Main race datetime comes from the top-level date/time fields
            if not api_race.get("date"):
                continue
            race_session = {
                "type": "Race",
                "date": api_race["date"],
                "time": api_race.get("time", "00:00:00Z"),
            }
            sessions.append(race_session)

            circuit = api_race.get("Circuit", {})
            location = circuit.get("Location", {})
            season = api_race.get("season", "")
            slug = "".join(c if c.isalnum() else "_" for c in api_race.get("raceName", "race").lower())
            slug = "_".join(filter(None, slug.split("_")))
            round_num = int(api_race.get("round", 0))

            races.append({
                "id": existing.get((round_num, season)) or f"{slug}_{season}",
                "name": api_race.get("raceName"),
                "country": location.get("country", "Unknown"),
                "circuit": circuit.get("circuitName", "Unknown"),
                "sessions": sessions,
                "round": int(api_race.get("round", 0)),
                "city": location.get("locality"),
                "date": race_session["date"],
                "time": race_session["time"],
            })

        return {"races": races}

    def fetch_season_schedule(self, year: str) -> Optional[List[Dict]]:
        """Pull and transform one season's calendar WITHOUT saving it — lets the
        caller decide (season switch) before the stored schedule changes."""
        try:
            import requests
            resp = requests.get(f"{self.API_BASE}/{year}.json", timeout=10, headers=self.API_HEADERS)
            resp.raise_for_status()
            api_data = resp.json()
        except Exception as e:
            logger.error("Error fetching F1 API data for %s: %s", year, e)
            return None
        return self.transform_api_data(api_data).get("races", [])

    def update_races_from_api(self) -> bool:
        """Refresh the pinned season's schedule from the API and save it."""
        api_data = self.fetch_f1_api_data()
        if not api_data:
            return False
        with store_lock():
            new_races = self.transform_api_data(api_data).get("races", [])
            self.save_races({"races": new_races})
            if not settings_service.get_season():
                year = self.year_from_races(new_races)
                if year:
                    settings_service.set_season(year)
                    logger.info("Pinned season to %s on first pull", year)
        return True

    # -- F1 API: drivers ----------------------------------------------------

    def fetch_drivers_api_data(self) -> Optional[Dict]:
        """Fetch drivers + driver standings (for team mapping) and merge them."""
        try:
            import requests
            drivers_resp = requests.get(f"{self.API_BASE}/{self.season()}/drivers.json", timeout=10, headers=self.API_HEADERS)
            drivers_resp.raise_for_status()
            standings_resp = requests.get(f"{self.API_BASE}/{self.season()}/driverStandings.json", timeout=10, headers=self.API_HEADERS)
            standings_resp.raise_for_status()

            drivers = drivers_resp.json().get("MRData", {}).get("DriverTable", {}).get("Drivers", [])
            standings = (
                standings_resp.json()
                .get("MRData", {}).get("StandingsTable", {})
                .get("StandingsLists", [{}])[0]
                .get("DriverStandings", [])
            )
            return {"drivers": self._merge_driver_lists(drivers, standings)}
        except Exception as e:
            logger.error("Error fetching drivers from API: %s", e)
            return None

    @staticmethod
    def _merge_driver_lists(drivers: List[Dict], standings: List[Dict]) -> List[Dict]:
        """Merge the API driver table with the driver standings.

        The DriverTable endpoint alone is unreliable: it omits some current
        race drivers (e.g. max_verstappen) while listing reserve/test drivers.
        The standings carry the canonical driverIds used in race results plus
        the team, so they are the base; DriverTable-only entries are appended
        with team "Unknown".
        """
        def entry(d: Dict, team_id: str) -> Dict:
            return {
                "driverId": d.get("driverId"),
                "name": d.get("givenName", ""),
                "surname": d.get("familyName", ""),
                "shortName": d.get("code", ""),
                "number": d.get("permanentNumber", "N/A"),
                "teamId": team_id,
            }

        out = []
        seen = set()
        for s in standings:
            d = s.get("Driver", {})
            team = s["Constructors"][0]["constructorId"] if s.get("Constructors") else "Unknown"
            out.append(entry(d, team))
            seen.add(d.get("driverId"))
        for d in drivers:
            if d.get("driverId") not in seen:
                out.append(entry(d, "Unknown"))
                seen.add(d.get("driverId"))
        return out

    def update_drivers_from_api(self) -> bool:
        api_data = self.fetch_drivers_api_data()
        if not api_data:
            return False
        with store_lock():
            return self.save_drivers(api_data)


race_data_manager = RaceDataManager()
