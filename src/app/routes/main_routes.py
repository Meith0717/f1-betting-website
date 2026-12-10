from flask import Blueprint, abort, render_template, session, redirect, url_for, request, flash
from ..auth_decorators import login_required
from ..core.logger import get_logger
from ..race_data_manager import race_data_manager
from ..services import bet_service
from ..services.archive_service import archive_service
from ..services.password_reset_service import password_reset_service
from ..services.user_service import user_service
from ..services.view_models import build_overview_context
from datetime import datetime
from typing import Dict
import pytz

logger = get_logger(__name__)

main_bp = Blueprint("main", __name__)


@main_bp.route("/legal-notice")
def legal_notice():
    """Legal notice and information page."""
    return render_template("legal_notice.html")


@main_bp.route("/help")
def help_page():
    """Help page explaining how to play the game."""
    return render_template("help.html")


@main_bp.route("/")
def index():
    """Main index — welcome page or user dashboard."""
    logger.info("Main index route accessed")

    # Race data with timezone info
    try:
        next_race = race_data_manager.get_next_race()
        next_session = race_data_manager.get_next_session()
        upcoming_races = race_data_manager.get_upcoming_races(limit=3)

        if next_race:
            next_race = race_data_manager.add_timezone_info_to_race(next_race)
        if next_session:
            next_session = race_data_manager.add_timezone_info_to_session(next_session)
        upcoming_races = race_data_manager.add_timezone_info_to_races(upcoming_races)
    except Exception as e:
        logger.error("Error getting race data: %s", e)
        next_race, next_session, upcoming_races = None, None, []

    # Auto-close expired bets
    try:
        closed = bet_service.check_and_close_expired()
        if closed:
            logger.info("Closed bets for %d started races", closed)
    except Exception as e:
        logger.error("Error checking expired bets: %s", e)

    if "username" not in session:
        return render_template("welcome.html", user_count=len(user_service.load_all()))

    # Logged-in user dashboard
    try:
        username = session["username"]
        users = user_service.load_all()
        leaderboard = user_service.get_leaderboard()
        rank = user_service.get_rank(username)
        overview = build_overview_context(
            bet_service, race_data_manager, username, next_race, next_session
        )
        overview["user_score"] = user_service.get_score(username)

        from ..services.view_models import season_view_state
        view_state = season_view_state(race_data_manager, bet_service, archive_service)
        # In 'closed' with an archive (e.g. right after purging season data), the
        # rank card shows the archived season's rank/score; otherwise the live ones
        archive_years = archive_service.get_season_years()
        has_archive = view_state == "closed" and bool(archive_years)
        if has_archive:
            season_year = archive_years[0]
            totals: Dict[str, int] = {}
            for race in archive_service.get_season(season_year).get("races", {}).values():
                for uid, pts in race.get("totals", {}).items():
                    totals[uid] = totals.get(uid, 0) + pts
            board = sorted(totals.items(), key=lambda kv: -kv[1])
            uid = user_service.id_of(username)
            overview["user_score"] = totals.get(uid, 0) if uid else 0
            rank = next((i + 1 for i, (u, _) in enumerate(board) if u == uid), None)
        else:
            season_year = race_data_manager.get_season_year() if view_state == "closed" else None
        return render_template(
            "user/overview.html",
            username=username,
            view_state=view_state,
            has_archive=has_archive,
            season_year=season_year,
            is_admin=user_service.is_admin(username),
            users=users,
            sorted_users=leaderboard,
            user_rank=rank,
            next_race=next_race,
            next_session=next_session,
            upcoming_races=upcoming_races,
            driver_teams=race_data_manager.get_driver_teams(),
            driver_short_names=race_data_manager.get_driver_short_names(),
            **overview,
        )
    except Exception as e:
        logger.error("Error rendering dashboard: %s", e)
        flash("Error loading dashboard data", "error")
        # Never redirect to main.index here — that would loop on a persistent error
        abort(500)


