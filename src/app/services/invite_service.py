"""
Invite links — signed, expiring, single-use invite tokens.

Thin purpose-bound wrapper over the unified LinkService ('links' store):
tokens are self-contained (itsdangerous, signed with SECRET_KEY) and tracked
by hash so each link works once.
"""

from typing import Dict, Optional

from .link_service import LinkService, register_purpose

INVITE_SALT = "f1betting-invite-v1"
INVITE_MAX_AGE = 24 * 3600  # 24 hours

register_purpose("invite", INVITE_SALT, INVITE_MAX_AGE)


class InviteService(LinkService):
    purpose = "invite"

    def create(self, email: str = "") -> str:
        """Create a new single-use invite token, optionally bound to an email."""
        return super().create(email=email or "")

    def list_invites(self) -> Dict[str, Dict]:
        """All tracked invite links: {token_hash: entry}. Newest first."""
        return self.list()


invite_service = InviteService()
