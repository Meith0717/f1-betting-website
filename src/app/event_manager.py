"""
Event scheduler — one-time timed events on a background thread.

Schedules race notifications (qualifying start, race start, 1h-before-race)
and fires them at the right time. Message content lives in NotificationService.
"""

import time
import threading
from datetime import datetime, timedelta
from typing import Callable, Dict, Optional

from .core.logger import get_event_logger
from .timezone_utils import timezone_utils

logger = get_event_logger()


class EventManager:
    """Schedules and triggers one-time events on a background thread."""

    def __init__(self, check_interval: int = 10):
        self.check_interval = check_interval
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._events: Dict[str, Dict] = {}
        self._lock = threading.Lock()

    def list_events(self) -> list:
        """Snapshot of pending events as dicts, sorted by trigger time."""
        with self._lock:
            items = sorted(self._events.items(), key=lambda kv: kv[1]["trigger_time"])
        return [
            {
                "id": event_id,
                "trigger_time": ev["trigger_time"].isoformat(),
                "data": ev.get("data", {}),
            }
            for event_id, ev in items
        ]

    def schedule_event(
        self,
        event_id: str,
        trigger_time: datetime,
        callback: Callable[[str, Dict], None],
        data: Dict = None,
    ) -> bool:
        """Schedule a one-time event. trigger_time must be timezone-aware."""
        if trigger_time.tzinfo is None:
            raise ValueError("trigger_time must be timezone-aware (UTC)")

        with self._lock:
            if event_id in self._events:
                logger.warning("Event %s already exists", event_id)
                return False
            self._events[event_id] = {
                "trigger_time": trigger_time,
                "callback": callback,
                "data": data or {},
            }
        logger.info("Scheduled %s at %s", event_id, trigger_time.isoformat())
        return True

    def schedule_race_notifications(self, race: Dict) -> None:
        """Schedule qualifying/race/1h-before notifications for a race."""
        from .race_data_manager import race_data_manager
        from .services.notification_service import notification_service

        race_id = race.get("id")
        if not race_id:
            return

        race_name = race.get("name", race_id)
        sessions = race.get("sessions", [])
        now = timezone_utils.utc_now()

        def _notify(eid, d):
            notification_service.send_race_notification(d)

        def _notify_data(offset: str, session_type: str) -> Dict:
            return {
                "race_id": race_id,
                "race_name": race_name,
                "session_type": session_type,
                "offset": offset,
            }

        qualifying = next((s for s in sessions if s.get("type") == "Qualifying"), None)
        race_session = next((s for s in sessions if s.get("type") == "Race"), None)

        pending = []
        if qualifying:
            pending.append((
                "qualifying_start",
                race_data_manager.get_session_datetime(qualifying),
                _notify, _notify_data("start", "Qualifying"),
            ))
        if race_session:
            race_dt = race_data_manager.get_session_datetime(race_session)
            pending.append(("race_start", race_dt, _notify, _notify_data("start", "Race")))
            pending.append((
                "race_1h_before", race_dt - timedelta(hours=1),
                _notify, _notify_data("1h_before", "Race"),
            ))
            # Resolve attempt a few hours after the race (results are published by then)
            pending.append((
                "resolve_attempt", race_dt + timedelta(hours=3),
                self._resolve_attempt, {"race_id": race_id},
            ))

        for suffix, trigger, callback, data in pending:
            if trigger > now:
                self.schedule_event(f"{suffix}_{race_id}", trigger, callback, data)

    # -- Recurring race push job (daily at 00:00 and 12:00 server time) ---

    @staticmethod
    def _localize(tz, naive: datetime) -> datetime:
        if hasattr(tz, "localize"):  # pytz
            return tz.localize(naive)
        return naive.replace(tzinfo=tz)  # zoneinfo

    def next_race_push_run(self) -> datetime:
        """Next 00:00 or 12:00 in the server's local timezone, as UTC-aware."""
        tz = timezone_utils.local_timezone
        naive = timezone_utils.utc_now().astimezone(tz).replace(tzinfo=None)
        for hour in (0, 12):
            candidate = naive.replace(hour=hour, minute=0, second=0, microsecond=0)
            if candidate > naive:
                return self._localize(tz, candidate).astimezone(timezone_utils.utc_timezone)
        next_day = (naive + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return self._localize(tz, next_day).astimezone(timezone_utils.utc_timezone)

    def run_race_push_job(self) -> None:
        """Housekeeping: notification events for today's sessions, then resolve
        closed-but-unresolved races via the F1 API and announce results."""
        from .race_data_manager import race_data_manager
        from .services import bet_service
        from .services.resolution_service import resolution_service

        logger.info("Running race push job")
        if race_data_manager.is_season_over():
            # Season finished: don't schedule any race events (notifications,
            # resolve attempts). The app is pinned to this season — scheduling
            # resumes only after the admin manually switches to the next season.
            logger.info("Season is over — race push job idles (waiting for manual season switch)")
            return
        now = timezone_utils.utc_now()
        window_end = now + timedelta(hours=24)

        # 1. Notification events for races with a session in the next 24h,
        #    plus a race-weekend overview when FP1 is in that window
        for race in race_data_manager.get_all_races():
            if race.get("canceled"):
                continue
            upcoming = [
                s for s in race.get("sessions", [])
                if now < race_data_manager.get_session_datetime(s) <= window_end
            ]
            if upcoming:
                self.schedule_race_notifications(race)
                fp1 = next((s for s in upcoming if s.get("type") == "FP1"), None)
                if fp1:
                    self._schedule_weekend_overview(race, fp1)

        # 2. Close started races, then schedule an API resolve attempt for
        #    each closed-but-unresolved race
        bet_service.check_and_close_expired()
        data = bet_service.load_all()
        # Schedule an API resolve attempt for each closed-but-unresolved session.
        # (Results notifications fire once, inside resolve_from_api, at the
        # moment a session transitions to 'resolved' — no separate flag needed.)
        for key, entry in data.get("race_bets", {}).items():
            if entry.get("status") == "closed":
                race_id, _, session = key.partition(":")
                self.schedule_resolve_attempt(race_id, session or "Race")

    def _schedule_weekend_overview(self, race: Dict, fp1_session: Dict) -> None:
        """Schedule a race-weekend overview notification at 09:00 server-local
        on the FP1 day (or shortly after, if that time has already passed)."""
        from .race_data_manager import race_data_manager
        from .services.notification_service import notification_service

        now = timezone_utils.utc_now()
        tz = timezone_utils.local_timezone
        fp1_local = race_data_manager.get_session_datetime(fp1_session).astimezone(tz)
        trigger = self._localize(
            tz, fp1_local.replace(tzinfo=None).replace(hour=9, minute=0, second=0, microsecond=0)
        ).astimezone(timezone_utils.utc_timezone)
        if trigger <= now:
            trigger = now + timedelta(minutes=5)

        lines = []
        for s in sorted(race.get("sessions", []), key=race_data_manager.get_session_datetime):
            dt = race_data_manager.get_session_datetime(s)
            if dt > now:
                local = dt.astimezone(timezone_utils.local_timezone)
                lines.append(f"{s.get('type')} {local.strftime('%a %H:%M')}")

        self.schedule_event(
            f"weekend_overview_{race.get('id')}",
            trigger,
            lambda eid, d: notification_service.send_race_notification(d),
            {
                "race_id": race.get("id"),
                "race_name": race.get("name", race.get("id", "")),
                "session_type": "Weekend",
                "offset": "weekend_overview",
                "schedule": " · ".join(lines),
            },
        )

    def schedule_resolve_attempt(self, race_id: str, session: str = "Race") -> None:
        """Schedule a one-time API resolve attempt: 3h after race start, or soon
        if that moment has already passed. Idempotent via the event id."""
        from .race_data_manager import race_data_manager

        race = race_data_manager.get_race_by_id(race_id)
        now = timezone_utils.utc_now()
        trigger = now + timedelta(minutes=5)
        if race:
            race_dt = race_data_manager.get_race_datetime(race)
            if race_dt:
                candidate = race_dt + timedelta(hours=3)
                if candidate > now:
                    trigger = candidate
        event_id = f"resolve_attempt_{race_id}:{session}"
        self.schedule_event(
            event_id, trigger, self._resolve_attempt, {"race_id": race_id, "session": session}
        )

    def _resolve_attempt(self, event_id: str, data: Dict) -> None:
        """Try resolving a closed session via the F1 API (which also announces
        the results on the transition to 'resolved')."""
        from .services.resolution_service import resolution_service

        race_id = data.get("race_id")
        session = data.get("session", "Race")
        if not race_id:
            return
        if resolution_service.resolve_from_api(race_id, session=session):
            # resolve_from_api sends the results notification on the transition
            # to 'resolved' (recent races only) — nothing else to do here
            logger.info("Race %s/%s resolved via resolve attempt", race_id, session)

    def _race_push_tick(self, event_id: str, data: Dict) -> None:
        """Fire the race push job and schedule the next 00:00/12:00 run."""
        try:
            self.run_race_push_job()
        except Exception as e:
            logger.error("Maintenance job failed: %s", e)
        trigger = self.next_race_push_run()
        self.schedule_event(
            f"race_push_job_{int(trigger.timestamp())}", trigger, self._race_push_tick, {}
        )

    def start_race_push_job(self) -> None:
        """Run the race push job immediately, then at 00:00/12:00 server time."""
        self.run_race_push_job()
        trigger = self.next_race_push_run()
        self.schedule_event(
            f"race_push_job_{int(trigger.timestamp())}", trigger, self._race_push_tick, {}
        )

    # -- Weekly data refresh (Mondays 00:00 server time) --------------------

    def next_maintenance_run(self) -> datetime:
        """Next Monday 00:00 in the server's local timezone, as UTC-aware."""
        tz = timezone_utils.local_timezone
        naive = timezone_utils.utc_now().astimezone(tz).replace(tzinfo=None)
        days_ahead = (0 - naive.weekday()) % 7  # Monday == 0
        candidate = (naive + timedelta(days=days_ahead)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        if candidate <= naive:
            candidate = (naive + timedelta(days=7)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
        return self._localize(tz, candidate).astimezone(timezone_utils.utc_timezone)

    def _next_monday_9am(self) -> datetime:
        """Next Monday 09:00 in the server's local timezone, as UTC-aware."""
        tz = timezone_utils.local_timezone
        naive = timezone_utils.utc_now().astimezone(tz).replace(tzinfo=None)
        days_ahead = (0 - naive.weekday()) % 7  # Monday == 0
        candidate = (naive + timedelta(days=days_ahead)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        if candidate <= naive:
            candidate = (naive + timedelta(days=7)).replace(
                hour=9, minute=0, second=0, microsecond=0
            )
        return self._localize(tz, candidate).astimezone(timezone_utils.utc_timezone)

    def _schedule_new_season_push(self, year: str) -> None:
        """Schedule a 'New Season Starts' push for all users at Monday 09:00
        server-local, when a new season's calendar has just been pulled."""
        from .services.notification_service import notification_service
        trigger = self._next_monday_9am()
        self.schedule_event(
            f"new_season_{year}",
            trigger,
            lambda eid, d: notification_service.send_race_notification(d),
            {
                "race_id": f"season_{year}",
                "race_name": f"Season {year}",
                "session_type": "Season",
                "offset": "new_season",
                "season_year": year,
            },
        )
        logger.info("Scheduled 'New Season Starts' push for %s (Monday 09:00 local)", trigger)

    def run_maintenance_job(self) -> None:
        """Refresh the pinned season's race schedule and drivers from the F1 API.
        Never switches season — that is a manual admin action only."""
        from .race_data_manager import race_data_manager
        from .services.resolution_service import resolution_service

        logger.info("Running maintenance job — weekly refresh of pinned season %s", race_data_manager.get_season_year())
        schedule_was_empty = not race_data_manager.get_all_races()
        if race_data_manager.update_races_from_api():
            logger.info("Race schedule refreshed from F1 API")
            # New season calendar arrived after a manual switch (schedule was
            # empty) -> notify the admins
            if schedule_was_empty and race_data_manager.get_all_races():
                from .services.notification_service import notification_service, message
                year = race_data_manager.get_season_year()
                logger.info("New season calendar pulled for %s — notifying admins", year)
                title, body = message(
                    "admin_new_season",
                    season_year=year,
                    race_count=len(race_data_manager.get_all_races()),
                )
                notification_service.send_admin_notification(title, body)
                self._schedule_new_season_push(year)
        if race_data_manager.update_drivers_from_api():
            logger.info("Drivers refreshed from F1 API")
            resolution_service.refresh_driver_teams()
        # Notification events are (re)created by the race push job's 24h scan

    def _maintenance_tick(self, event_id: str, data: Dict) -> None:
        try:
            self.run_maintenance_job()
        except Exception as e:
            logger.error("Weekly refresh failed: %s", e)
        trigger = self.next_maintenance_run()
        self.schedule_event(
            f"maintenance_job_{int(trigger.timestamp())}", trigger, self._maintenance_tick, {}
        )

    def start_maintenance_job(self) -> None:
        """Schedule the weekly maintenance job (no immediate run — admin can trigger it)."""
        trigger = self.next_maintenance_run()
        self.schedule_event(
            f"maintenance_job_{int(trigger.timestamp())}", trigger, self._maintenance_tick, {}
        )

    def _check_events(self) -> None:
        """Trigger all due events and remove them."""
        now = timezone_utils.utc_now()
        due = []
        with self._lock:
            for event_id, event in list(self._events.items()):
                if event["trigger_time"] <= now:
                    due.append((event_id, event))

        for event_id, event in due:
            logger.info("Firing %s (trigger %s)", event_id, event["trigger_time"].isoformat())
            try:
                event["callback"](event_id, event["data"])
            except Exception as e:
                logger.error("Error triggering event %s: %s", event_id, e)
            with self._lock:
                self._events.pop(event_id, None)

    def _run(self) -> None:
        logger.info("Event manager started, checking every %ds", self.check_interval)
        while self._running:
            try:
                self._check_events()
            except Exception as e:
                logger.error("Event manager error: %s", e)
            time.sleep(self.check_interval)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
        logger.info("Event manager stopped")


event_manager = EventManager()
