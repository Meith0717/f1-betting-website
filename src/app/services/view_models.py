"""
View-model builders — transform service data into template-ready structures.

Keeps data-shaping logic out of route handlers and templates.
"""

from typing import Dict, Optional

from ..timezone_utils import timezone_utils
from .user_service import user_service


def season_view_state(race_manager, bet_service, archive_service=None) -> str:
    """Derived season state for the UI — one of:
    - 'active': an upcoming non-canceled race exists (normal bet loop)
    - 'closed': a season is archived (e.g. right after 'purge season data'),
      or season over (schedule exists, nothing upcoming) AND bets exist
    - 'break': everything else — empty/wiped calendar with no archive (fresh install)
    """
    if race_manager.get_next_race():
        return "active"
    if archive_service and archive_service.get_season_years():
        return "closed"
    if race_manager.is_season_over() and any(
        pool.get("user_bets")
        for pool in bet_service.load_all().get("race_bets", {}).values()
    ):
        return "closed"
    return "break"


def race_summary(race: Dict) -> Dict:
    """Minimal race dict for bet form templates."""
    return {
        "id": race.get("id"),
        "name": race.get("name"),
        "circuit": race.get("circuit"),
        "country": race.get("country"),
        "date": race.get("date"),
    }


def race_date(race: Dict) -> str:
    """Sortable race date: the last session's date, falling back to top-level date."""
    sessions = race.get("sessions", [])
    if sessions and sessions[-1].get("date"):
        return sessions[-1]["date"]
    return race.get("date", "")


def _ids_and_points(entries) -> tuple:
    """Split stored pick entries into (driver_ids, points-or-None).
    Plain id (active bet) or {"driver", "points"} (resolved bet)."""
    ids, points = [], []
    for e in entries or []:
        if isinstance(e, dict):
            ids.append(e.get("driver"))
            points.append(e.get("points"))
        else:
            ids.append(e)
            points.append(None)
    return ids, points


def bet_to_view(bet: Dict, short_names: Dict[str, str]) -> Dict:
    """Shape one stored bet for templates (short driver names, per-pick points)."""
    drivers, drivers_points = _ids_and_points(bet.get("drivers"))
    fl = bet.get("fastest_lap")
    fl_id = fl.get("driver") if isinstance(fl, dict) else fl
    fl_points = fl.get("points") if isinstance(fl, dict) else None
    # Legacy resolved bets (stored before points were integrated) still carry
    # points_breakdown — fall back to it so old data renders correctly.
    legacy = bet.get("points_breakdown")
    if legacy and all(p is None for p in drivers_points):
        drivers_points = [legacy.get(f"position_{i + 1}") for i in range(len(drivers))]
        if fl_points is None:
            fl_points = legacy.get("fastest_lap")
    return {
        "drivers": drivers,
        "drivers_short": [short_names.get(d, d) for d in drivers],
        "drivers_points": drivers_points,
        "fastest_lap": fl_id,
        "fastest_lap_short": short_names.get(fl_id, fl_id or "-"),
        "fastest_lap_points": fl_points,
        "perfect_podium": bet.get("perfect_podium"),
        "points_awarded": bet.get("points_awarded"),
        "created_at": bet.get("created_at"),
        "actual_results": bet.get("actual_results"),
        "actual_results_short": (
            [short_names.get(d, d) for d in bet["actual_results"]]
            if bet.get("actual_results") else []
        ),
    }


def _results_view(info: Dict, short_names: Dict[str, str]) -> Optional[Dict]:
    """Top-3 + fastest-lap view of a pool's stored official results, or None."""
    res = info.get("results")
    if not res or not res.get("top3"):
        return None
    return {
        "top3": [
            {
                "driver_short": short_names.get(e.get("driver"), e.get("driver")),
                "team": e.get("team"),
            }
            for e in res["top3"]
        ],
        "fastest_lap_short": (
            short_names.get(res["fastest_lap"]["driver"])
            if res.get("fastest_lap") else None
        ),
    }


def _race_entry(race_id: str, info: Dict, race_info: Dict,
                short_names: Dict[str, str], username: str = None) -> Dict:
    """One dashboard/detail entry for a closed or resolved race."""
    user_bets = info.get("user_bets", {})
    # Pools key off the stable user id; map back to the username for display.
    uid = user_service.id_of(username) if username else None
    # When filtering by user, show only their own bet — never fall back to
    # everyone's bets when they didn't bet on this race (bet_count/has_others
    # still reflect the other players for the details link)
    if username:
        display_bets = {uid: user_bets[uid]} if uid and uid in user_bets else {}
    else:
        display_bets = user_bets
    return {
        "race_info": race_info,
        "race_bet_info": info,
        "race_results": (
            _results_view(info, short_names)
            if info.get("status") == "resolved" else None
        ),
        "bet_count": len(user_bets),
        "has_others": len(user_bets) > (1 if uid and uid in user_bets else 0),
        "bets": [
            # Unknown id = account deleted; the bet stays anonymized
            {"username": user_service.name_of(k) or "Deleted User", **bet_to_view(bd, short_names)}
            for k, bd in display_bets.items()
        ],
    }


