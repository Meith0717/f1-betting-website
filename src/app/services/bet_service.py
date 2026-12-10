"""
Bet lifecycle service: placement, retrieval, closure, and eligibility checks.

Extracted from the monolithic BettingManager. Handles only the bet data
itself — scoring lives in core/scoring.py, resolution in resolution_service.py.
"""

from datetime import timedelta
from typing import Dict, List, Optional

from ..core import SqliteStore
from ..core.db import store_lock
from ..core.logger import get_logger
from ..timezone_utils import timezone_utils
from .archive_service import archive_service

logger = get_logger(__name__)


class BetService:
    """Manages bet storage and lifecycle.

    Flat layout: race_bets is keyed directly by pool key "<race_id>:<session>"
    (race_id = the weekend; session = "Race", "Sprint", …). Every pool is
    self-contained and handled identically:
    {status, resolved_at?, user_bets: {username: bet}}. Results notifications
    fire once at the transition to 'resolved' — no separate flag is stored.
    """

    DEFAULT_SESSION = "Race"

    def __init__(self, store: SqliteStore = None, race_manager=None):
        self._store = store or SqliteStore(
            "bets",
            default={
                "race_bets": {},
                "metadata": {"created_at": timezone_utils.now_iso(), "version": "1.0"},
            },
        )
        self._race_manager = race_manager  # injected to avoid circular import
        self._user_service = None  # injected: username <-> stable user id

    def reset_for_new_season(self) -> bool:
        """Archive all bets, then delete them at season rollover — each season
        starts at 0 points. The archive keeps per-weekend totals per user id
        (immutable per season); the app.db file itself remains the full backup.
        Returns False when already empty."""
        with store_lock():
            data = self.load_all()
            if not data.get("race_bets"):
                return False
            races = self._race_manager.get_all_races() if self._race_manager else []
            archive_service.archive_from_bets(data, races)
            self.save_all({
                "race_bets": {},
                "metadata": {"created_at": timezone_utils.now_iso(), "version": "1.0"},
            })
        logger.info("Bets archived and store reset for the new season")
        return True

    def set_race_manager(self, race_manager) -> None:
        """Inject the race manager (called after both are constructed)."""
        self._race_manager = race_manager

    def switch_season(self) -> str:
        """The ONE season-switch action. All conditions must hold before anything
        is archived: no race upcoming AND new calendar data with a different,
        unarchived season year. Only then are the old bets archived (immutable)
        and the live bets deleted. Otherwise nothing is touched.
        Returns 'blocked' (race upcoming), 'opened' (switch done), or
        'no-new-data' (nothing archived).
        """
        rm = self._race_manager
        if rm and rm.get_next_race() is not None:
            return "blocked"
        old_year = rm.get_season_year() if rm else None
        old_races = rm.get_all_races() if rm else []  # headers for the archive, before the pull replaces them
        if rm:
            rm.update_races_from_api()
        new_year = rm.get_season_year() if rm else None
        if not new_year or new_year == old_year or archive_service.has_season(new_year):
            return "no-new-data"
        # new season available -> archive old bets under the old year, then clear
        with store_lock():
            data = self.load_all()
            if data.get("race_bets"):
                archive_service.archive_from_bets(data, old_races)
                self.save_all({
                    "race_bets": {},
                    "metadata": {"created_at": timezone_utils.now_iso(), "version": "1.0"},
                })
        logger.info("Season switched to %s — old season %s archived, bets reset", new_year, old_year)
        return "opened"

    def set_user_service(self, user_service) -> None:
        """Inject the user service (to resolve username <-> stable user id)."""
        self._user_service = user_service

    def _uid(self, username: str) -> str:
        """Stable user id for a username; falls back to the username itself
        when no user service is wired (pre-backfill data)."""
        if self._user_service:
            uid = self._user_service.id_of(username)
            if uid:
                return uid
        return username

    # -- Raw data access ----------------------------------------------------

    def load_all(self) -> Dict:
        """Load the full bets data structure."""
        data = self._store.load()
        data.setdefault("race_bets", {})
        data.setdefault("metadata", {})
        return data

    def save_all(self, data: Dict) -> None:
        self._store.save(data)

    # -- Pool accessors -------------------------------------------------------

    @staticmethod
    def bet_key(race_id: str, session: str = DEFAULT_SESSION) -> str:
        """Pool key for a session — always '<race_id>:<session>' (race_id is
        the weekend id, so the key always names the session)."""
        return f"{race_id}:{session}"

    @staticmethod
    def race_id_of(key: str) -> str:
        """Race (weekend) id behind a pool key."""
        return key.partition(":")[0]

    def _pool(self, data: Dict, key: str) -> Dict:
        return data["race_bets"].setdefault(key, {"status": "active", "user_bets": {}})

    # -- Bet queries --------------------------------------------------------

    def get_user_bets(self, username: str) -> Dict[str, dict]:
        """Get all bets for a user, keyed by pool key (race_id[:session])."""
        uid = self._uid(username)
        result = {}
        for key, pool in self.load_all()["race_bets"].items():
            user_bets = pool.get("user_bets", {})
            if uid in user_bets:
                result[key] = user_bets[uid]
        return result

    def get_race_status(self, race_id: str, session: str = DEFAULT_SESSION) -> Optional[str]:
        """Get the status of a session's bet pool ('active', 'closed', 'resolved')."""
        data = self.load_all()
        return data["race_bets"].get(self.bet_key(race_id, session), {}).get("status")

    # -- Bet mutation -------------------------------------------------------

    def place_bet(
        self, username: str, race_id: str, drivers: List[str], fastest_lap: str,
        session: str = DEFAULT_SESSION,
    ) -> bool:
        """Place (or overwrite) a bet on a session. Validates 3 unique drivers + fastest lap."""
        if len(drivers) != 3 or len(set(drivers)) != 3 or not fastest_lap:
            logger.warning(
                "Invalid bet from %s on %s/%s: drivers=%s, fastest_lap=%s",
                username, race_id, session, drivers, fastest_lap,
            )
            return False

        with store_lock():
            data = self.load_all()
            entry = self._pool(data, self.bet_key(race_id, session))
            # Uniform shape from the start: every pick carries its team (snapshot at
            # bet time, so a mid-season team change can't corrupt the scoring later)
            # and points (0 until the pool is resolved — the pool's status tells
            # whether they are real).
            teams = self._race_manager.get_driver_teams() if self._race_manager else {}
            entry["user_bets"][self._uid(username)] = {
                "drivers": [{"driver": d, "team": teams.get(d), "points": 0} for d in drivers],
                "fastest_lap": {"driver": fastest_lap, "points": 0},
                "perfect_podium": 0,
                "points_awarded": 0,
                "created_at": timezone_utils.now_iso(),
            }
            self.save_all(data)
        # Log the stable id, never the username (deleted accounts leave no name in logs)
        logger.info(
            "Bet placed: user %s on %s/%s - %s (FL: %s)",
            self._uid(username), race_id, session, drivers, fastest_lap,
        )
        return True

    def _drop_empty(self, data: Dict, key: str) -> None:
        """Remove an empty active pool (never closed/resolved history)."""
        entry = data["race_bets"].get(key)
        if entry is not None and not entry.get("user_bets") and entry.get("status") == "active":
            del data["race_bets"][key]

    def remove_bet(self, username: str, race_id: str, session: str = DEFAULT_SESSION) -> bool:
        """Remove a user's bet from a session pool. Cleans up empty pools."""
        uid = self._uid(username)
        with store_lock():
            data = self.load_all()
            key = self.bet_key(race_id, session)
            entry = data["race_bets"].get(key)
            if not entry or uid not in entry.get("user_bets", {}):
                return False

            del entry["user_bets"][uid]
            self._drop_empty(data, key)

            self.save_all(data)
        return True

    # -- Race lifecycle -----------------------------------------------------

    def close_race(self, race_id: str, data: Dict = None, save: bool = True,
                   session: str = DEFAULT_SESSION) -> bool:
        """Mark a session's bet pool as closed (its session has started).

        Pass save=False when closing several from one already-loaded
        data dict — the caller then saves once via save_all().
        """
        with store_lock():  # RLock — safe when the caller already holds it
            if data is None:
                data = self.load_all()
            entry = self._pool(data, self.bet_key(race_id, session))
            if entry.get("status") == "active":
                entry["status"] = "closed"
            if save:
                self.save_all(data)
        logger.info("Pool %s marked as closed", self.bet_key(race_id, session))
        return True

    def check_and_close_expired(self) -> int:
        """Auto-close bets for all races that have started. Returns count closed."""
        if not self._race_manager:
            return 0
        if self._race_manager.is_season_over():
            # Off-season: don't create empty closed pools for past races
            return 0

        with store_lock():
            data = self.load_all()
            now = timezone_utils.utc_now()
            closed = 0

            for race in self._race_manager.get_all_races():
                race_id = race.get("id")
                if not race_id:
                    continue
                entry = data["race_bets"].get(self.bet_key(race_id)) or {}
                if entry.get("status") in ("closed", "resolved"):
                    continue
                race_dt = self._race_manager.get_race_datetime(race)
                if race_dt and race_dt <= now:
                    self.close_race(race_id, data, save=False)
                    closed += 1

            if closed:
                self.save_all(data)
        if closed:
            logger.info("Auto-closed bets for %d started races", closed)
        return closed

    def is_betting_closed(self, race_id: str, session: str = DEFAULT_SESSION) -> bool:
        """Check if betting is closed for a session (started or explicitly closed)."""
        status = self.get_race_status(race_id, session)
        if status in ("closed", "resolved"):
            return True
        if not self._race_manager:
            return True
        race = self._race_manager.get_race_by_id(race_id)
        if not race:
            return True
        race_dt = self._race_manager.get_race_datetime(race)
        if not race_dt:
            return True
        buffer = timedelta(minutes=2)
        return race_dt - buffer <= timezone_utils.utc_now()

    def can_bet_on_race(self, race_id: str, username: str = None,
                        session: str = DEFAULT_SESSION) -> bool:
        """
        Full eligibility check: race exists, not canceled, not started,
        session not already resolved/closed, and user hasn't already bet.
        Only the very next upcoming race is open for betting.
        """
        if not self._race_manager:
            return False

        race = self._race_manager.get_race_by_id(race_id)
        if not race:
            return False

        canceled = self._race_manager.get_canceled_race_ids()
        if race_id in canceled or race.get("canceled"):
            return False

        race_dt = self._race_manager.get_race_datetime(race)
        if not race_dt or race_dt <= timezone_utils.utc_now():
            return False

        if username and self.bet_key(race_id, session) in self.get_user_bets(username):
            return False  # get_user_bets resolves the stable id internally

        status = self.get_race_status(race_id, session)
        if status in ("closed", "resolved"):
            return False

        # Only allow betting on the next upcoming race
        now = timezone_utils.utc_now()
        upcoming = []
        for r in self._race_manager.get_all_races():
            r_dt = self._race_manager.get_race_datetime(r)
            if r_dt and r_dt > now and r.get("id") not in canceled:
                upcoming.append((r["id"], r_dt))
        upcoming.sort(key=lambda x: x[1])

        if upcoming and upcoming[0][0] != race_id:
            return False

        return True

    # -- Available drivers --------------------------------------------------

    def get_available_drivers(self) -> List[Dict]:
        """Get formatted driver list for bet forms."""
        if not self._race_manager:
            return []
        drivers = self._race_manager.load_drivers().get("drivers", [])
        return [
            {
                "driver_id": d.get("driverId"),
                "name": f"{d.get('name', '')} {d.get('surname', '')}".strip(),
                "short_name": d.get("shortName", ""),
                "number": d.get("number", "N/A"),
                "team": d.get("teamId", "Unknown"),
            }
            for d in drivers
        ]


# Singleton — race_manager injected after construction to avoid circular imports
bet_service = BetService()
