"""Tests for the account email: validation, registration, profile change."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.user_service import user_service


class TestEmailValidation:
    @pytest.mark.parametrize("email", [
        "user@example.com", "a.b+tag@sub.domain.co", "x@y.zz",
    ])
    def test_valid(self, email):
        assert user_service.is_valid_email(email)

    @pytest.mark.parametrize("email", [
        "", "plain", "a@b", "a b@c.com", "@x.com", "a@.com", "a@com.",
    ])
    def test_invalid(self, email):
        assert not user_service.is_valid_email(email)


class TestCreateWithEmail:
    def test_email_stored(self):
        user_service.create("email_user", "pw", email="u@example.com")
        assert user_service.get("email_user")["email"] == "u@example.com"
        user_service.delete("email_user")

    def test_email_optional(self):
        user_service.create("no_email_user", "pw")
        assert user_service.get("no_email_user")["email"] is None
        user_service.delete("no_email_user")


class TestRegisterWithEmail:
    def test_first_user_register_with_email(self, client):
        saved = user_service.load_all()
        try:
            user_service.save_all({})
            r = client.post("/register", data={
                "username": "first", "password": "pw123", "email": "first@example.com",
            })
            assert r.status_code == 302
            assert user_service.get("first")["email"] == "first@example.com"
        finally:
            user_service.save_all(saved)

    def test_register_invalid_email_rejected(self, client):
        saved = user_service.load_all()
        try:
            user_service.save_all({})
            r = client.post("/register", data={
                "username": "bad", "password": "pw123", "email": "not-an-email",
            })
            assert user_service.get("bad") is None
        finally:
            user_service.save_all(saved)


class TestChangeEmailRoute:
    def _login(self, client, username):
        with client.session_transaction() as sess:
            sess["username"] = username

    def test_change_email_success(self, client):
        user_service.create("chg_user", "pw123", email="old@example.com")
        self._login(client, "chg_user")
        r = client.post("/profile/email", data={
            "current_password": "pw123", "new_email": "new@example.com",
        })
        assert r.status_code == 302
        assert user_service.get("chg_user")["email"] == "new@example.com"
        user_service.delete("chg_user")

    def test_change_email_wrong_password(self, client):
        user_service.create("chg_user2", "pw123", email="old@example.com")
        self._login(client, "chg_user2")
        client.post("/profile/email", data={
            "current_password": "wrong", "new_email": "new@example.com",
        })
        assert user_service.get("chg_user2")["email"] == "old@example.com"
        user_service.delete("chg_user2")

    def test_change_email_invalid_address(self, client):
        user_service.create("chg_user3", "pw123", email="old@example.com")
        self._login(client, "chg_user3")
        client.post("/profile/email", data={
            "current_password": "pw123", "new_email": "nope",
        })
        assert user_service.get("chg_user3")["email"] == "old@example.com"
        user_service.delete("chg_user3")

    def test_change_email_requires_login(self, client):
        with client.session_transaction() as sess:
            sess.pop("username", None)  # session-scoped client may carry a stale login
        r = client.get("/profile/email")
        assert r.status_code == 302  # redirected to login

    def test_profile_page_shows_email(self, client):
        user_service.create("prof_user", "pw123", email="prof@example.com")
        self._login(client, "prof_user")
        r = client.get("/profile")
        assert r.status_code == 200
        assert b"prof@example.com" in r.data
        assert b"Change Email" in r.data
        user_service.delete("prof_user")
