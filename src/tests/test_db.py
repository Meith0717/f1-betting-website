"""Tests for the SQLite storage layer (core/db.py) and the JSON migration."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import config
from app.core.db import Database, SqliteStore, migrate_json_to_db


@pytest.fixture()
def db(tmp_path):
    return Database(str(tmp_path / "test.db"))


class TestSqliteStore:
    def test_missing_store_returns_default(self, db):
        store = SqliteStore("nope", default={"a": 1}, db=db)
        assert store.load() == {"a": 1}

    def test_save_load_roundtrip(self, db):
        store = SqliteStore("bets", default={"race_bets": {}}, db=db)
        store.save({"race_bets": {"r1": {"user_bets": {}}}, "metadata": {"version": "1.0"}})
        assert store.load()["race_bets"]["r1"] == {"user_bets": {}}

    def test_defaults_merged_on_load(self, db):
        db.save_doc("users", {"users": {"alice": {"score": 3}}})
        store = SqliteStore("users", default={"users": {}, "extra": []}, db=db)
        data = store.load()
        assert data["users"]["alice"]["score"] == 3
        assert data["extra"] == []

    def test_shared_across_store_instances(self, db):
        SqliteStore("races", db=db).save({"races": [{"id": "x"}]})
        assert SqliteStore("races", db=db).load()["races"][0]["id"] == "x"

    def test_overwrite_replaces_document(self, db):
        store = SqliteStore("canceled", default={"canceled_race_ids": []}, db=db)
        store.save({"canceled_race_ids": ["a"]})
        store.save({"canceled_race_ids": []})
        assert store.load()["canceled_race_ids"] == []

    def test_lazy_construction_creates_no_file(self, tmp_path):
        path = str(tmp_path / "sub" / "lazy.db")
        store = SqliteStore("lazy", db=Database(path))
        assert store.db.path == path
        assert not os.path.exists(path)

    def test_corrupt_row_falls_back_to_default(self, db):
        with db._connect() as conn:
            conn.execute("INSERT INTO stores (name, doc) VALUES ('bad', 'not-json{')")
        store = SqliteStore("bad", default={"ok": True}, db=db)
        assert store.load() == {"ok": True}


class TestMigration:
    def _write_legacy(self, data_dir, filename, doc):
        with open(os.path.join(data_dir, filename), "w") as f:
            json.dump(doc, f)

    def test_imports_legacy_files_once(self, tmp_path):
        data_dir = str(tmp_path / "data")
        os.makedirs(data_dir)
        self._write_legacy(data_dir, "users.json", {"users": {"bob": {"score": 5}}})
        self._write_legacy(data_dir, "races.json", {"races": [{"id": "r1"}]})
        self._write_legacy(data_dir, "bets.json.bak", {"race_bets": {"stale": {}}})  # ignored
        db = Database(str(tmp_path / "app.db"))

        imported = migrate_json_to_db(data_dir=data_dir, db=db)
        assert set(imported) == {"users", "races"}
        # legacy score is dropped on import — scores are derived from bets now
        bob = SqliteStore("users", db=db).load()["users"]["bob"]
        assert "score" not in bob and bob["anonymous"] is False
        assert SqliteStore("races", db=db).load()["races"][0]["id"] == "r1"
        assert "bets" not in db.doc_names()

        # idempotent: second run imports nothing, existing data untouched
        SqliteStore("users", db=db).save({"users": {"bob": {"custom": 1}}})
        assert migrate_json_to_db(data_dir=data_dir, db=db) == {}
        assert SqliteStore("users", db=db).load()["users"]["bob"]["custom"] == 1

    def test_missing_files_are_skipped(self, tmp_path):
        db = Database(str(tmp_path / "app.db"))
        assert migrate_json_to_db(data_dir=str(tmp_path / "empty"), db=db) == {}


class TestDatabasePathConfig:
    def test_default_path_inside_data_dir(self, monkeypatch):
        monkeypatch.delenv("DATABASE_PATH", raising=False)
        monkeypatch.delenv("DATA_DIR", raising=False)
        expected = os.path.join(os.path.normpath(config._DATA_DIR), "app.db")
        assert config.database_path() == expected

    def test_env_override(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "custom.db"))
        assert config.database_path() == str(tmp_path / "custom.db")
