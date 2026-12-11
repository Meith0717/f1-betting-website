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

        # Rank card + hero show the last archived season when there is no live
        # season data (empty schedule after a switch, or pinned season archived);
        # otherwise the live standings
        pin_year = race_data_manager.get_season_year()
        archive_years = archive_service.get_season_years()
        races = race_data_manager.get_all_races()
        if archive_years and (not races or (pin_year and archive_service.has_season(pin_year))):
            season_year = archive_years[0]
            av = _archive_view(season_year)
            leaderboard = [
                (name, {"score": pts}) for name, pts in av["season_lb"]
            ]
            totals: Dict[str, int] = {}
            for race in archive_service.get_season(season_year).get("races", {}).values():
                for uid, pts in race.get("totals", {}).items():
                    totals[uid] = totals.get(uid, 0) + pts
            board = sorted(totals.items(), key=lambda kv: -kv[1])
            uid = user_service.id_of(username)
            overview["user_score"] = totals.get(uid, 0) if uid else 0
            rank = next((i + 1 for i, (u, _) in enumerate(board) if u == uid), None)
        else:
            season_year = None
        return render_template(
            "user/overview.html",
            username=username,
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

def _archive_view(year: str) -> Dict:
    """Shared archive view data: season_lb, weekends, chart (cumulative)."""
    out = {"season_lb": [], "weekends": [], "chart": {"rounds": [], "series": []}}
    if not year:
        return out
    races = archive_service.get_season(year).get("races", {})
    totals: Dict[str, int] = {}
    for race in races.values():
        for uid, pts in race.get("totals", {}).items():
            totals[uid] = totals.get(uid, 0) + pts
    out["season_lb"] = sorted(
        ((user_service.name_of(u) or "Deleted User", p) for u, p in totals.items()),
        key=lambda kv: (-kv[1], kv[0]),
    )
    weekends = []
    for race_id, race in races.items():
        standings = sorted(
            ({"name": user_service.name_of(uid) or "Deleted User", "pts": pts, "uid": uid}
             for uid, pts in race.get("totals", {}).items()),
            key=lambda s: (-s["pts"], s["name"]),
        )
        weekends.append({"id": race_id, **race, "standings": standings})
    weekends.sort(key=lambda r: (r.get("date") or "", r.get("round") or 0))
    out["weekends"] = weekends

    chart = out["chart"]
    ordered = sorted(races.items(), key=lambda kv: (kv[1].get("date") or "", kv[1].get("round") or 0))
    # an archived season can exist without weekends — guard n=0
    rounds = [r.get("round") or i + 1 for i, (_, r) in enumerate(ordered)]
    chart["rounds"] = rounds
    round_totals = [dict(race.get("totals", {})) for _, race in ordered]
    uids = sorted({uid for rt in round_totals for uid in rt})
    cum: Dict[str, int] = {u: 0 for u in uids}
    per_round: Dict[str, list] = {u: [] for u in uids}
    for rt in round_totals:
        for uid in uids:
            cum[uid] += rt.get(uid, 0)
            per_round[uid].append(cum[uid])
    palette = ["#e10600", "#4da3ff", "#3ddc84", "#ffb020", "#c792ea", "#ff7ab8", "#2dd4bf", "#9aa7bd"]
    order = sorted(cum.items(), key=lambda kv: -kv[1])
    chart["series"] = [
        {"name": user_service.name_of(u) or "Deleted User", "color": palette[i % len(palette)],
         "points": per_round.get(u, [])}
        for i, (u, _) in enumerate(order)
    ]
    chart["max"] = max((v for s in chart["series"] for v in s["points"]), default=1) or 1
    out["colors"] = {uid: palette[i % len(palette)] for i, (uid, _) in enumerate(order)}
    return out


@main_bp.route("/history")
@login_required
def history():
    """Archive lives on the leaderboard now — redirect with the newest
    archived season preselected (falls back to the plain leaderboard)."""
    years = archive_service.get_season_years()  # newest first
    if years:
        return redirect(url_for("main.leaderboard", season=years[0]))
    return redirect(url_for("main.leaderboard"))


@main_bp.route("/leaderboard")
@login_required
def leaderboard():
    """Leaderboard page. No ?season= (or season=current): live standings on top,
    full bet history underneath. ?season=YYYY for an archived season: final
    standings (podium), season charts and the weekend list."""
    username = session["username"]
    years = archive_service.get_season_years()  # newest first
    selected = request.args.get("season")
    if selected and selected not in years:
        selected = None
    if selected:
        av = _archive_view(selected)
        return render_template(
            "leaderboard.html",
            username=username,
            is_admin=user_service.is_admin(username),
            years=years, selected_season=selected,
            current_season=race_data_manager.get_season_year(),
            season_lb=av["season_lb"], weekends=av["weekends"],
            chart=av["chart"], colors=av["colors"],
        )
    from ..services.view_models import build_betting_dashboard
    races = build_betting_dashboard(bet_service, race_data_manager)
    races_with_bets = {k: v for k, v in races.items() if v["bet_count"] > 0}
    return render_template(
        "leaderboard.html",
        username=username,
        is_admin=user_service.is_admin(username),
        years=years, selected_season=None,
        current_season=race_data_manager.get_season_year(),
        sorted_users=user_service.get_leaderboard(),
        user_rank=user_service.get_rank(username),
        races_with_bets=races_with_bets,
        driver_teams=race_data_manager.get_driver_teams(),
    )


@main_bp.route("/profile")
@login_required
def profile():
    """User profile page."""
    from ..push_manager import push_manager
    username = session["username"]
    return render_template(
        "user/profile.html",
        username=username,
        is_admin=user_service.is_admin(username),
        users=user_service.load_all(),
        subscriptions=push_manager.get_user_subscriptions(username),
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


@main_bp.route("/change_username", methods=["GET", "POST"])
@login_required
def change_username():
    """Handle username change. Bets and history follow automatically via the
    stable user id."""
    username = session["username"]
    if request.method == "POST":
        current = request.form.get("current_password")
        new = request.form.get("new_username", "").strip()

        users = user_service.load_all()
        if not user_service.verify_password(users[username]["password"], current):
            flash("Current password is incorrect", "error")
        elif not new:
            flash("Username is required", "error")
        elif new != username and new in users:
            flash("Username already exists", "error")
        elif not user_service.rename(username, new):
            flash("Could not change username", "error")
        else:
            session["username"] = new
            flash(f"Username changed to {new}!", "success")
            return redirect(url_for("main.profile"))

    return render_template("user/change_username.html", username=username)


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
