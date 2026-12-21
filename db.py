"""
db.py — SQLite connection factory and schema initialisation.

Rules (see DECISIONS.md §11):
  Every connection sets PRAGMA foreign_keys=ON, busy_timeout, and WAL mode.
  Schema is created from schema.sql on first run.
  Stops are seeded from stops_data.py if the stops table is empty.

Usage:
    from db import get_db        # inside a Flask request context
    from db import open_db       # outside Flask (seed script, tests)
"""

import sqlite3
import os
from pathlib import Path

import config
from stops_data import STOPS

# Path to the schema DDL file, relative to this file's directory.
_SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    """
    Apply connection-level PRAGMAs.

    SQLite resets PRAGMAs per connection, so we must set them every time
    we open a connection — not just in schema.sql.
    """
    conn.execute("PRAGMA foreign_keys = ON")
    # Wait up to 5 seconds if the database is locked by another writer,
    # instead of immediately raising "database is locked".
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")


def open_db(path: str | None = None) -> sqlite3.Connection:
    """
    Open a new SQLite connection with correct PRAGMAs and row_factory.

    Args:
        path: filesystem path to the .db file.  Defaults to config.DATABASE_PATH.

    Returns:
        sqlite3.Connection with row_factory=sqlite3.Row so columns are
        accessible by name (row['column_name']).
    """
    db_path = path or config.DATABASE_PATH
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row   # rows behave like dicts
    _apply_pragmas(conn)
    return conn


def init_db(path: str | None = None) -> None:
    """
    Create all tables (if they don't exist) and seed stops.

    Safe to call on every startup — CREATE TABLE IF NOT EXISTS is idempotent.
    """
    conn = open_db(path)
    schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
    # executescript commits any pending transaction automatically.
    conn.executescript(schema_sql)
    _seed_stops(conn)
    conn.close()


def _seed_stops(conn: sqlite3.Connection) -> None:
    """
    Insert stops from stops_data.py if the stops table is empty.

    Uses INSERT OR IGNORE so re-running seed is safe.
    """
    conn.executemany(
        """
        INSERT OR IGNORE INTO stops (name, area, kind, lat, lng)
        VALUES (:name, :area, :kind, :lat, :lng)
        """,
        STOPS,
    )
    conn.commit()


# ── Flask integration ─────────────────────────────────────────────────────────
# In Flask, we store one connection per request in g and close it after the
# request finishes.  Import these functions in app.py.

def get_db():
    """
    Return the per-request database connection stored in Flask's g object.
    Opens a new connection if one doesn't exist yet for this request.

    Must be called inside a Flask application context.
    """
    from flask import g
    if "db" not in g:
        g.db = open_db()
    return g.db


def close_db(exception=None):
    """
    Close the per-request connection.  Register with app.teardown_appcontext.
    The 'exception' argument is passed by Flask but we don't need to inspect it.
    """
    from flask import g
    db = g.pop("db", None)
    if db is not None:
        db.close()
