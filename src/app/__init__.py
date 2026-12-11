from flask import Flask, request, abort
import os
from datetime import timedelta

from .core import config
from .core.logger import setup_logging


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = config.secret_key()
    # "Remember me" sessions live 30 days instead of browser-session only
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
    # Session cookie hardening — Secure only when behind HTTPS (prod), SameSite=Lax
    # blocks cross-site POSTs from sending the cookie, HttpOnly keeps it from JS
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = bool(config.public_base_url() and config.public_base_url().startswith("https://"))
    # Cache-busting version for static assets — max mtime of css/js files,
    # so browsers refetch whenever any stylesheet or script changes
    static_dir = os.path.join(app.root_path, "static")
    mtimes = []
    for sub in ("css", "js"):
        d = os.path.join(static_dir, sub)
        if os.path.isdir(d):
            mtimes.extend(os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    app.config["STATIC_VERSION"] = str(int(max(mtimes))) if mtimes else "1"

    log_dir = os.path.join(app.instance_path, "logs") if app.instance_path else "logs"
    setup_logging(log_dir)

    # Wire service dependencies (avoids circular imports at module level)
    from .race_data_manager import race_data_manager
    from .push_manager import push_manager
    from .services import bet_service, resolution_service, user_service, notification_service

    bet_service.set_race_manager(race_data_manager)
    bet_service.set_user_service(user_service)
    user_service.set_bet_service(bet_service)
    resolution_service.set_dependencies(bet_service, race_data_manager)
    notification_service.set_push_manager(push_manager)

    # One-time backfill: stable user ids + re-key bet pools (idempotent)
    from .services.user_service import backfill_user_ids
    backfill_user_ids(bet_service, user_service)

    # One-time settings migration: pin the season from the stored schedule,
    # fold a legacy 'mail_config' store into settings (idempotent)
    from .services.settings_service import settings_service
    settings_service.migrate(race_data_manager)

    # One-time cleanup: drop the legacy 'invites' store row (idempotent)
    from .services.link_service import drop_legacy_invites_store
    drop_legacy_invites_store()

    # Import and register blueprints from routes package
    from .routes import (
        main_bp, auth_bp, admin_bp, betting_bp, notifications_bp, system_bp,
    )

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(betting_bp)
    app.register_blueprint(notifications_bp)
    app.register_blueprint(system_bp)

    # CSRF protection — validate token on every state-changing request
    from .core.csrf import generate_csrf_token, validate_csrf

    @app.before_request
    def csrf_protect():
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not app.config.get("WTF_CSRF_ENABLED", True):
                return  # tests disable CSRF via WTF_CSRF_ENABLED=False
            # Token from form field (HTML forms) or header (fetch/JSON calls)
            submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not validate_csrf(submitted):
                abort(400, "CSRF token missing or invalid")

    # Make csrf_token() available in all templates
    app.jinja_env.globals["csrf_token"] = generate_csrf_token

    # is_admin for the base template's admin nav link (session-derived)
    @app.context_processor
    def inject_is_admin():
        from flask import session
        from .services import user_service
        username = session.get("username")
        return {"is_admin": bool(username) and user_service.is_admin(username)}

    # Custom Jinja filters
    @app.template_filter("date_fmt")
    def date_fmt(value, fmt="%d.%m.%Y"):
        """Format an ISO date string (YYYY-MM-DD) into a display format."""
        if not value:
            return ""
        from datetime import datetime
        try:
            return datetime.strptime(str(value)[:10], "%Y-%m-%d").strftime(fmt)
        except ValueError:
            return str(value)

    @app.template_filter("date_range")
    def date_range(start, end):
        """Format a date range: 'DD.MM - DD.MM.YYYY' from two ISO date strings."""
        if not start or not end:
            return ""
        from datetime import datetime
        try:
            s = datetime.strptime(str(start)[:10], "%Y-%m-%d")
            e = datetime.strptime(str(end)[:10], "%Y-%m-%d")
            if s.year == e.year and s.month == e.month:
                return f"{s.strftime('%d.%m')} - {e.strftime('%d.%m.%Y')}"
            return f"{s.strftime('%d.%m.%Y')} - {e.strftime('%d.%m.%Y')}"
        except ValueError:
            return f"{start} - {end}"

    # Start the event manager for time-based notifications
    from .event_manager import event_manager

    event_manager.start()
    event_manager.start_race_push_job()
    event_manager.start_maintenance_job()

    return app
