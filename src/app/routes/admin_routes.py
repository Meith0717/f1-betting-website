from flask import (
    Blueprint, Response, render_template, request, redirect, url_for,
    session, flash,
)
from ..auth_decorators import admin_required
from ..core import config
from ..core.logger import get_logger, get_log_file_path, get_event_log_file_path
from ..race_data_manager import race_data_manager
from ..event_manager import event_manager
from ..push_manager import push_manager
from ..services.user_service import user_service
from ..services.bet_service import bet_service
from ..services.resolution_service import resolution_service
from ..services.mail_service import mail_service
from ..services.invite_service import invite_service, INVITE_MAX_AGE
from ..services.password_reset_service import password_reset_service, RESET_MAX_AGE
from ..services.mail_templates import invite_email_html, reset_password_html
import os
from datetime import datetime, timedelta

logger = get_logger(__name__)

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


_EVENT_LABELS = [
    ("race_1h_before", "1h before race", "bell"),
    ("qualifying_start", "Qualifying start", "flag"),
    ("race_start", "Race start", "flag"),
    ("resolve_attempt", "Resolve attempt", "check"),
    ("weekend_overview", "Weekend overview", "calendar"),
    ("maintenance_job", "Maintenance job", "gear"),
    ("weekly_refresh", "Weekly refresh", "gear"),
]


def _relative(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    if total <= 0:
        return "now"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"in {days}d {hours}h"
    if hours:
        return f"in {hours}h {minutes}min"
    return f"in {minutes}min"


def _require_user(username):
    """Fetch a user or flash 'not found' and return None."""
    user = user_service.get(username)
    if user is None:
        flash(f"User {username} not found", "error")
    return user


def _race_id_from(race_id):
    """Race id from the URL or the POST form; flash + None if missing."""
    race_id = race_id or request.form.get("race_id")
    if not race_id:
        flash("No race selected", "error")
    return race_id


def _event_display_entries():
    """Pending events enriched for mobile display: label, local time, relative."""
    from ..timezone_utils import timezone_utils

    now = timezone_utils.utc_now()
    entries = []
    for e in event_manager.list_events():
        eid = e["id"]
        label, icon = "Event", "clock"
        for prefix, lbl, ic in _EVENT_LABELS:
            if eid.startswith(prefix + "_"):
                label, icon = lbl, ic
                break
        trig = datetime.fromisoformat(e["trigger_time"])
        entries.append(
            {
                "id": eid,
                "label": label,
                "icon": icon,
                "trigger_local": trig.astimezone(timezone_utils.local_timezone).strftime(
                    "%a %d.%m %H:%M"
                ),
                "relative": _relative(trig - now),
            }
        )
    return entries


@admin_bp.route("/")
@admin_required
def admin_dashboard():
    """Admin hub: stats overview + links to the admin sub-pages."""
    logger.info("Admin dashboard accessed")

    users = user_service.load_all()
    from ..services.view_models import season_view_state
    from ..services.archive_service import archive_service

    return render_template(
        "admin/dashboard.html",
        users=users,
        total_points=user_service.total_points(),
        races=race_data_manager.get_all_races(),
        active_event_count=len(event_manager.list_events()),
        season_state=season_view_state(race_data_manager, archive_service),
        season_year=race_data_manager.get_season_year(),
    )


@admin_bp.route("/races")
@admin_required
def admin_races():
    """Admin sub-page: race data management + cancel/reactivate + season switch."""
    from ..services.archive_service import archive_service
    from ..services.view_models import season_view_state
    year = race_data_manager.get_season_year()
    archived = bool(year and archive_service.has_season(year)) or (year is None and bool(archive_service.get_season_years()))
    next_race = race_data_manager.get_next_race()
    state = season_view_state(race_data_manager, archive_service)
    return render_template(
        "admin/races.html",
        races=race_data_manager.get_all_races(),
        canceled_race_ids=race_data_manager.get_canceled_race_ids(),
        season_state=state,
        season_year=year,
        next_race=next_race,
        can_close=next_race is None and not archived,
        # Open Season only makes sense when the current season is closed
        # and we're waiting for new (unarchived) calendar data
        can_open=state == "closed",
    )


@admin_bp.route("/users")
@admin_required
def admin_users():
    """Admin sub-page: user management & security."""
    from ..timezone_utils import timezone_utils

    now = timezone_utils.utc_now()

    def _link_entries(store_items, max_age, kind, label_of):
        """Active (unused, unexpired) links as display dicts, newest first."""
        out = []
        for token_hash, entry in store_items.items():
            try:
                created = datetime.fromisoformat(entry.get("created_at", ""))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=now.tzinfo)
            except (ValueError, TypeError):
                continue
            expires = created + timedelta(seconds=max_age)
            if entry.get("used") or expires <= now:
                continue  # only open, unused links are listed
            out.append({
                "kind": kind,
                "label": label_of(entry),
                "created": created.strftime("%d.%m.%Y %H:%M"),
                "status": f"expires {_relative(expires - now)}",
                "_created_dt": created,
            })
        return out

    links = (
        _link_entries(invite_service.list_invites(), INVITE_MAX_AGE, "invite",
                      lambda e: e.get("email") or "no email")
        + _link_entries(password_reset_service.list_resets(), RESET_MAX_AGE, "reset",
                        lambda e: e.get("username") or "?")
    )
    links.sort(key=lambda l: l["_created_dt"], reverse=True)
    for l in links:
        del l["_created_dt"]

    return render_template(
        "admin/users.html",
        users=user_service.load_all(),
        sorted_users=user_service.get_leaderboard(),
        invite_link=request.args.get("invite", ""),
        reset_link=request.args.get("reset_link", ""),
        links=links,
    )


