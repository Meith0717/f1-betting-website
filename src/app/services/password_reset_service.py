"""
Password reset links — signed, expiring, single-use reset tokens.

Thin purpose-bound wrapper over the unified LinkService ('links' store):
tokens are self-contained (itsdangerous, signed with SECRET_KEY) and tracked
by hash so each link works once. Reset links are valid for 1 hour.
"""

from typing import Dict

from .link_service import LinkService, register_purpose

RESET_SALT = "f1betting-password-reset-v1"
RESET_MAX_AGE = 3600  # 1 hour

register_purpose("password-reset", RESET_SALT, RESET_MAX_AGE)


class PasswordResetService(LinkService):
    purpose = "password-reset"

    def create(self, username: str) -> str:
        """Create a single-use password reset token for a user."""
        return super().create(username=username)

    def list_resets(self) -> Dict[str, Dict]:
        """All tracked reset links: {token_hash: entry}. Newest first."""
        return self.list()

    def revoke_for_user(self, username: str) -> int:
        """Delete all unused reset links for a user (e.g. on account deletion)."""
        return self.revoke_for(username=username)


password_reset_service = PasswordResetService()
