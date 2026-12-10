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
        view_state = season_view_state(race_data_manager, bet_service)
        return render_template(
            "user/overview.html",
            username=username,
            view_state=view_state,
            season_year=race_data_manager.get_season_year() if view_state == "closed" else None,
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
    """Archive/history page: per-season, per-weekend points of every user.
    Archived seasons are immutable and keyed by stable user id; names are
    resolved at render time (deleted accounts show as 'Deleted User')."""
    seasons = []
    for year in archive_service.get_season_years():
        race_entries = []
        for race_id, race in archive_service.get_season(year).get("races", {}).items():
            standings = sorted(
                ((user_service.name_of(uid) or "Deleted User", pts)
                 for uid, pts in race.get("totals", {}).items()),
                key=lambda kv: (-kv[1], kv[0]),
            )
            race_entries.append({"id": race_id, **race, "standings": standings})
        race_entries.sort(key=lambda r: (r.get("date") or "", r.get("round") or 0))
        seasons.append({"year": year, "races": race_entries})
    return render_template("history.html", seasons=seasons)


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
