"""Tests for the password-reset flow and admin invite management."""

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.db import Database, SqliteStore
from app.services import invite_service, password_reset_service, user_service


@pytest.fixture()
def fresh_reset_store():
    tmp = tempfile.mkdtemp()
    store = SqliteStore("links", default={"links": {}}, db=Database(os.path.join(tmp, "test.db")))
    password_reset_service._store = store
    invite_service._store = store  # both link services share the one store
    yield password_reset_service


class TestPasswordResetService:
    def test_create_validate_consume(self, fresh_reset_store):
        user_service.create("reset_user", "oldpw", email="r@example.com")
        token = fresh_reset_store.create("reset_user")
        payload = fresh_reset_store.validate(token)
        assert payload is not None and payload["username"] == "reset_user"
        fresh_reset_store.consume(token)
        assert fresh_reset_store.validate(token) is None
        user_service.delete("reset_user")

    def test_tampered_and_foreign_tokens_rejected(self, fresh_reset_store):
        token = fresh_reset_store.create("reset_user2")
        assert fresh_reset_store.validate(token[:-2] + "xx") is None
        assert fresh_reset_store.validate("garbage") is None
        # an invite token must not validate as a password reset
        inv = invite_service.create()
        assert fresh_reset_store.validate(inv) is None
        user_service.create("reset_user2", "pw")
        user_service.delete("reset_user2")

    def test_expired_token_rejected(self, fresh_reset_store, monkeypatch):
        from app.services.link_service import PURPOSE_CONFIG
        import sys as _sys
        mod = _sys.modules["app.services.password_reset_service"]
        user_service.create("reset_user3", "pw")
        token = fresh_reset_store.create("reset_user3")
        monkeypatch.setitem(PURPOSE_CONFIG, "password-reset", {"salt": mod.RESET_SALT, "max_age": -1})
        assert fresh_reset_store.validate(token) is None
        user_service.delete("reset_user3")


class TestPasswordResetRoutes:
    def test_no_self_service_forgot_password_endpoint(self, client):
        # removed on purpose (attack surface) — users contact an admin instead
        assert client.get("/forgot-password").status_code == 404
        assert client.post("/forgot-password", data={"identifier": "x"}).status_code == 404

    def test_admin_send_reset_link_no_email_shows_top_card(self, client, fresh_reset_store):
        user_service.create("admin_z", "pw", is_admin=True)
        user_service.create("noemail_user", "pw")  # no email on file
        with client.session_transaction() as sess:
            sess["username"] = "admin_z"
        r = client.post("/admin/users/noemail_user/send-reset-link")
        assert r.status_code == 302
        assert "reset_link=" in r.headers["Location"]  # link shown in the top card
        assert len(fresh_reset_store._store.load()["links"]) == 1  # token created
        page = client.get(r.headers["Location"].replace("http://localhost", "")).get_data(as_text=True)
        assert "New password reset link" in page and "/reset-password/" in page
        # without a param the top card is hidden
        page = client.get("/admin/users").get_data(as_text=True)
        assert "New password reset link" not in page
        user_service.delete("admin_z")
        user_service.delete("noemail_user")

    def test_admin_send_reset_link_sends_mail(self, client, fresh_reset_store, monkeypatch):
        from app.services import mail_service
        user_service.create("admin_w", "pw", is_admin=True)
        user_service.create("reset_me", "oldpw", email="me@example.com")
        sent = []
        monkeypatch.setattr(mail_service, "is_configured", lambda: True)
        monkeypatch.setattr(mail_service, "send", lambda to, subject, body, html=None: sent.append(to) or {"success": True})
        with client.session_transaction() as sess:
            sess["username"] = "admin_w"
        r = client.post("/admin/users/reset_me/send-reset-link")
        assert r.status_code == 302
        assert sent == ["me@example.com"]
        assert len(fresh_reset_store._store.load()["links"]) == 1
        user_service.delete("admin_w")
        user_service.delete("reset_me")

    def test_reset_password_flow(self, client, fresh_reset_store):
        user_service.create("rp_user", "oldpw", email="rp@example.com")
        token = fresh_reset_store.create("rp_user")
        r = client.get(f"/reset-password/{token}")
        assert r.status_code == 200
        r = client.post(f"/reset-password/{token}", data={
            "new_password": "newpw123", "confirm_password": "newpw123",
        })
        assert r.status_code == 302
        assert user_service.verify_password(user_service.get("rp_user")["password"], "newpw123")
        assert fresh_reset_store.validate(token) is None  # single-use
        # login with the new password works
        r = client.post("/login", data={"username": "rp_user", "password": "newpw123"})
        assert r.status_code == 302
        user_service.delete("rp_user")

    def test_reset_password_mismatch_rejected(self, client, fresh_reset_store):
        user_service.create("rp_user2", "oldpw")
        token = fresh_reset_store.create("rp_user2")
        client.post(f"/reset-password/{token}", data={
            "new_password": "newpw123", "confirm_password": "different",
        })
        assert user_service.verify_password(user_service.get("rp_user2")["password"], "oldpw")
        assert fresh_reset_store.validate(token) is not None  # not consumed
        user_service.delete("rp_user2")

    def test_reset_password_invalid_token(self, client, fresh_reset_store):
        r = client.get("/reset-password/garbage")
        assert r.status_code == 302


