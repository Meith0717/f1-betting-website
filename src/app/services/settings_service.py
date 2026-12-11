"""
Settings service — the single 'settings' SQLite store.

Holds the pinned season year ("season") and the SMTP mail config ("mail").
The app always operates on the pinned season; every F1 API call uses that
year instead of 'current', so an API season rollover can never surprise
the app. The season only changes via the manual admin season switch.

Migration (idempotent, runs at startup): the season pin is derived from the
stored race schedule if unset; a legacy 'mail_config' store is folded into
"mail" and deleted.
"""

from typing import Optional

from ..core import SqliteStore
from ..core.db import store_lock
from ..core.logger import get_logger

logger = get_logger(__name__)


class SettingsService:
    def __init__(self, store: SqliteStore = None):
        self._store = store or SqliteStore("settings", default={"season": None, "mail": {}})

    def _load(self) -> dict:
        data = self._store.load()
        data.setdefault("season", None)
        data.setdefault("mail", {})
        return data

    # -- Season pin ----------------------------------------------------------

    def get_season(self) -> Optional[str]:
        return self._load().get("season")

    def set_season(self, year: str) -> None:
        with store_lock():
            data = self._load()
            data["season"] = str(year)
            self._store.save(data)

    # -- Mail config ----------------------------------------------------------

    def get_mail(self) -> dict:
        return self._load().get("mail", {})

    def save_mail(self, smtp: dict) -> None:
        with store_lock():
            data = self._load()
            data["mail"] = smtp
            self._store.save(data)

    # -- Migration -------------------------------------------------------------

    def migrate(self, race_data_manager=None) -> None:
        """Idempotent startup migration: pin the season from the stored schedule,
        move a legacy 'mail_config' store into "mail"."""
        with store_lock():
            data = self._load()
            changed = False
            if not data.get("season") and race_data_manager is not None:
                year = race_data_manager.year_from_races(race_data_manager.get_all_races())
                if year:
                    data["season"] = year
                    changed = True
                    logger.info("Pinned season to %s (derived from stored schedule)", year)
            legacy = SqliteStore("mail_config", default={"smtp": {}})
            if legacy.db.has_doc("mail_config"):
                legacy_smtp = legacy.load().get("smtp")
                if legacy_smtp and not data.get("mail"):
                    data["mail"] = legacy_smtp
                    changed = True
                    logger.info("Migrated mail_config store into settings")
                legacy.db.delete_doc("mail_config")
            if changed:
                self._store.save(data)


# Singleton
settings_service = SettingsService()
