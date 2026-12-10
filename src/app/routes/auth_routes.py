from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from ..auth_decorators import login_required
from ..core import config
from ..core.logger import get_logger
from ..services.user_service import user_service
from ..services.invite_service import invite_service
from ..services.mail_service import mail_service
from ..services.password_reset_service import password_reset_service

logger = get_logger(__name__)

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/invite/<token>")
def invite(token):
    """Invite link entry point — forwards to registration with the token."""
    if invite_service.validate(token):
        return redirect(url_for("auth.register", invite=token))
    flash("This invite link is invalid or has already been used", "error")
    return redirect(url_for("main.index"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Handle user login."""
    user_service.ensure_first_admin()

    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        users = user_service.load_all()

        if username in users and user_service.verify_password(users[username]["password"], password):
            session["username"] = username
            session.permanent = bool(request.form.get("remember_me"))
            user_service.record_login(username)

            flash("Login successful!", "success")
            return redirect(url_for("main.index"))

        flash("Invalid username or password", "error")
        return redirect(url_for("main.index"))

    return redirect(url_for("main.index"))


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Handle user registration — invitation only (except the very first user)."""
    invite_token = request.values.get("invite", "")
    valid_invite = invite_service.validate(invite_token) if invite_token else None
    users = user_service.load_all()
    is_first = len(users) == 0

    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        email = request.form.get("email", "").strip()

        if not username or not password:
            flash("Username and password are required", "error")
        elif not is_first and not valid_invite:
            flash("Registration is invitation only", "error")
        elif username in users:
            flash("Username already exists", "error")
        elif email and not user_service.is_valid_email(email):
            flash("Please enter a valid email address", "error")
        else:
            user_service.create(username, password, is_admin=False, email=email or None)
            if valid_invite:
                invite_service.consume(invite_token)
            flash("Registration successful! Please login.", "success")
            return redirect(url_for("main.index"))

    if not is_first and not valid_invite:
        return render_template("auth/register.html", invitation_only=True)

    return render_template(
        "auth/register.html",
        invite_token=invite_token if valid_invite else "",
    )


@auth_bp.route("/logout")
def logout():
    """Handle user logout."""
    session.pop("username", None)
    flash("You have been logged out", "info")
    return redirect(url_for("main.index"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """Request a password reset link by username or account email.

    Always shows the same generic message so the endpoint can't be used to
    probe which usernames/emails exist.
    """
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        username = None
        if identifier:
            users = user_service.load_all()
            if identifier in users:
                username = identifier
            else:
                for name, u in users.items():
                    if (u.get("email") or "").lower() == identifier.lower():
                        username = name
                        break

        if username and mail_service.is_configured():
            email = user_service.get(username).get("email")
            if email:
                from ..services.mail_templates import reset_password_html
                token = password_reset_service.create(username)
                base_url = config.public_base_url()
                link = (f"{base_url}{url_for('auth.reset_password', token=token)}"
                        if base_url else url_for("auth.reset_password", token=token, _external=True))
                result = mail_service.send(
                    email,
                    "F1 Betting — Password Reset",
                    "A password reset was requested for your account. "
                    f"Open this link within 1 hour to choose a new password: {link}\n\n"
                    "If you did not request this, you can ignore this email.",
                    html=reset_password_html(link),
                )
                if not result["success"]:
                    logger.error("Password reset mail failed for %s: %s", username, result.get("error"))
            else:
                logger.info("Password reset requested for %s but no email on file", username)
        else:
            logger.info("Password reset requested for unknown identifier or mail not configured")

        flash("If an account with that username/email exists, a reset link has been sent.", "info")
        return redirect(url_for("main.index"))

    return render_template("auth/forgot_password.html")


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    """Set a new password with a valid single-use reset token."""
    payload = password_reset_service.validate(token)
    if not payload:
        flash("This reset link is invalid or has expired", "error")
        return redirect(url_for("main.index"))

    if request.method == "POST":
        new = request.form.get("new_password")
        confirm = request.form.get("confirm_password")
        if new != confirm:
            flash("Passwords do not match", "error")
        elif len(new) < 6:
            flash("Password must be at least 6 characters", "error")
        else:
            username = payload["username"]
            if user_service.update(username, password=user_service.hash_password(new)):
                password_reset_service.consume(token)
                flash("Password changed successfully! Please login.", "success")
                return redirect(url_for("main.index"))
            flash("User no longer exists", "error")
            return redirect(url_for("main.index"))

    return render_template("auth/reset_password.html", token=token)