def build_betting_dashboard(bet_service, race_manager, username: str = None) -> Dict:
    """
    Build {race_id: entry} for the betting dashboard — all past closed/resolved
    races (including those with no bets), sorted newest first by race date.

    If username is given, each race's "bets" list contains only that user's bet,
    and "bet_count" / "has_others" indicate whether a details page is useful.
    """
    all_bets = bet_service.load_all()
    race_bets = all_bets.get("race_bets", {})
    race_dict = {r["id"]: r for r in race_manager.get_all_races() if r.get("id")}
    short_names = race_manager.get_driver_short_names()

    combined: Dict = {}
    seen_races = set()
    for key, info in race_bets.items():
        if info.get("status") not in ("closed", "resolved"):
            continue
        race_id = key.partition(":")[0]
        race_info = race_dict.get(race_id) or {
            "name": f"Race {race_id}", "id": race_id, "round": None, "sessions": [], "date": "",
        }
        if race_info.get("canceled"):
            continue
        seen_races.add(race_id)
        combined[key] = _race_entry(
            key, info, race_info, short_names, username
        )

    # Include past races with no bet pool at all (empty Race pool)
    now = timezone_utils.utc_now()
    for race_id, race_info in race_dict.items():
        if race_id in seen_races or race_info.get("canceled"):
            continue
        race_dt = race_manager.get_race_datetime(race_info)
        if race_dt and race_dt <= now:
            key = bet_service.bet_key(race_id)  # "<race_id>:Race"
            combined[key] = _race_entry(
                key, {"status": "closed", "user_bets": {}}, race_info, short_names
            )

    # Sort all races newest first by actual race date
    return dict(sorted(
        combined.items(),
        key=lambda x: race_date(x[1]["race_info"]),
        reverse=True,
    ))


def build_overview_context(bet_service, race_manager, username: str, next_race, next_session) -> Dict:
    """
    Pre-compute all data the overview template needs so it doesn't call
    service methods inline.
    """
    ctx = {
        "can_bet": False,
        "user_bets": {},
        "active_bets": [],
        "next_session_iso": "",
        "next_race_iso": "",
    }
    ctx["user_score"] = 0  # set by caller if user_service is available

    if next_race:
        ctx["can_bet"] = bet_service.can_bet_on_race(next_race.get("id"), username)
        ctx["next_race_iso"] = race_manager.get_race_datetime(next_race).isoformat()

    if next_session:
        ctx["next_session_iso"] = race_manager.get_session_datetime(next_session).isoformat()

    user_bets = bet_service.get_user_bets(username)
    ctx["user_bets"] = user_bets

    # Pre-compute race info and bet status for each active bet
    all_bets = bet_service.load_all()
    short_names = race_manager.get_driver_short_names()
    teams = race_manager.get_driver_teams()

    for key, bet_data in user_bets.items():
        race_id = key.partition(":")[0]
        race_info = race_manager.get_race_by_id(race_id)
        status = all_bets.get("race_bets", {}).get(key, {}).get("status", "active")

        if status in ("closed", "resolved") or (race_info and race_info.get("canceled")):
            continue

        drivers, _ = _ids_and_points(bet_data.get("drivers"))
        bet_teams = [
            e.get("team") if isinstance(e, dict) else None
            for e in bet_data.get("drivers", [])
        ]
        ctx["active_bets"].append({
            "race_id": race_id,
            "race_name": race_info.get("name", "Unknown") if race_info else "Unknown",
            "drivers": drivers,
            "drivers_short": [short_names.get(d, d) for d in drivers],
            "driver_teams": [t or teams.get(d, "?") for d, t in zip(drivers, bet_teams)],
            "fastest_lap": bet_data.get("fastest_lap"),
            "fastest_lap_short": short_names.get(
                bet_data["fastest_lap"].get("driver")
                if isinstance(bet_data.get("fastest_lap"), dict)
                else bet_data.get("fastest_lap"),
                "-",
            ),
            "created_at": bet_data.get("created_at", ""),
        })

    return ctx
