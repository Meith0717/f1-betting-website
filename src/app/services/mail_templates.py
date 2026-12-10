"""HTML email templates — Jinja2 rendering from app/templates/mail/."""

import os

from jinja2 import Environment, FileSystemLoader, select_autoescape

_env = Environment(
    loader=FileSystemLoader(os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")),
    autoescape=select_autoescape(["html"]),
)


def render(template_name: str, **context) -> str:
    """Render a mail template, e.g. render('mail/test_email.html', receiver_name='Alex')."""
    return _env.get_template(template_name).render(**context)


def test_email_html(receiver: str = "") -> str:
    receiver_name = receiver.split("@")[0] if receiver else ""
    return render("mail/test_email.html", receiver_name=receiver_name)


def invite_email_html(link: str) -> str:
    return render("mail/invite_email.html", link=link)


def reset_password_html(link: str) -> str:
    return render("mail/reset_password.html", link=link)
