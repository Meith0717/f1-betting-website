"""
Season archive — permanent per-weekend history of awarded points.

Store shape ('archive' SQLite store, one JSON document):
    {"seasons": {"2026": {"races": {
        "japanese_2026": {
            "round": 4, "name": "Japanese Grand Prix", "date": "2026-04-05",
            "totals": {"<user uuid>": 6, ...}
        }, ...
    }}}}

- One entry per weekend (race_id); "totals" sums points_awarded over ALL
  resolved session pools of that weekend (":Race", future ":Sprint", ...),
  keyed by the stable user id — never by username.
- Only race header data (round/name/date) is kept, snapshotted at archive
  time; no results, no picks.
- An archived season is IMMUTABLE: archive_from_bets() never overwrites a
  year that is already present.
"""

import re
from typing import Dict, List, Optional

from ..core import SqliteStore
from ..core.db import store_lock
from ..core.logger import get_logger

logger = get_logger(__name__)

_YEAR_RE = re.compile(r"(\d{4})$")


class ArchiveService:
    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("archive", default={"seasons": {}})

    def _load(self) -> Dict:
        return self._store.load()

    def _save(self, data: Dict) -> None:
        self._store.save(data)

    def has_season(self, year: str) -> bool:
        return year in self._load().get("seasons", {})

    def get_season_years(self) -> List[str]:
        """Archived season years, newest first."""
        return sorted(self._load().get("seasons", {}).keys(), reverse=True)

    def get_season(self, year: str) -> Dict:
        """{"races": {race_id: {...}}} for an archived season ({} if unknown)."""
        return self._load().get("seasons", {}).get(year, {"races": {}})

    def get_all(self) -> Dict[str, Dict]:
        """Whole archive: {year: {"races": {...}}}, years newest first."""
        seasons = self._load().get("seasons", {})
        return {y: seasons[y] for y in sorted(seasons.keys(), reverse=True)}

    def archive_from_bets(self, bets_data: Dict, races: List[Dict]) -> Dict[str, int]:
        """Archive the given bets document into the archive store, grouped by
        weekend. Years already archived are skipped (never overwritten).
        Returns {year: number of weekends archived}."""
        race_info = {r.get("id"): r for r in races if r.get("id")}
        # weekend -> {year, header, totals}
        weekends: Dict[str, Dict] = {}
        for key, entry in bets_data.get("race_bets", {}).items():
            if entry.get("status") != "resolved":
                continue
            race_id = key.partition(":")[0]
            if not entry.get("user_bets"):
                continue
            m = _YEAR_RE.search(race_id)
            year = m.group(1) if m else "unknown"
            wk = weekends.setdefault(race_id, {"year": year, "totals": {}})
            for uid, bet in entry["user_bets"].items():
                wk["totals"][uid] = wk["totals"].get(uid, 0) + (bet.get("points_awarded") or 0)

        archived: Dict[str, int] = {}
        if not weekends:
            return archived
        with store_lock():
            data = self._load()
            seasons = data.setdefault("seasons", {})
            existing = set(seasons.keys())  # snapshot: a season archived by THIS call must not block its other weekends
            for race_id, wk in weekends.items():
                year = wk["year"]
                if year in existing:
                    # Immutable archive — never overwrite an archived season
                    logger.warning("Season %s already archived — skipping %s", year, race_id)
                    continue
                info = race_info.get(race_id, {})
                seasons.setdefault(year, {"races": {}})["races"][race_id] = {
                    "round": info.get("round"),
                    "name": info.get("name") or race_id,
                    "date": info.get("date", ""),
                    "totals": wk["totals"],
                }
                archived[year] = archived.get(year, 0) + 1
            if archived:
                self._save(data)
        for year, count in archived.items():
            logger.info("Archived season %s (%d weekends)", year, count)
        return archived


# Singleton
archive_service = ArchiveService()
