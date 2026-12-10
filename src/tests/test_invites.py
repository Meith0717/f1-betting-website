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
    """Redirect the link store to a temp SQLite DB for each test."""
    from app.services import password_reset_service
    tmp = tempfile.mkdtemp()
    store = SqliteStore("links", default={"links": {}}, db=Database(os.path.join(tmp, "test.db")))
    invite_service._store = store
    password_reset_service._store = store  # both link services share the one store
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
        from app.services.link_service import PURPOSE_CONFIG
        token = fresh_invite_store.create()
        monkeypatch.setitem(PURPOSE_CONFIG, "invite", {"salt": invite_module.INVITE_SALT, "max_age": -1})
        assert fresh_invite_store.validate(token) is None

    def test_wrong_purpose_rejected(self, fresh_invite_store):
        from itsdangerous import URLSafeTimedSerializer
        from app.core import config
        forged = URLSafeTimedSerializer(config.secret_key()).dumps(
            {"purpose": "password-reset"}, salt=invite_module.INVITE_SALT
        )
        assert fresh_invite_store.validate(forged) is None

    def test_raw_token_not_stored(self, fresh_invite_store):
        token = fresh_invite_store.create("a@b.c")
        data = fresh_invite_store._store.load()
        assert token not in str(data)
        assert len(data["links"]) == 1

    def test_prune_drops_expired_entries(self, fresh_invite_store):
        from app.timezone_utils import timezone_utils
        old_hash = "0" * 64
        data = fresh_invite_store._store.load()
        data["links"][old_hash] = {
            "purpose": "invite",
            "email": "old@b.c",
            "created_at": (timezone_utils.utc_now() - timedelta(days=2)).isoformat(),
            "used": True,
        }
        fresh_invite_store._store.save(data)
        fresh_invite_store.create("new@b.c")
        assert old_hash not in fresh_invite_store._store.load()["links"]

    def test_migrate_legacy_link_stores(self):
        """Legacy 'invites'/'password_resets' docs merge into one 'links' doc by purpose."""
        import os
        from app.core.db import Database
        from app.services.link_service import migrate_link_stores

        tmp = tempfile.mkdtemp()
        db = Database(os.path.join(tmp, "m.db"))
        db.save_doc("invites", {"invites": {"h1": {"email": "a@b.c", "created_at": "2026-01-01T00:00:00+00:00", "used": False}}})
        db.save_doc("password_resets", {"resets": {"h2": {"username": "bob", "created_at": "2026-01-01T00:00:00+00:00", "used": False}}})
        assert migrate_link_stores(db) == 2
        links = db.load_doc("links", {})
        assert links["links"]["h1"]["purpose"] == "invite"
        assert links["links"]["h2"]["purpose"] == "password-reset"
        assert not db.has_doc("invites") and not db.has_doc("password_resets")  # legacy rows deleted
        assert migrate_link_stores(db) == 0  # idempotent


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
        r = admin_client.post("/admin/invites/new", data={"email": ""}, follow_redirects=False)
        assert r.status_code == 302
        from urllib.parse import unquote, urlparse, parse_qs
        link = unquote(parse_qs(urlparse(r.headers["Location"]).query)["invite"][0])
        token = link.rstrip("/").rsplit("/invite/", 1)[-1]
        # the generated link is displayed in the top card of /admin/users
        page = admin_client.get(r.headers["Location"].replace("http://localhost", "")).get_data(as_text=True)
        assert "New invite link" in page and token in page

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
        assert fresh_invite_store._store.load()["links"] == {}