@main_bp.route("/history")
@login_required
def history():
    """Archive page for one season (?season=YYYY, newest by default): season
    leaderboard (sum of weekend totals) + per-weekend points summary. Keyed by
    stable user id; names resolved at render time ('Deleted User' fallback)."""
    years = archive_service.get_season_years()  # newest first
    selected = request.args.get("season")
    if selected not in years:
        selected = years[0] if years else None

    season_lb, weekends = [], []
    if selected:
        races = archive_service.get_season(selected).get("races", {})
        totals: Dict[str, int] = {}
        for race in races.values():
            for uid, pts in race.get("totals", {}).items():
                totals[uid] = totals.get(uid, 0) + pts
        season_lb = sorted(
            ((user_service.name_of(u) or "Deleted User", p) for u, p in totals.items()),
            key=lambda kv: (-kv[1], kv[0]),
        )
        for race_id, race in races.items():
            standings = sorted(
                ((user_service.name_of(uid) or "Deleted User", pts)
                 for uid, pts in race.get("totals", {}).items()),
                key=lambda kv: (-kv[1], kv[0]),
            )
            weekends.append({"id": race_id, **race, "standings": standings})
        weekends.sort(key=lambda r: (r.get("date") or "", r.get("round") or 0))

    # Charts: cumulative points per user over the season's rounds, plus
    # points gained per round (delta) as a stacked bar chart
    chart = {"rounds": [], "series": []}
    chart_delta = {"rounds": [], "series": []}
    if selected:
        races = archive_service.get_season(selected).get("races", {})
        ordered = sorted(races.items(), key=lambda kv: (kv[1].get("date") or "", kv[1].get("round") or 0))
        # an archived season can exist without weekends (e.g. nothing resolved) — guard n=0
        rounds = [r.get("round") or i + 1 for i, (_, r) in enumerate(ordered)]
        chart["rounds"] = chart_delta["rounds"] = rounds
        # per-round totals, then per-user series with one value per round for
        # EVERY user (0 when they didn't score / carried-forward cumulative),
        # so X positions align across all series
        round_totals = [dict(race.get("totals", {})) for _, race in ordered]
        uids = sorted({uid for rt in round_totals for uid in rt})
        cum: Dict[str, int] = {u: 0 for u in uids}
        per_round: Dict[str, list] = {u: [] for u in uids}
        delta: Dict[str, list] = {u: [] for u in uids}
        for rt in round_totals:
            for uid in uids:
                pts = rt.get(uid, 0)
                cum[uid] += pts
                per_round[uid].append(cum[uid])
                delta[uid].append(pts)
        palette = ["#e10600", "#4da3ff", "#3ddc84", "#ffb020", "#c792ea", "#ff7ab8", "#2dd4bf", "#9aa7bd"]
        order = sorted(cum.items(), key=lambda kv: -kv[1])
        chart["series"] = [
            {"name": user_service.name_of(u) or "Deleted User",
             "color": palette[i % len(palette)],
             "points": per_round.get(u, [])}
            for i, (u, _) in enumerate(order)
        ]
        chart_delta["series"] = [
            {"name": user_service.name_of(u) or "Deleted User",
             "color": palette[i % len(palette)],
             "points": delta.get(u, [])}
            for i, (u, _) in enumerate(order)
        ]
        chart["max"] = max((v for s in chart["series"] for v in s["points"]), default=1) or 1
        # Precompute grouped-bar geometry in Python (Jinja set-inside-loop does
        # not persist across iterations): per round, one bar per user side by
        # side, so each user's points are individually readable
        W, H, L, R, T, B = 640, 240, 34, 8, 10, 22
        n = len(rounds)
        ns = max(len(chart_delta["series"]), 1)
        iw, ih = W - L - R, H - T - B
        group_w = (iw / n - 6) if n else 0
        bw = group_w / ns - 2
        chart_delta["max"] = max((v for s in chart_delta["series"] for v in s["points"]), default=1) or 1
        bars = []
        for i, rt in enumerate(round_totals):
            gx = L + (i / n) * iw + 3
            segments = []
            for j, s in enumerate(chart_delta["series"]):
                v = s["points"][i] if s["points"] and len(s["points"]) > i else 0
                if v > 0:
                    seg_h = (v / chart_delta["max"]) * ih
                    segments.append({
                        "x": round(gx + j * (bw + 2), 1),
                        "y": round(T + ih - seg_h, 1),
                        "h": round(seg_h, 1),
                        "color": s["color"],
                        "series": j,
                    })
            bars.append({"round": rounds[i], "cx": round(gx + group_w / 2, 1), "segments": segments})
        chart_delta["bars"] = bars
        chart_delta["geom"] = {"W": W, "H": H, "L": L, "R": R, "T": T, "B": B, "bw": round(bw, 1)}

    idx = years.index(selected) if selected in years else -1
    prev_year = years[idx + 1] if 0 <= idx < len(years) - 1 else None  # older season
    next_year = years[idx - 1] if idx > 0 else None                     # newer season
    return render_template(
        "history.html",
        username=session["username"],
        years=years, year=selected,
        season_lb=season_lb, weekends=weekends, chart=chart, chart_delta=chart_delta,
        prev_year=prev_year, next_year=next_year,
    )


