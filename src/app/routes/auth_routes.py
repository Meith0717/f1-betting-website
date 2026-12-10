from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from ..auth_decorators import login_required
from ..services.user_service import user_service
from ..services.invite_service import invite_service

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
