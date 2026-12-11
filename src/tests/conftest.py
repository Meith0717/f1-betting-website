"""
Pytest configuration and fixtures for F1 Betting application tests.
"""

import pytest
import sys
import os
from datetime import datetime, timedelta
import pytz

# Add src directory to Python path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.race_data_manager import RaceDataManager


@pytest.fixture(scope="session", autouse=True)
def isolated_data_files(tmp_path_factory):
    """Redirect all singleton stores to one temp SQLite DB so tests never touch real data."""
    from app.core.db import Database, SqliteStore
    from app.services import (
        bet_service, user_service, resolution_service, invite_service, mail_service,
        password_reset_service, archive_service, settings_service,
    )
    from app.push_manager import push_manager
    from app.race_data_manager import race_data_manager

    db = Database(str(tmp_path_factory.mktemp("test_data") / "test.db"))
    bet_service._store = SqliteStore("bets", default={"race_bets": {}, "metadata": {}}, db=db)
    user_service._store = SqliteStore("users", default={"users": {}}, db=db)
    push_manager._store = SqliteStore("users", default={"users": {}}, db=db)  # shares the users store
    # both link services share the unified 'links' store
    invite_service._store = SqliteStore("links", default={"links": {}}, db=db)
    password_reset_service._store = SqliteStore("links", default={"links": {}}, db=db)
    mail_service._settings._store = SqliteStore("settings", default={"season": None, "mail": {}}, db=db)
    settings_service._store = SqliteStore("settings", default={"season": None, "mail": {}}, db=db)
    archive_service._store = SqliteStore("archive", default={"seasons": {}}, db=db)
    race_data_manager._races_store = SqliteStore("races", default={"races": []}, db=db)
    race_data_manager._canceled_store = SqliteStore("canceled", default={"canceled_race_ids": []}, db=db)
    race_data_manager._drivers_store = SqliteStore("drivers", default={"drivers": []}, db=db)
    yield


@pytest.fixture(scope="session")
def app():
    """Create and configure a new app instance for each test."""
    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False

    with app.app_context():
        yield app


@pytest.fixture(scope="session")
def client(app):
    """Create a test client for the app."""
    return app.test_client()


@pytest.fixture(scope="session")
def runner(app):
    """Create a test runner for the app."""
    return app.test_cli_runner()


@pytest.fixture(scope="function")
def bet_service(app):
    """Provide the bet service with isolated data for each test."""
    from app.services import bet_service as svc, resolution_service
    with app.app_context():
        svc.save_all({"race_bets": {}, "metadata": {}})
        resolution_service.set_driver_teams({
            "verstappen": "red_bull",
            "hamilton": "mercedes",
            "leclerc": "ferrari",
            "alonso": "aston_martin",
            "russell": "mercedes",
            "sainz": "ferrari",
        })
        yield svc
        svc.save_all({"race_bets": {}, "metadata": {}})


@pytest.fixture(scope="function")
def race_data_manager(app, tmp_path):
    """Provide a race data manager instance backed by a temp SQLite DB."""
    with app.app_context():
        manager = RaceDataManager(db_path=str(tmp_path / "races.db"))
        yield manager


@pytest.fixture
def sample_race_data():
    """Provide sample race data for testing."""
    return {
        "id": "test_race_2024",
        "name": "Test Grand Prix",
        "country": "Testland",
        "circuit": "Test Circuit",
        "date": "2024-03-30",
        "time": "14:00:00",
        "sessions": [{"type": "Race", "date": "2024-03-30", "time": "14:00:00"}],
    }


@pytest.fixture
def sample_user_bet():
    """Provide sample user bet data for testing."""
    return {
        "drivers": ["verstappen", "hamilton", "leclerc"],
        "fastest_lap": "verstappen",
        "created_at": datetime.now(pytz.UTC).isoformat(),
    }


@pytest.fixture
def sample_actual_results():
    """Provide sample actual race results for testing."""
    return {
        "results": [
            {"driverId": "verstappen", "teamId": "red_bull"},
            {"driverId": "hamilton", "teamId": "mercedes"},
            {"driverId": "leclerc", "teamId": "ferrari"},
        ],
        "overall_fastest_lap": {"driverId": "verstappen", "teamId": "red_bull"},
    }


@pytest.fixture
def test_client_with_session(client):
    """Create a test client with session support."""
    with client.session_transaction() as sess:
        sess["username"] = "test_user"
        sess["is_admin"] = False
    return client
