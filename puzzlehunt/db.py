import os
import sqlite3

import config  # noqa: F401 - ensures .env is loaded before reading env vars

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "puzzlehunt.db")
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")

TURSO_DATABASE_URL = os.environ.get("TURSO_DATABASE_URL")
TURSO_AUTH_TOKEN = os.environ.get("TURSO_AUTH_TOKEN")


class DictRow:
    """Row wrapper supporting both column-name and positional indexing like sqlite3.Row."""

    def __init__(self, values, col_index):
        self._values = tuple(values)
        self._col_index = col_index

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._col_index[key]]

    def keys(self):
        return list(self._col_index.keys())

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class TursoCursor:
    """Cursor wrapper that converts libsql tuple rows into DictRow objects."""

    def __init__(self, cursor):
        self._cursor = cursor
        desc = cursor.description or []
        self._col_index = {col[0]: idx for idx, col in enumerate(desc)}

    @property
    def lastrowid(self):
        return self._cursor.lastrowid

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is None:
            return None
        return DictRow(row, self._col_index)

    def fetchall(self):
        return [DictRow(row, self._col_index) for row in self._cursor.fetchall()]


class TursoConnection:
    """Connection wrapper providing sqlite3-compatible API over libsql (Turso)."""

    def __init__(self, url, auth_token=None):
        import libsql

        self._conn = libsql.connect(url, auth_token=auth_token)
        self._in_tx = False

    def execute(self, sql, params=()):
        normalized = sql.strip().upper()
        if normalized.startswith("BEGIN"):
            self._in_tx = True
            return None
        if normalized == "COMMIT":
            self._conn.commit()
            self._in_tx = False
            return None
        if normalized == "ROLLBACK":
            self._conn.rollback()
            self._in_tx = False
            return None

        cur = self._conn.execute(sql, params)
        if not self._in_tx and normalized.split(None, 1)[0] in {
            "INSERT",
            "UPDATE",
            "DELETE",
            "CREATE",
            "ALTER",
            "DROP",
        }:
            self._conn.commit()
        return TursoCursor(cur)

    def executescript(self, script):
        for stmt in script.split(";"):
            lines = [
                line
                for line in stmt.splitlines()
                if line.strip() and not line.strip().startswith("--")
            ]
            cleaned = "\n".join(lines).strip()
            if cleaned:
                self._conn.execute(cleaned)
        self._conn.commit()

    def close(self):
        self._conn.close()


def get_db():
    """Return a database connection (Turso when configured, otherwise local SQLite)."""
    turso_url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    turso_token = os.environ.get("TURSO_AUTH_TOKEN", "").strip() or None
    if turso_url:
        return TursoConnection(turso_url, auth_token=turso_token)
    if os.environ.get("VERCEL"):
        raise RuntimeError(
            "TURSO_DATABASE_URL is not set in Vercel Environment Variables. "
            "Add TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in Vercel Project Settings and redeploy."
        )
    db = sqlite3.connect(DB_PATH, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    """Initialize database tables from schema.sql."""
    db = get_db()
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        db.executescript(f.read())
    columns = {row["name"] for row in db.execute("PRAGMA table_info(game_state)").fetchall()}
    level_columns = {row["name"] for row in db.execute("PRAGMA table_info(levels)").fetchall()}
    if "track_id" not in level_columns:
        db.execute("ALTER TABLE levels ADD COLUMN track_id INTEGER NOT NULL DEFAULT 1")
    for row in db.execute("SELECT DISTINCT track_id FROM levels").fetchall():
        track_id = row["track_id"]
        db.execute(
            "INSERT OR IGNORE INTO tracks (id, name) VALUES (?, ?)",
            (track_id, f"Level {track_id}"),
        )
    if "selected_track" not in columns:
        db.execute("ALTER TABLE game_state ADD COLUMN selected_track INTEGER NOT NULL DEFAULT 1")
    if "hints_enabled" not in columns:
        db.execute("ALTER TABLE game_state ADD COLUMN hints_enabled INTEGER NOT NULL DEFAULT 1")
    if "submissions_enabled" not in columns:
        db.execute("ALTER TABLE game_state ADD COLUMN submissions_enabled INTEGER NOT NULL DEFAULT 1")
    db.close()
