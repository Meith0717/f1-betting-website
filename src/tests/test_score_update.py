#!/usr/bin/env python3
"""
Test that scores are derived from bets when races are resolved.
Users store no score/score_history — the leaderboard computes them from
points_awarded on resolved bets (tie-break: who reached the score first).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import bet_service, resolution_service, user_service

TEAMS = {
    "ver": "red_bull",
    "ham": "mercedes",
    "lec": "ferrari",
    "alc": "aston_martin",
    "rus": "mercedes",
    "sai": "ferrari",
}


def _setup():
    resolution_service.set_driver_teams(TEAMS)
    user_service.save_all({})
    user_service.create("test_user1", "test")
    user_service.create("test_user2", "test")
    bet_service.save_all({"race_bets": {}, "metadata": {}})


def _cleanup():
    user_service.save_all({})
    bet_service.save_all({"race_bets": {}, "metadata": {}})


def test_score_derived_from_bets(app):
    """Resolving a race stores points on the bets; user docs stay slim."""
    with app.app_context():
        _setup()
        bet_service.place_bet("test_user1", "test_race_3", ["ver", "ham", "lec"], "ver")  # perfect
        bet_service.place_bet("test_user2", "test_race_3", ["ver", "alc", "rus"], "ham")  # partial

        summary = resolution_service.resolve_with_results("test_race_3", ["ver", "ham", "lec"], "ver")
        assert summary["test_user1"]["total_points"] == 8
        assert summary["test_user2"]["total_points"] == 2

        # user docs hold no score state anymore
        assert "score" not in user_service.get("test_user1")
        assert "score_history" not in user_service.get("test_user1")

        # stored bet is enriched in place: points next to each pick
        stored = bet_service.load_all()["race_bets"]["test_race_3:Race"]["user_bets"]["test_user1"]
        assert stored["drivers"] == [
            {"driver": "ver", "team": TEAMS["ver"], "points": 2},
            {"driver": "ham", "team": TEAMS["ham"], "points": 2},
            {"driver": "lec", "team": TEAMS["lec"], "points": 2},
        ]
        assert stored["fastest_lap"] == {"driver": "ver", "points": 1}
        assert stored["perfect_podium"] == 1
        assert stored["points_awarded"] == 8
        assert "points_breakdown" not in stored

        # re-resolving an enriched bet still scores correctly (engine tolerates both shapes)
        again = resolution_service.resolve_with_results("test_race_3", ["ver", "ham", "lec"], "ver")
        assert again["test_user1"]["total_points"] == 8

        # scores are derived from the resolved bets
        assert user_service.get_score("test_user1") == 8
        assert user_service.get_score("test_user2") == 2

        board = user_service.get_leaderboard()
        assert board[0][0] == "test_user1" and board[0][1]["score"] == 8
        assert board[1][0] == "test_user2" and board[1][1]["score"] == 2
        assert user_service.get_rank("test_user1") == 1
        assert user_service.get_rank("test_user2") == 2
        assert user_service.total_points() == 10
        _cleanup()


def test_leaderboard_tiebreak_by_reached_first(app):
    """Equal scores: the user who reached the score first ranks higher."""
    with app.app_context():
        _setup()
        # both users get a perfect 8 — but user1's race resolves first
        bet_service.place_bet("test_user1", "race_a", ["ver", "ham", "lec"], "ver")
        bet_service.place_bet("test_user2", "race_b", ["ver", "ham", "lec"], "ver")
        resolution_service.resolve_with_results("race_a", ["ver", "ham", "lec"], "ver")
        resolution_service.resolve_with_results("race_b", ["ver", "ham", "lec"], "ver")

        assert user_service.get_score("test_user1") == 8
        assert user_service.get_score("test_user2") == 8
        board = user_service.get_leaderboard()
        assert board[0][0] == "test_user1"  # reached 8 first
        assert board[1][0] == "test_user2"
        _cleanup()


def test_reset_points_clears_bets(app):
    """Admin 'reset points' clears awarded points on bets, zeroing the board."""
    with app.app_context():
        _setup()
        bet_service.place_bet("test_user1", "test_race_3", ["ver", "ham", "lec"], "ver")
        resolution_service.resolve_with_results("test_race_3", ["ver", "ham", "lec"], "ver")
        assert user_service.get_score("test_user1") == 8

        cleared = bet_service.clear_awarded_points()
        assert cleared == 1
        assert user_service.get_score("test_user1") == 0
        assert user_service.get_leaderboard()[0][1]["score"] == 0
        _cleanup()


if __name__ == "__main__":
    from app import create_app
    app = create_app()
    test_score_derived_from_bets(app)
    test_leaderboard_tiebreak_by_reached_first(app)
    test_reset_points_clears_bets(app)
    print("Score derivation tests passed!")


def test_recalculate_all_after_result_correction(app):
    """Admin 'recalculate all': re-resolves every resolved pool from its stored
    results — simulating an FIA correction to a race result."""
    with app.app_context():
        _setup()
        try:
            bet_service.place_bet("test_user1", "race_x", ["ver", "ham", "lec"], "ver")
            resolution_service.resolve_with_results("race_x", ["ver", "ham", "lec"], "ver")
            assert bet_service.load_all()["race_bets"]["race_x:Race"]["user_bets"]["test_user1"]["points_awarded"] == 8

            # FIA correction: ham actually won, ver 2nd, lec 3rd
            data = bet_service.load_all()
            pool = data["race_bets"]["race_x:Race"]
            pool["results"]["top3"] = [
                {"driver": "ham", "team": "mercedes"},
                {"driver": "ver", "team": "red_bull"},
                {"driver": "lec", "team": "ferrari"},
            ]
            bet_service.save_all(data)

            count = resolution_service.recalculate_all()
            assert count == 1
            bet = bet_service.load_all()["race_bets"]["race_x:Race"]["user_bets"]["test_user1"]
            # actual [ham, ver, lec]: pos1 bet ver -> 0, pos2 bet ham -> 0,
            # pos3 bet lec -> driver+team = 2, FL ver -> +1
            assert bet["points_awarded"] == 3, bet
        finally:
            _cleanup()