class TestInviteManagement:
    def test_list_invites(self, client):
        user_service.create("admin_x", "pw", is_admin=True)
        t1 = invite_service.create("a@example.com")
        t2 = invite_service.create()
        listing = invite_service.list_invites()
        assert len(listing) >= 2
        import hashlib
        assert hashlib.sha256(t1.encode()).hexdigest() in listing
        assert invite_service.validate(t1) is not None
        assert invite_service.validate(t2) is not None
        user_service.delete("admin_x")

    def test_admin_users_page_lists_invites(self, client):
        user_service.create("admin_y", "pw", is_admin=True)
        invite_service.create("list@example.com")
        with client.session_transaction() as sess:
            sess["username"] = "admin_y"
        r = client.get("/admin/users")
        assert r.status_code == 200
        assert b"Active Links" in r.data
        assert b"list@example.com" in r.data
        assert b"Invite" in r.data
        user_service.delete("admin_y")

    def test_unified_links_card_shows_resets_and_hides_used(self, client, fresh_reset_store):
        user_service.create("admin_v", "pw", is_admin=True)
        user_service.create("target", "pw", email="t@example.com")
        inv_token = invite_service.create("pal@example.com")
        reset_token = fresh_reset_store.create("target")
        with client.session_transaction() as sess:
            sess["username"] = "admin_v"
        r = client.get("/admin/users")
        assert b"Active Links" in r.data
        assert b"pal@example.com" in r.data and b"Invite" in r.data
        assert b"Reset" in r.data  # reset row present (type pill)
        assert b"expires in" in r.data
        assert b"/admin/resets/delete" not in r.data  # no delete buttons anymore
        # consume the invite -> it must disappear from the card
        invite_service.consume(inv_token)
        r = client.get("/admin/users")
        assert b"pal@example.com" not in r.data
        assert b"Reset" in r.data  # reset still open
        user_service.delete("admin_v")
        user_service.delete("target")

    def test_purge_links_empties_store(self, client, fresh_reset_store):
        from app.services.link_service import purge_all_links
        user_service.create("admin_p", "pw", is_admin=True)
        invite_service.create("x@y.z")
        fresh_reset_store.create("admin_p")
        assert len(fresh_reset_store._store.load()["links"]) == 2
        with client.session_transaction() as sess:
            sess["username"] = "admin_p"
        r = client.post("/admin/links/purge")
        assert r.status_code == 302
        assert fresh_reset_store._store.load()["links"] == {}
        assert purge_all_links() == 0  # already empty
        r = client.get("/admin/users")
        assert b"No open links" in r.data
        user_service.delete("admin_p")
