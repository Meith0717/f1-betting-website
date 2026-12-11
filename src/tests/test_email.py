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


class TestUserIds:
    def test_create_assigns_unique_id(self):
        user_service.create("id_a", "pw")
        user_service.create("id_b", "pw")
        a, b = user_service.get("id_a"), user_service.get("id_b")
        assert a["id"] and b["id"] and a["id"] != b["id"]
        assert user_service.id_of("id_a") == a["id"]
        assert user_service.name_of(a["id"]) == "id_a"
        user_service.delete("id_a")
        user_service.delete("id_b")

    def test_bets_keyed_by_id_not_username(self, client):
        from app.services import bet_service
        user_service.create("idc", "pw")
        bet_service.place_bet("idc", "some_race_2026", ["a", "b", "c"], "a")
        pool = bet_service.load_all()["race_bets"]["some_race_2026:Race"]["user_bets"]
        assert list(pool) == [user_service.id_of("idc")]
        assert bet_service.get_user_bets("idc")["some_race_2026:Race"]["fastest_lap"]["driver"] == "a"
        bet_service.remove_bet("idc", "some_race_2026")
        user_service.delete("idc")

    def test_backfill_rekeys_pools_keeps_uuid_orphans(self, client):
        from app.services import bet_service
        from app.services.user_service import backfill_user_ids
        # legacy state: user without id, pool keyed by username + a legacy
        # username orphan + a uuid orphan (deleted account)
        user_service.save_all({"legacy_u": {"password": "x", "email": None, "last_login": None, "is_admin": False, "anonymous": False}})
        orphan_uuid = "ab" * 16
        bet_service.save_all({"race_bets": {"r_2026:Race": {"status": "resolved", "resolved_at": "2026-01-01T00:00:00+00:00", "user_bets": {
            "legacy_u": {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 5, "created_at": ""},
            "ghost": {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 3, "created_at": ""},
            orphan_uuid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 4, "created_at": ""},
        }}}, "metadata": {}})
        n = backfill_user_ids(bet_service, user_service)
        assert n == 1
        uid = user_service.id_of("legacy_u")
        pool = bet_service.load_all()["race_bets"]["r_2026:Race"]["user_bets"]
        assert set(pool) == {uid, orphan_uuid}  # legacy username orphan dropped, uuid orphan kept
        assert pool[uid]["points_awarded"] == 5
        assert pool[orphan_uuid]["points_awarded"] == 4
        assert user_service.get_score("legacy_u") == 5
        assert backfill_user_ids(bet_service, user_service) == 0  # idempotent
        user_service.delete("legacy_u")
        bet_service.save_all({"race_bets": {}, "metadata": {}})

    def test_delete_keeps_bets_anonymized(self, client):
        """Account deletion removes the profile but keeps bets under the stable
        id; views render them as 'Deleted User' and open reset links are revoked."""
        from app.services import bet_service
        from app.services.view_models import build_betting_dashboard
        from app.services.password_reset_service import password_reset_service
        from app.race_data_manager import race_data_manager

        user_service.create("gone_user", "pw")
        uid = user_service.id_of("gone_user")
        token = password_reset_service.create("gone_user")
        bet_service.save_all({"race_bets": {"r_2026:Race": {"status": "resolved", "resolved_at": "2026-01-01T00:00:00+00:00", "user_bets": {
            uid: {"drivers": [], "fastest_lap": None, "perfect_podium": 0, "points_awarded": 4, "created_at": ""},
        }}}, "metadata": {}})

        password_reset_service.revoke_for_user("gone_user")
        user_service.delete("gone_user")

        # bet kept under the id, no username left behind
        pool = bet_service.load_all()["race_bets"]["r_2026:Race"]["user_bets"]
        assert list(pool) == [uid]
        # reset link revoked
        assert password_reset_service.validate(token) is None
        # leaderboard no longer lists the deleted user
        assert all(name != "gone_user" for name, _ in user_service.get_leaderboard())
        # race views render the orphan bet as "Deleted User"
        dash = build_betting_dashboard(bet_service, race_data_manager)
        names = [b["username"] for b in dash["r_2026:Race"]["bets"]]
        assert names == ["Deleted User"]
        bet_service.save_all({"race_bets": {}, "metadata": {}})
