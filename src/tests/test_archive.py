#!/usr/bin/env python3
"""Season archive: per-weekend totals keyed by stable user id, immutable per season."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import bet_service, archive_service
from app.services.user_service import user_service
from app.race_data_manager import race_data_manager

RESOLVED = "2026-01-01T00:00:00+00:00"


def _pool(status, user_bets):
    entry = {"status": status, "user_bets": user_bets}
    if status == "resolved":
        entry["resolved_at"] = RESOLVED
    return entry


def _bet(pts):
    return {"drivers": [], "fastest_lap": None, "perfect_podium": 0,
            "points_awarded": pts, "created_at": ""}


def _seed_bets():
    bet_service.save_all({"race_bets": {
        # weekend 1: two sessions — Race (resolved) + Sprint (resolved) must sum
        "bahrain_2026:Race": _pool("resolved", {"UID_A": _bet(5), "UID_B": _bet(2)}),
        "bahrain_2026:Sprint": _pool("resolved", {"UID_A": _bet(3)}),
        # weekend 2: resolved
        "japanese_2026:Race": _pool("resolved", {"UID_B": _bet(6), "GHOST": _bet(4)}),
        # weekend 3: closed (not resolved) — contributes nothing
        "suzuka_2026:Race": _pool("closed", {"UID_A": _bet(0)}),
    }, "metadata": {}})


def _seed_races():
    race_data_manager.save_races({"races": [
        {"id": "bahrain_2026", "name": "Bahrain Grand Prix", "round": 1,
         "date": "2026-03-01", "time": "15:00:00Z", "sessions": []},
        {"id": "japanese_2026", "name": "Japanese Grand Prix", "round": 4,
         "date": "2026-04-05", "time": "05:00:00Z", "sessions": []},
        {"id": "suzuka_2026", "name": "Suzuka Test", "round": 5,
         "date": "2026-04-12", "time": "05:00:00Z", "sessions": []},
    ]})


def test_reset_archives_weekend_totals(app):
    with app.app_context():
        _seed_races()
        _seed_bets()
        assert _archive_and_clear() is True

        # live bets are gone
        assert bet_service.load_all()["race_bets"] == {}
        # archive has the season with per-weekend totals summed across sessions
        season = archive_service.get_season("2026")
        races = season["races"]
        assert set(races) == {"bahrain_2026", "japanese_2026"}  # closed weekend not archived
        assert races["bahrain_2026"]["totals"] == {"UID_A": 8, "UID_B": 2}  # 5+3, 2
        assert races["japanese_2026"]["totals"] == {"UID_B": 6, "GHOST": 4}
        # race header snapshotted (round/name/date), no results/picks
        assert races["bahrain_2026"]["round"] == 1
        assert races["bahrain_2026"]["name"] == "Bahrain Grand Prix"
        assert races["bahrain_2026"]["date"] == "2026-03-01"
        assert set(races["bahrain_2026"].keys()) == {"round", "name", "date", "totals"}

        archive_service._store.save({"seasons": {}})
        race_data_manager.save_races({"races": []})


def test_archived_season_is_never_overwritten(app):
    with app.app_context():
        _seed_races()
        _seed_bets()
        assert _archive_and_clear() is True
        first = archive_service.get_season("2026")

        # a second rollover with same-year bets must NOT touch the archived season
        bet_service.save_all({"race_bets": {
            "bahrain_2026:Race": _pool("resolved", {"UID_C": _bet(7)}),
        }, "metadata": {}})
        assert _archive_and_clear() is True
        assert archive_service.get_season("2026") == first
        assert "UID_C" not in archive_service.get_season("2026")["races"]["bahrain_2026"]["totals"]

        archive_service._store.save({"seasons": {}})
        race_data_manager.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_archive_falls_back_when_race_not_in_schedule(app):
    """Automatic rollover: the schedule already shows the NEW season, so old
    races are missing — the header falls back to the race id, year from the id."""
    with app.app_context():
        race_data_manager.save_races({"races": []})  # new season's calendar, old races gone
        bet_service.save_all({"race_bets": {
            "abu_dhabi_2026:Race": _pool("resolved", {"UID_A": _bet(8)}),
        }, "metadata": {}})
        assert _archive_and_clear() is True
        race = archive_service.get_season("2026")["races"]["abu_dhabi_2026"]
        assert race["totals"] == {"UID_A": 8}
        assert race["name"] == "abu_dhabi_2026" and race["round"] is None

        archive_service._store.save({"seasons": {}})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def _archive_and_clear():
    """Test helper: archive current resolved bets (with current schedule headers) and clear them."""
    from app.race_data_manager import race_data_manager as rdm
    data = bet_service.load_all()
    if not data.get("race_bets"):
        return False
    archive_service.archive_from_bets(data, rdm.get_all_races())
    bet_service.save_all({"race_bets": {}, "metadata": {}})
    return True


def test_empty_bets_archive_nothing(app):
    with app.app_context():
        bet_service.save_all({"race_bets": {}, "metadata": {}})
        assert _archive_and_clear() is False
        assert archive_service.get_season_years() == []


def test_history_page_renders_deleted_user(app, client):
    with app.app_context():
        user_service.create("hist_user", "pw")
        uid = user_service.id_of("hist_user")
        _seed_races()
        bet_service.save_all({"race_bets": {
            "bahrain_2026:Race": _pool("resolved", {uid: _bet(5), "GHOST": _bet(3)}),
        }, "metadata": {}})
        assert _archive_and_clear() is True
        # account deleted after archiving -> uuid has no name
        user_service.delete("hist_user")

        client.post("/login", data={"username": "hist_user", "password": "pw"})  # deleted -> fails
        # log in as a fresh admin-ish user instead
        user_service.create("viewer", "pw")
        client.post("/login", data={"username": "viewer", "password": "pw"})
        r = client.get("/history")
        assert r.status_code == 302  # /history redirects to the leaderboard
        assert "season=2026" in r.headers["Location"]
        r = client.get("/leaderboard?season=2026")
        assert r.status_code == 200
        assert "Leaderboard — 2026".encode() in r.data
        assert "Final standings".encode() in r.data  # standings merged into the hero card
        assert "Points over the season".encode() in r.data    # weekend summary below
        assert b"Bahrain Grand Prix" in r.data
        assert b"Deleted User" in r.data  # both uuids resolve to Deleted User

        user_service.delete("viewer")
        archive_service._store.save({"seasons": {}})
        race_data_manager.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_history_season_switcher(app, client):
    """Multiple archived seasons: dropdown + prev/next arrows, ?season= selects."""
    with app.app_context():
        user_service.create("viewer", "pw")
        archive_service._store.save({"seasons": {
            "2025": {"races": {"monza_2025": {"round": 16, "name": "Italian Grand Prix", "date": "2025-09-07", "totals": {"U1": 4}}}},
            "2026": {"races": {"bahrain_2026": {"round": 1, "name": "Bahrain Grand Prix", "date": "2026-03-01", "totals": {"U1": 8}}}},
        }})
        client.post("/login", data={"username": "viewer", "password": "pw"})
        r = client.get("/history")
        assert r.status_code == 302 and "season=2026" in r.headers["Location"]  # newest by default
        r = client.get("/leaderboard?season=2026")
        assert "Leaderboard — 2026".encode() in r.data
        assert b'value="2025"' in r.data and b'value="2026"' in r.data  # dropdown options
        assert b"Current" in r.data  # dropdown offers the live season
        r = client.get("/leaderboard?season=2025")
        assert "Leaderboard — 2025".encode() in r.data
        assert b"Italian Grand Prix" in r.data
        assert b"Bahrain Grand Prix" not in r.data  # other season's weekends not shown
        # invalid season falls back to the current (live) leaderboard
        r = client.get("/leaderboard?season=1999")
        assert b'value="1999"' not in r.data and b"Standings" in r.data
        assert '<option value="" selected>Current</option>' in r.data.decode()

        user_service.delete("viewer")
        archive_service._store.save({"seasons": {}})


def test_history_standings_podium_and_list(app, client):
    """Top 3 render as horizontal podium cards (2-1-3 order), rank 4+ as list rows."""
    with app.app_context():
        for i, name in enumerate(["p1", "p2", "p3", "p4", "p5"]):
            user_service.create(name, "pw")
        uids = {n: user_service.id_of(n) for n in ["p1", "p2", "p3", "p4", "p5"]}
        totals = {"p1": 8, "p2": 7, "p3": 6, "p4": 5, "p5": 4}
        archive_service._store.save({"seasons": {"2026": {"races": {
            "bahrain_2026": {"round": 1, "name": "Bahrain Grand Prix", "date": "2026-03-01",
                             "totals": {uids[n]: pts for n, pts in totals.items()}},
        }}}})
        client.post("/login", data={"username": "p5", "password": "pw"})
        html = client.get("/leaderboard?season=2026").data.decode()
        # podium shows exactly the top 3, in 2-1-3 visual order
        podium = html.split("season-podium")[1].split("</div>\n      </div>")[0]
        import re
        names = re.findall(r'podium-name">([^<]+?)\s*(?:\(You\))?</span>', podium)
        assert [n.strip() for n in names] == ["p2", "p1", "p3"], names
        assert html.count("podium-entry") == 3
        # rank 4+ are list rows with correct ranks
        assert 'rank-number">4<' in html and 'rank-number">5<' in html
        assert "p4" in html and "p5" in html and "(You)" in html
        for name in ["p1", "p2", "p3", "p4", "p5"]:
            user_service.delete(name)
        archive_service._store.save({"seasons": {}})


def test_history_score_chart(app, client):
    """Chart: one series per user, cumulative points over rounds, X = round."""
    with app.app_context():
        user_service.create("c1", "pw")
        user_service.create("c2", "pw")
        u1, u2 = user_service.id_of("c1"), user_service.id_of("c2")
        archive_service._store.save({"seasons": {"2026": {"races": {
            "r1_2026": {"round": 1, "name": "R1", "date": "2026-03-01", "totals": {u1: 3, u2: 1}},
            "r2_2026": {"round": 2, "name": "R2", "date": "2026-03-08", "totals": {u1: 5, u2: 0}},
            "r3_2026": {"round": 3, "name": "R3", "date": "2026-03-15", "totals": {u2: 4}},
        }}}})
        client.post("/login", data={"username": "c1", "password": "pw"})
        html = client.get("/leaderboard?season=2026").data.decode()
        assert "Score progression" in html and "score-chart" in html  # merged charts card
        assert html.count("<polyline") == 2
        # legend shows both names
        assert "chart-legend" in html and "c1" in html and "c2" in html
        user_service.delete("c1")
        user_service.delete("c2")
        archive_service._store.save({"seasons": {}})


def test_chart_cumulative_data(app):
    """Cumulative series: c1 = [3, 8, 8], c2 = [1, 1, 5] over rounds 1..3."""
    with app.app_context():
        from app.services.user_service import user_service as us
        us.create("c1", "pw")
        us.create("c2", "pw")
        u1, u2 = us.id_of("c1"), us.id_of("c2")
        archive_service._store.save({"seasons": {"2026": {"races": {
            "r1_2026": {"round": 1, "name": "R1", "date": "2026-03-01", "totals": {u1: 3, u2: 1}},
            "r2_2026": {"round": 2, "name": "R2", "date": "2026-03-08", "totals": {u1: 5}},
            "r3_2026": {"round": 3, "name": "R3", "date": "2026-03-15", "totals": {u2: 4}},
        }}}})
        # same computation as the route: one cumulative value per round per user
        races = archive_service.get_season("2026")["races"]
        ordered = sorted(races.items(), key=lambda kv: (kv[1].get("date") or "", kv[1].get("round") or 0))
        assert [r.get("round") for _, r in ordered] == [1, 2, 3]
        cum, per = {}, {}
        for _, race in ordered:
            for uid, pts in race["totals"].items():
                cum[uid] = cum.get(uid, 0) + pts
            for uid in cum:
                per.setdefault(uid, []).append(cum[uid])
        assert per[u1] == [3, 8, 8]   # carried forward through round 3
        assert per[u2] == [1, 1, 5]
        us.delete("c1")
        us.delete("c2")
        archive_service._store.save({"seasons": {}})


def test_history_legend_toggle_markup(app, client):
    """Legend items are clickable and every chart element carries data-series."""
    with app.app_context():
        user_service.create("t1", "pw")
        user_service.create("t2", "pw")
        u1, u2 = user_service.id_of("t1"), user_service.id_of("t2")
        archive_service._store.save({"seasons": {"2026": {"races": {
            "r1_2026": {"round": 1, "name": "R1", "date": "2026-03-01", "totals": {u1: 3, u2: 1}},
            "r2_2026": {"round": 2, "name": "R2", "date": "2026-03-08", "totals": {u1: 5}},
        }}}})
        client.post("/login", data={"username": "t1", "password": "pw"})
        html = client.get("/leaderboard?season=2026").data.decode()
        assert html.count('class="chart-legend-item" data-series=') == 2  # one shared legend, 2 users
        assert "Season charts" in html
        assert 'data-series="0"' in html and 'data-series="1"' in html
        assert "chart-legend-item').forEach" in html or "chart-legend-item" in html and "addEventListener('click'" in html
        # polylines and circles are all tagged
        assert '<polyline data-series="0"' in html
        assert '<circle data-series="1"' in html
        assert "chart-off" in html  # toggle class defined/used
        user_service.delete("t1")
        user_service.delete("t2")
        archive_service._store.save({"seasons": {}})


def test_history_empty_archived_season_no_crash(app, client):
    """An archived season with zero weekends must not crash the page (n=0 guard)."""
    with app.app_context():
        user_service.create("e1", "pw")
        archive_service._store.save({"seasons": {"2026": {"races": {}}}})
        client.post("/login", data={"username": "e1", "password": "pw"})
        r = client.get("/leaderboard?season=2026")
        assert r.status_code == 200
        assert "Leaderboard — 2026".encode() in r.data
        user_service.delete("e1")
        archive_service._store.save({"seasons": {}})


def test_overview_after_purge_shows_archive_rank(app, client):
    """Purge season data -> rank/hero from the archive (no live schedule).
    No archive at all -> 'break' card."""
    from app.race_data_manager import race_data_manager as rdm

    with app.app_context():
        user_service.create("ov_user", "pw")
        uid = user_service.id_of("ov_user")
        # live season with a resolved bet
        rdm.save_races({"races": [{"id": "abu_dhabi_2026", "name": "Abu Dhabi Grand Prix", "round": 24,
                                   "date": "2026-12-07", "time": "14:00:00Z", "sessions": []}]})
        bet_service.save_all({"race_bets": {"abu_dhabi_2026:Race": {
            "status": "resolved", "resolved_at": "2026-12-08T00:00:00+00:00",
            "user_bets": {uid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 7, "created_at": ""}}}}, "metadata": {}})

        # before purge, season not archived -> active
        assert not archive_service.has_season(rdm.get_season_year() or "")

        # purge -> archive exists, schedule wiped -> still 'closed', rank from archive
        assert _archive_and_clear() is True
        rdm.clear_schedule()
        assert archive_service.has_season("2026")  # season archived by the purge

        client.post("/login", data={"username": "ov_user", "password": "pw"})
        html = client.get("/").data.decode()
        # closed & no next race -> hero card only (no rank card)
        assert "rank-card" not in html
        assert "Season 2026 Complete" in html and "Final Standings" in html
        hero = html.split("season-over-hero")[1]
        assert "podium-entry" in hero and "7 pts" in hero  # archive rank/score in the hero

        # fresh install: no schedule, no archive -> break
        rdm.save_races({"races": []})
        archive_service._store.save({"seasons": {}})
        assert not archive_service.has_season(rdm.get_season_year() or "")  # fresh install: nothing archived
        html = client.get("/").data.decode()
        assert "rank-card" not in html and "Season Break" in html  # no next race -> hero only

        user_service.delete("ov_user")
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def _admin_client(client):
    from app.services.user_service import user_service
    user_service.create("adm", "pw", is_admin=True)
    client.post("/login", data={"username": "adm", "password": "pw"})
    return user_service


def test_switch_season_blocked_while_race_upcoming(app, client):
    """The single switch action is blocked while a race is still upcoming."""
    from app.race_data_manager import race_data_manager as rdm
    from datetime import timedelta
    from app.timezone_utils import timezone_utils

    with app.app_context():
        archive_service._store.save({"seasons": {}})
        us = _admin_client(client)
        uid = us.id_of("adm")
        future = timezone_utils.utc_now() + timedelta(days=10)
        rdm.save_races({"races": [{"id": "test_2026", "name": "Test GP", "round": 1,
                                   "date": future.date().isoformat(), "time": "14:00:00Z", "sessions": []}]})
        bet_service.save_all({"race_bets": {"test_2026:Race": {
            "status": "resolved", "resolved_at": "2026-01-01T00:00:00+00:00",
            "user_bets": {uid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 4, "created_at": ""}}}}, "metadata": {}})
        assert bet_service.switch_season() == "blocked"
        assert archive_service.get_season_years() == []
        assert bet_service.load_all()["race_bets"] != {}
        r = client.post("/admin/season/switch")
        assert r.status_code == 302
        us.delete("adm")
        rdm.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_switch_season_archives_then_pulls_next_year(app, client, monkeypatch):
    """Pinned season over (no upcoming race) -> archive old season, clear bets,
    increment pin, clear season data — even if the next year's calendar is not
    pullable yet (the weekly refresh fetches it later)."""
    from app.race_data_manager import race_data_manager as rdm
    from app.services.settings_service import settings_service
    from datetime import timedelta
    from app.timezone_utils import timezone_utils

    with app.app_context():
        archive_service._store.save({"seasons": {}})
        settings_service._store.save({"season": "2026", "mail": {}})
        us = _admin_client(client)
        uid = us.id_of("adm")
        past = timezone_utils.utc_now() - timedelta(days=5)
        rdm.save_races({"races": [{"id": "test_2026", "name": "Test GP", "round": 1,
                                   "date": past.date().isoformat(), "time": "14:00:00Z", "sessions": []}]})
        bet_service.save_all({"race_bets": {"test_2026:Race": {
            "status": "resolved", "resolved_at": "2026-01-01T00:00:00+00:00",
            "user_bets": {uid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 4, "created_at": ""}}}}, "metadata": {}})

        # next year's calendar not available yet -> still switches, schedule kept
        monkeypatch.setattr(rdm, "fetch_season_schedule", lambda year: None)
        assert bet_service.switch_season() == "opened"
        assert archive_service.get_season_years() == ["2026"]
        assert archive_service.get_season("2026")["races"]["test_2026"]["totals"] == {uid: 4}
        assert archive_service.get_season("2026")["races"]["test_2026"]["name"] == "Test GP"
        assert bet_service.load_all()["race_bets"] == {}
        assert settings_service.get_season() == "2027"
        assert rdm.get_all_races() == []  # season data cleared until the new pull

        # weekly refresh later pulls the pinned 2027 season -> schedule swapped
        monkeypatch.setattr(rdm, "fetch_f1_api_data", lambda: {"MRData": {"RaceTable": {"Races": [{
            "season": "2027", "round": "1", "raceName": "Bahrain GP",
            "date": past.date().isoformat(), "time": "15:00:00Z",
            "Circuit": {"circuitName": "Sakhir", "Location": {"locality": "Sakhir", "country": "Bahrain"}},
        }]}}})
        assert rdm.update_races_from_api() is True
        assert rdm.get_season_year() == "2027"
        assert [r["id"] for r in rdm.get_all_races()] == ["bahrain_gp_2027"]
        assert not archive_service.has_season("2027")  # 2027 not archived

        us.delete("adm")
        archive_service._store.save({"seasons": {}})
        settings_service._store.save({"season": None, "mail": {}})
        rdm.save_races({"races": []})


def test_switch_season_next_year_already_archived_keeps_everything(app, client, monkeypatch):
    """Regression: if the next year is already archived, the pinned season, the
    stored schedule and the live bets must all stay untouched."""
    from app.race_data_manager import race_data_manager as rdm
    from app.services.settings_service import settings_service
    from datetime import timedelta
    from app.timezone_utils import timezone_utils

    with app.app_context():
        us = _admin_client(client)
        uid = us.id_of("adm")
        past = timezone_utils.utc_now() - timedelta(days=5)
        settings_service._store.save({"season": "2026", "mail": {}})
        rdm.save_races({"races": [{"id": "test_2026", "name": "Test GP", "round": 1,
                                   "date": past.date().isoformat(), "time": "14:00:00Z", "sessions": []}]})
        bet_service.save_all({"race_bets": {"test_2026:Race": {
            "status": "resolved", "resolved_at": "2026-01-01T00:00:00+00:00",
            "user_bets": {uid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 4, "created_at": ""}}}}, "metadata": {}})
        archive_service._store.save({"seasons": {"2027": {"races": {}}}})  # 2027 already archived

        monkeypatch.setattr(rdm, "fetch_season_schedule", lambda year: [
            {"id": "bahrain_2027", "name": "Bahrain GP", "round": 1,
             "date": past.date().isoformat(), "time": "15:00:00Z", "sessions": []}])
        assert bet_service.switch_season() == "no-new-data"
        assert settings_service.get_season() == "2026"       # pin unchanged
        assert [r["id"] for r in rdm.get_all_races()] == ["test_2026"]  # schedule untouched
        assert bet_service.load_all()["race_bets"] != {}    # bets intact, links unbroken
        assert archive_service.get_season_years() == ["2027"]

        us.delete("adm")
        archive_service._store.save({"seasons": {}})
        settings_service._store.save({"season": None, "mail": {}})
        rdm.save_races({"races": []})
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_leaderboard_includes_deleted_users(app, client):
    """Current leaderboard shows deleted accounts (uuid in bets, no user doc)
    as muted 'Deleted User' rows, ranked by their derived score."""
    with app.app_context():
        user_service.create("gone", "pw")
        uid = user_service.id_of("gone")
        user_service.create("alive", "pw")
        ua = user_service.id_of("alive")
        bet_service.save_all({"race_bets": {
            "bahrain_2026:Race": {"status": "resolved", "resolved_at": "2026-03-02T00:00:00+00:00",
                                   "user_bets": {uid: _bet(8), ua: _bet(2)}},
        }, "metadata": {}})
        user_service.delete("gone")
        client.post("/login", data={"username": "alive", "password": "pw"})
        html = client.get("/leaderboard").data.decode()
        assert "Deleted User" in html
        assert "deleted-user" in html
        # deleted user has more points -> ranked above the alive user
        assert html.index("Deleted User") < html.index("alive")
        # ... and their bet shows as "Deleted User" in the bet history card too
        history = html.split("bet-history-item")[1]
        assert "Deleted User" in history.split("bet-history-item")[0]
        user_service.delete("alive")
        bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_rename_user_keeps_uuid_and_bets(app, client):
    """Username change moves the user doc but keeps the stable id, so resolved
    bets still score; duplicate names are rejected; session follows the rename."""
    with app.app_context():
        user_service.create("old_name", "pw")
        uid = user_service.id_of("old_name")
        user_service.create("taken", "pw")
        bet_service.save_all({"race_bets": {"bahrain_2026:Race": {
            "status": "resolved", "resolved_at": "2026-03-02T00:00:00+00:00",
            "user_bets": {uid: _bet(6)}}}, "metadata": {}})

        client.post("/login", data={"username": "old_name", "password": "pw"})
        # wrong password -> no change
        r = client.post("/change_username", data={"new_username": "new_name", "current_password": "nope"})
        assert user_service.id_of("old_name") == uid and user_service.id_of("new_name") is None
        # taken name -> rejected
        client.post("/change_username", data={"new_username": "taken", "current_password": "pw"})
        assert user_service.id_of("old_name") == uid
        # valid rename
        r = client.post("/change_username", data={"new_username": "new_name", "current_password": "pw"})
        assert r.status_code == 302
        assert user_service.id_of("new_name") == uid  # same stable id
        assert user_service.get("old_name") is None
        assert user_service.get_score("new_name") == 6  # bets follow
        with client.session_transaction() as s:
            assert s["username"] == "new_name"
        user_service.delete("new_name")
        user_service.delete("taken")
        bet_service.save_all({"race_bets": {}, "metadata": {}})