@main_bp.route("/leaderboard")
@login_required
def leaderboard():
    """Leaderboard page: standings on top, full bet history (all past race
    cards with per-pick scoring) directly underneath."""
    username = session["username"]
    from ..services import bet_service
    from ..services.view_models import build_betting_dashboard
    from ..race_data_manager import race_data_manager
    races = build_betting_dashboard(bet_service, race_data_manager)
    races_with_bets = {k: v for k, v in races.items() if v["bet_count"] > 0}
    return render_template(
        "leaderboard.html",
        username=username,
        is_admin=user_service.is_admin(username),
        sorted_users=user_service.get_leaderboard(),
        user_rank=user_service.get_rank(username),
        races_with_bets=races_with_bets,
        driver_teams=race_data_manager.get_driver_teams(),
    )


@main_bp.route("/profile")
@login_required
def profile():
    """User profile page."""
    return render_template(
        "user/profile.html",
        username=session["username"],
        is_admin=user_service.is_admin(session["username"]),
        users=user_service.load_all(),
    )


@main_bp.route("/change_password", methods=["GET", "POST"])
@login_required
def change_password():
    """Handle password change."""
    if request.method == "POST":
        current = request.form.get("current_password")
        new = request.form.get("new_password")
        confirm = request.form.get("confirm_password")

        username = session["username"]
        users = user_service.load_all()

        if not user_service.verify_password(users[username]["password"], current):
            flash("Current password is incorrect", "error")
        elif new != confirm:
            flash("New passwords do not match", "error")
        elif len(new) < 6:
            flash("Password must be at least 6 characters", "error")
        else:
            user_service.update(username, password=user_service.hash_password(new))
            flash("Password changed successfully!", "success")
            return redirect(url_for("main.profile"))

    return render_template("user/change_password.html", username=session["username"])


@main_bp.route("/profile/email", methods=["GET", "POST"])
@login_required
def change_email():
    """Change-email page (GET) and handler (POST — requires current password)."""
    username = session["username"]

    if request.method == "POST":
        current = request.form.get("current_password")
        new_email = request.form.get("new_email", "").strip()

        if not user_service.verify_password(user_service.get(username)["password"], current):
            flash("Current password is incorrect", "error")
        elif not user_service.is_valid_email(new_email):
            flash("Please enter a valid email address", "error")
        else:
            user_service.update(username, email=new_email)
            flash("Email address updated!", "success")
            return redirect(url_for("main.profile"))

    return render_template("user/change_email.html", username=username, email=user_service.get(username).get("email"))


@main_bp.route("/profile/delete", methods=["GET", "POST"])
@login_required
def delete_account():
    """Delete-account page (GET) and handler (POST — requires password, not last admin)."""
    username = session["username"]

    if request.method == "GET":
        return render_template(
            "user/delete_account.html",
            username=username,
            is_last_admin=user_service.is_admin(username) and user_service.count_admins() <= 1,
        )

    password = request.form.get("password", "")

    if not user_service.verify_password(user_service.get(username)["password"], password):
        flash("Incorrect password — account not deleted", "error")
        return redirect(url_for("main.profile"))

    if user_service.is_admin(username) and user_service.count_admins() <= 1:
        flash("Cannot delete the last admin account", "error")
        return redirect(url_for("main.profile"))

    # Bets stay (keyed by the stable id) and show as "Deleted User"; push
    # subscriptions, personal data and open reset links die with the account.
    password_reset_service.revoke_for_user(username)
    user_service.delete(username)
    session.pop("username", None)
    flash("Your account has been deleted. Goodbye!", "info")
    return redirect(url_for("main.index"))


@main_bp.route("/races")
@login_required
def races():
    """Show all F1 races, split into upcoming and past."""
    now = datetime.now(pytz.UTC)
    upcoming, past = [], []

    for race in race_data_manager.get_all_races():
        race_tz = race_data_manager.add_timezone_info_to_race(race)
        race_dt = race_data_manager.get_race_datetime(race)
        if race_dt:
            if not race_dt.tzinfo:
                race_dt = pytz.UTC.localize(race_dt)
            if race_dt > now:
                upcoming.append(race_tz)
            elif not race.get("canceled"):
                past.append(race_tz)

    return render_template(
        "races/list.html", upcoming_races=upcoming, past_races=past
    )