@admin_bp.route("/links/purge", methods=["POST"])
@admin_required
def purge_links():
    """Purge the whole links table (all open/used invite + reset links)."""
    from ..services.link_service import purge_all_links
    count = purge_all_links(invite_service._store)  # purge the shared links store
    flash(f"Purged {count} link(s) — all generated links are now invalid", "success" if count else "info")
    return redirect(url_for("admin.admin_users"))


@admin_bp.route("/system")
@admin_required
def admin_system():
    """Admin sub-page: logs and active events."""
    return render_template(
        "admin/system.html",
        active_events=_event_display_entries(),
    )


@admin_bp.route("/mail")
@admin_required
def admin_mail():
    """Admin sub-page: mail server settings + test email."""
    return render_template(
        "admin/mail.html",
        mail_config=mail_service.get_masked(),
    )


@admin_bp.route("/mail-settings", methods=["POST"])
@admin_required
def save_mail_settings():
    """Save SMTP settings; empty password keeps the stored one."""
    try:
        port = int(request.form.get("port", "587"))
    except ValueError:
        flash("Port must be a number", "error")
        return redirect(url_for("admin.admin_mail"))
    mail_service.save(
        host=request.form.get("host", ""),
        port=port,
        username=request.form.get("username", ""),
        password=request.form.get("password", ""),
        from_address=request.form.get("from_address", ""),
        use_tls=bool(request.form.get("use_tls")),
    )
    flash("Mail server settings saved", "success")
    return redirect(url_for("admin.admin_mail"))


@admin_bp.route("/mail-test", methods=["POST"])
@admin_required
def send_test_mail():
    """Send a test email to the given receiver."""
    receiver = request.form.get("receiver", "").strip()
    result = mail_service.send_test(receiver)
    if result["success"]:
        flash(f"Test email sent to {receiver}", "success")
    else:
        flash(f"Failed to send test email: {result['error']}", "error")
    return redirect(url_for("admin.admin_mail"))


@admin_bp.route("/invites/new", methods=["POST"])
@admin_required
def create_invite():
    """Create a single-use invite link; optionally email it to the invitee."""
    email = request.form.get("email", "").strip()
    token = invite_service.create(email)
    base_url = config.public_base_url()
    if base_url:
        link = f"{base_url}{url_for('auth.invite', token=token)}"
    else:
        link = url_for("auth.invite", token=token, _external=True)
    if email and mail_service.is_configured():
        result = mail_service.send(
            email,
            "You're invited to F1 Betting",
            "You have been invited to join the private F1 Betting game:\n\n"
            f"{link}\n\nThe link is valid for 24 hours and can be used once.",
            html=invite_email_html(link),
        )
        if result["success"]:
            flash(f"Invite created and sent to {email}", "success")
        else:
            flash(f"Invite created, but email failed: {result['error']}", "error")
    else:
        flash("Invite link created", "success")
    return redirect(url_for("admin.admin_users", invite=link))


