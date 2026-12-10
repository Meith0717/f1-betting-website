"""Tests for the invite pipeline: InviteService + /invite/<token> + /register."""

import os
import sys
import tempfile
from datetime import timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.db import Database, SqliteStore
from app.services import invite_service, user_service

# NB: app.services.__init__ re-exports the `invite_service` instance under the
# same name, shadowing the submodule — get the real module from sys.modules.
invite_module = sys.modules["app.services.invite_service"]


@pytest.fixture()
def fresh_invite_store():
    """Redirect the invite store to a temp SQLite DB for each test."""
    tmp = tempfile.mkdtemp()
    invite_service._store = SqliteStore(
        "invites", default={"invites": {}}, db=Database(os.path.join(tmp, "test.db"))
    )
    yield invite_service


class TestInviteService:
    def test_create_and_validate(self, fresh_invite_store):
        token = fresh_invite_store.create("friend@example.com")
        payload = fresh_invite_store.validate(token)
        assert payload is not None
        assert payload["purpose"] == "invite"
        assert payload["email"] == "friend@example.com"

    def test_token_is_single_use(self, fresh_invite_store):
        token = fresh_invite_store.create()
        assert fresh_invite_store.validate(token) is not None
        fresh_invite_store.consume(token)
        assert fresh_invite_store.validate(token) is None

    def test_tampered_token_rejected(self, fresh_invite_store):
        token = fresh_invite_store.create()
        assert fresh_invite_store.validate(token[:-2] + "xx") is None
        assert fresh_invite_store.validate("garbage") is None
        assert fresh_invite_store.validate("") is None

    def test_expired_token_rejected(self, fresh_invite_store, monkeypatch):
        token = fresh_invite_store.create()
        monkeypatch.setattr(invite_module, "INVITE_MAX_AGE", -1)
        assert fresh_invite_store.validate(token) is None

    def test_wrong_purpose_rejected(self, fresh_invite_store):
        from itsdangerous import URLSafeTimedSerializer
        from app.core import config
        forged = URLSafeTimedSerializer(config.secret_key()).dumps(
            {"purpose": "password-reset"}, salt=invite_module.INVITE_SALT
        )
        assert fresh_invite_store.validate(forged) is None

    def test_token_stored_for_admin_copy_hash_for_single_use(self, fresh_invite_store):
        # The raw token is stored so the admin can copy the link from Active
        # Links; the sha256 hash remains the single-use tracking key.
        token = fresh_invite_store.create("a@b.c")
        data = fresh_invite_store._store.load()
        import hashlib
        assert hashlib.sha256(token.encode()).hexdigest() in data["invites"]
        assert data["invites"][hashlib.sha256(token.encode()).hexdigest()]["token"] == token
        assert len(data["invites"]) == 1

    def test_prune_drops_expired_entries(self, fresh_invite_store):
        old_hash = "0" * 64
        data = fresh_invite_store._store.load()
        data["invites"][old_hash] = {
            "email": "old@b.c",
            "created_at": (invite_module.timezone_utils.utc_now() - timedelta(days=2)).isoformat(),
            "used": True,
        }
        fresh_invite_store._store.save(data)
        fresh_invite_store.create("new@b.c")
        assert old_hash not in fresh_invite_store._store.load()["invites"]


class TestInviteRoutes:
    @pytest.fixture()
    def admin_client(self, client):
        user_service.create("invite_admin", "pw", is_admin=True)
        with client.session_transaction() as s:
            s["username"] = "invite_admin"
        return client

    def test_invite_link_redirects_to_register(self, client, fresh_invite_store):
        token = fresh_invite_store.create()
        r = client.get(f"/invite/{token}", follow_redirects=False)
        assert r.status_code == 302
        assert f"/register?invite={token}" in r.headers["Location"]

    def test_invalid_invite_redirects_home(self, client, fresh_invite_store):
        r = client.get("/invite/not.a.token", follow_redirects=False)
        assert r.status_code == 302
        assert "register" not in r.headers["Location"]

    def test_register_without_invite_is_blocked(self, client, fresh_invite_store):
        user_service.create("someone", "pw")
        r = client.get("/register")
        body = r.get_data(as_text=True)
        assert "invitation only" in body.lower()
        assert 'name="password"' not in body  # no form rendered
        r = client.post("/register", data={"username": "x", "password": "y"})
        assert "x" not in user_service.load_all()

    def test_full_invite_flow(self, admin_client, fresh_invite_store):
        import re
        r = admin_client.post("/admin/invites/new", data={"email": ""}, follow_redirects=False)
        assert r.status_code == 302
        # the link is no longer in the redirect — it is copyable from Active Links
        assert "invite=" not in r.headers["Location"]
        page = admin_client.get("/admin/users").get_data(as_text=True)
        m = re.search(r'data-link="[^"]*/invite/([A-Za-z0-9_\-.]+)"', page)
        assert m, "invite link not copyable from Active Links card"
        token = m.group(1)

        anon = admin_client.application.test_client()
        r = anon.get(f"/register?invite={token}")
        body = r.get_data(as_text=True)
        assert 'name="invite"' in body and 'name="password"' in body

        r = anon.post(
            "/register",
            data={"username": "invitee", "password": "secret", "invite": token},
            follow_redirects=False,
        )
        assert r.status_code == 302
        assert "invitee" in user_service.load_all()
        assert fresh_invite_store.validate(token) is None  # consumed

    def test_admin_invites_route_requires_admin(self, client, fresh_invite_store):
        with client.session_transaction() as s:
            s.clear()  # ensure anonymous despite the session-scoped client
        r = client.post("/admin/invites/new", data={"email": ""}, follow_redirects=False)
        assert r.status_code == 302
        assert "invite=" not in r.headers["Location"]  # bounced to login, no link created
        assert fresh_invite_store._store.load()["invites"] == {}
