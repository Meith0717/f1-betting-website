"""One-off migration: import the legacy JSON data files into the SQLite
database (app.db). Idempotent — stores that already exist in the database
are skipped, so it is safe to run any time. wsgi.py and run.py also call
this automatically on startup.

Usage:  cd src && .venv/bin/python migrate_to_db.py
"""

from app.core.db import migrate_json_to_db

if __name__ == "__main__":
    imported = migrate_json_to_db()
    if imported:
        for store, keys in imported.items():
            print(f"migrated store '{store}' ({keys} top-level keys)")
        print(f"done: {len(imported)} store(s) imported")
    else:
        print("nothing to migrate — all legacy files already imported or absent")