@admin_bp.route("/users/<username>/promote", methods=["POST"])
@admin_required
def promote_user(username):
    """Promote a user to admin."""
    if _require_user(username):
        user_service.update(username, is_admin=True)
        flash(f"User {username} promoted to admin", "success")
    return redirect(url_for("admin.admin_users"))


@admin_bp.route("/users/<username>/demote", methods=["POST"])
@admin_required
def demote_user(username):
    """Demote an admin to regular user (cannot demote the last admin)."""
    if not _require_user(username):
        return redirect(url_for("admin.admin_users"))

    if user_service.count_admins() <= 1:
        flash("Cannot demote the last admin. At least one admin must remain.", "error")
    else:
        user_service.update(username, is_admin=False)
        flash(f"User {username} demoted from admin", "success")
    return redirect(url_for("admin.admin_users"))


@admin_bp.route("/users/<username>/delete", methods=["POST"])
@admin_required
def delete_user(username):
    """Delete a user (cannot delete self or the last admin)."""
    if username == session.get("username"):
        flash("Cannot delete your own account", "error")
        return redirect(url_for("admin.admin_users"))

    user = _require_user(username)
    if not user:
        return redirect(url_for("admin.admin_users"))

    if user.get("is_admin", False) and user_service.count_admins() <= 1:
        flash("Cannot delete the last admin. At least one admin must remain.", "error")
    else:
        # Bets stay anonymized under the user's stable id ("Deleted User");
        # subscriptions, personal data and open reset links die with the account.
        password_reset_service.revoke_for_user(username)
        user_service.delete(username)
        flash(f"User {username} deleted successfully", "success")
    return redirect(url_for("admin.admin_users"))


@admin_bp.route("/users/<username>/send-reset-link", methods=["POST"])
@admin_required
def send_reset_link(username):
    """Mail a single-use password reset link to the user's account email.

    Users have no self-service reset endpoint (contact an admin instead) —
    this button is the admin's way to send one.
    """
    user = _require_user(username)
    if not user:
        return redirect(url_for("admin.admin_users"))

    token = password_reset_service.create(username)
    base_url = config.public_base_url()
    link = (f"{base_url}{url_for('auth.reset_password', token=token)}"
            if base_url else url_for("auth.reset_password", token=token, _external=True))

    email = user.get("email")
    if email and mail_service.is_configured():
        result = mail_service.send(
            email,
            "F1 Betting — Password Reset",
            "An admin started a password reset for your account. "
            f"Open this link within 1 hour to choose a new password: {link}\n\n"
            "If you did not ask for this, you can ignore this email.",
            html=reset_password_html(link),
        )
        if result["success"]:
            flash(f"Password reset link sent to {email}", "success")
            return redirect(url_for("admin.admin_users"))
        flash(f"Failed to send reset link: {result.get('error')}", "error")
    elif not email:
        flash(f"{username} has no email on file — copy the link below and hand it to them", "info")
    else:
        flash("Mail server is not configured — copy the link below and hand it to the user", "info")

    # No (working) mail channel: show the link in the top card for manual delivery
    return redirect(url_for("admin.admin_users", reset_link=link))


@admin_bp.route("/users/<username>/send-test-notification", methods=["POST"])
@admin_required
def send_test_notification(username):
    """Send a test push notification to a specific user."""
    if not _require_user(username):
        return redirect(url_for("admin.admin_users"))

    result = push_manager.send_to_user(
        username,
        "Test Notification",
        f"Hello {username}! This is a test notification from the admin.",
        data={"test": True, "from_admin": True},
    )

    if result.get("sent", 0) > 0:
        flash(f"Test notification sent to {username} ({result['sent']} device(s))", "success")
    else:
        flash(f"Failed: {result.get('error', 'No subscriptions or unknown error')}", "error")

    return redirect(url_for("admin.admin_users"))


