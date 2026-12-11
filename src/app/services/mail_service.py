"""
Mail service — sends emails over a configurable SMTP server.

Settings live in the 'settings' SQLite store under "mail" (admin UI) and can
be overridden/fallback via env vars: MAIL_HOST, MAIL_PORT, MAIL_USER,
MAIL_PASSWORD, MAIL_FROM, MAIL_USE_TLS.
"""

import smtplib
import ssl
from email.message import EmailMessage
from typing import Dict, Optional

from ..core import config
from ..core.db import store_lock
from ..core.logger import get_logger

logger = get_logger(__name__)


class MailService:
    """SMTP mailer with persisted settings and env fallback."""

    def __init__(self, settings=None):
        # settings: SettingsService-like object (defaults to the singleton);
        # tests can inject a fake.
        if settings is None:
            from .settings_service import settings_service
            settings = settings_service
        self._settings = settings

    # -- Settings -----------------------------------------------------------

    def get_effective(self) -> Dict:
        """Stored settings, falling back to MAIL_* env vars."""
        stored = self._settings.get_mail()
        return {
            "host": stored.get("host") or config.mail_host() or "",
            "port": int(stored.get("port") or config.mail_port() or 587),
            "username": stored.get("username") or config.mail_user() or "",
            "password": stored.get("password") or config.mail_password() or "",
            "from_address": stored.get("from_address") or config.mail_from() or "",
            "use_tls": stored.get("use_tls", config.mail_use_tls()),
        }

    def get_masked(self) -> Dict:
        """Config for display — password never leaves the server."""
        cfg = self.get_effective()
        cfg["password"] = "••••••" if cfg["password"] else ""
        cfg["password_set"] = bool(cfg["password"])
        return cfg

    def save(self, host: str, port: int, username: str, password: Optional[str],
             from_address: str, use_tls: bool) -> bool:
        """Save settings; an empty password keeps the stored one."""
        with store_lock():
            current = self._settings.get_mail()
            if not password:
                password = current.get("password", "")
            self._settings.save_mail({
                "host": host.strip(),
                "port": int(port),
                "username": username.strip(),
                "password": password,
                "from_address": from_address.strip(),
                "use_tls": bool(use_tls),
            })
        return True

    def is_configured(self) -> bool:
        cfg = self.get_effective()
        return bool(cfg["host"] and cfg["from_address"])

    # -- Sending ------------------------------------------------------------

    def send(self, to: str, subject: str, body: str, html: str = None) -> Dict:
        """Send an email (plain text, plus optional HTML alternative).

        Returns {"success": bool, "error": str}.
        """
        cfg = self.get_effective()
        if not self.is_configured():
            return {"success": False, "error": "Mail server not configured"}
        if not to or "@" not in to:
            return {"success": False, "error": "Invalid recipient address"}

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = cfg["from_address"]
        msg["To"] = to
        msg.set_content(body)
        if html:
            msg.add_alternative(html, subtype="html")

        try:
            if int(cfg["port"]) == 465:
                server = smtplib.SMTP_SSL(cfg["host"], 465, context=ssl.create_default_context(), timeout=15)
            else:
                server = smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=15)
                if cfg["use_tls"]:
                    server.starttls(context=ssl.create_default_context())
            with server:
                if cfg["username"]:
                    server.login(cfg["username"], cfg["password"])
                server.send_message(msg)
            # Never log the recipient address — emails are personal data
            logger.info("Mail sent (%s)", subject)
            return {"success": True, "error": ""}
        except Exception as e:
            logger.error("Failed to send mail (%s): %s", subject, e)
            return {"success": False, "error": str(e)}

    def send_test(self, to: str) -> Dict:
        """Send a test email (templated HTML + plain text) to verify the configuration."""
        from .mail_templates import test_email_html

        return self.send(
            to,
            "F1 Betting — Test Email",
            "This is a test email from your F1 Betting server. The mail configuration works!",
            html=test_email_html(to),
        )


mail_service = MailService()