@admin_bp.route("/recalculate-points", methods=["POST"])
@admin_required
def recalculate_points():
    """Re-resolve every resolved pool from its stored results (e.g. after an FIA
    correction) and recompute all points. Scores derive from bets, so the
    leaderboard updates automatically."""
    count = resolution_service.recalculate_all()
    flash(f"Recalculated points for {count} races from stored results", "success")
    return redirect(url_for("main.leaderboard"))


@admin_bp.route("/season/close", methods=["POST"])
@admin_required
def close_season():
    """Close the current season: archive all bets under the current season
    year and delete them (visible in History). Only possible when the season
    is over (no upcoming race) and not archived yet. The calendar is NOT
    cleared — the weekly refresh re-pulls it."""
    from ..services.archive_service import archive_service
    year = race_data_manager.get_season_year()
    next_race = race_data_manager.get_next_race()
    if next_race:
        flash(f"Cannot close: {next_race.get('name')} is still upcoming — wait until the season is over.", "error")
    elif year and archive_service.has_season(year):
        flash(f"Season {year} is already archived.", "info")
    elif bet_service.reset_for_new_season():
        flash(f"Season {year} archived (see History) and bets deleted — the season is closed. Open the next season once new calendar data arrives.", "success")
    else:
        flash("No bets to archive — season closed.", "info")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/season/open", methods=["POST"])
@admin_required
def open_season():
    """Open a new season: pull the calendar and check whether it is a new
    season (year not archived). Without new data the current season stays
    as it is."""
    from ..services.archive_service import archive_service
    from ..services.view_models import season_view_state
    if season_view_state(race_data_manager, archive_service) == "active":
        flash("The current season is still active — close it first before opening a new one.", "error")
        return redirect(url_for("admin.admin_races"))
    race_data_manager.update_races_from_api()
    year = race_data_manager.get_season_year()
    if year and not archive_service.has_season(year):
        flash(f"Season {year} is open — new calendar data found, betting starts at 0 points.", "success")
    else:
        flash(f"No new season data — the calendar still shows season {year or '—'}. Try again after the next race weekend.", "info")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/update-races", methods=["POST"])
@admin_required
def update_races():
    """Update race data from F1 API."""
    if race_data_manager.update_races_from_api():
        flash("Race data updated successfully from F1 API!", "success")
    else:
        flash("Failed to update race data from F1 API", "error")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/update-drivers", methods=["POST"])
@admin_required
def update_drivers():
    """Update driver data from F1 API."""
    if race_data_manager.update_drivers_from_api():
        flash("Driver data updated successfully from F1 API!", "success")
    else:
        flash("Failed to update driver data from F1 API", "error")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/cancel-race", methods=["POST"])
@admin_bp.route("/cancel-race/<race_id>", methods=["POST"])
@admin_required
def cancel_race(race_id=None):
    """Mark a race as canceled."""
    race_id = _race_id_from(race_id)
    if not race_id:
        return redirect(url_for("admin.admin_races"))

    if race_data_manager.cancel_race(race_id):
        flash(f"Race {race_id} marked as canceled!", "success")
    else:
        flash(f"Race {race_id} is already canceled or failed", "info")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/uncancel-race", methods=["POST"])
@admin_bp.route("/uncancel-race/<race_id>", methods=["POST"])
@admin_required
def uncancel_race(race_id=None):
    """Remove canceled status from a race."""
    race_id = _race_id_from(race_id)
    if not race_id:
        return redirect(url_for("admin.admin_races"))

    if race_data_manager.uncancel_race(race_id):
        flash(f"Race {race_id} marked as active!", "success")
    else:
        flash(f"Race {race_id} is not canceled or failed", "info")
    return redirect(url_for("admin.admin_races"))


@admin_bp.route("/logs/<name>")
@admin_required
def view_log(name):
    """Serve a raw log file as text/plain so it can open in a new browser tab."""
    path = {
        "app": get_log_file_path(),
        "events": get_event_log_file_path(),
    }.get(name)
    if not path or not os.path.exists(path):
        flash("Log file not found", "error")
        return redirect(url_for("admin.admin_system"))
    try:
        with open(path, "r") as f:
            content = f.read()
    except Exception as e:
        logger.error("Error reading log file %s: %s", path, e)
        flash("Error reading log file", "error")
        return redirect(url_for("admin.admin_system"))
    return Response(content, mimetype="text/plain; charset=utf-8")


