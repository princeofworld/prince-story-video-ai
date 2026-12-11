"""Shared SQLite / optional PostgreSQL connection layer for account data."""
import os
import re
import sqlite3
from pathlib import Path

try:
    import psycopg
    IntegrityError = (sqlite3.IntegrityError, psycopg.IntegrityError)
    DB_ERRORS = (sqlite3.Error, psycopg.Error)
except ImportError:
    IntegrityError = sqlite3.IntegrityError
    DB_ERRORS = (sqlite3.Error,)


def _sqlite_path():
    configured = os.getenv("AUTH_DB_PATH")
    if configured:
        path = Path(configured)
    else:
        data = Path("/data")
        root = data if data.exists() and os.access(data, os.W_OK) else Path(__file__).resolve().parent.parent
        path = root / "users.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class _PostgresConnection:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        sql = sql.strip()
        if sql.upper().startswith("PRAGMA "):
            return _EmptyCursor()
        if sql.upper() == "BEGIN IMMEDIATE":
            # psycopg opens a transaction on the schema statements in _connect().
            return _EmptyCursor()
        ignore = bool(re.match(r"INSERT\s+OR\s+IGNORE\s+INTO\s+", sql, re.I))
        if ignore:
            sql = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO\s+", "INSERT INTO ", sql, count=1, flags=re.I)
            sql += " ON CONFLICT DO NOTHING"
        sql = sql.replace("?", "%s")
        cursor = self.raw.cursor()
        cursor.execute(sql, tuple(params or ()))
        return cursor

    def executescript(self, script):
        cursor = self.raw.cursor()
        for statement in script.split(";"):
            if statement.strip():
                cursor.execute(statement)
        return cursor

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


class _EmptyCursor:
    def fetchone(self):
        return None
    def fetchall(self):
        return []


def connect(timeout=20, isolation_level=None, **kwargs):
    url = (os.getenv("DATABASE_URL") or os.getenv("AUTH_DATABASE_URL") or "").strip()
    if not url:
        db = sqlite3.connect(_sqlite_path(), timeout=timeout, isolation_level=isolation_level)
        db.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        return db
    if url.startswith("sqlite:///"):
        raw_path = url[len("sqlite:///"):]
        if raw_path.startswith("/"):
            path = Path(raw_path)
        else:
            path = Path(raw_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=timeout, isolation_level=isolation_level)
        db.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        return db
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    url = url.replace("postgresql+psycopg://", "postgresql://", 1)
    if not url.startswith("postgresql://"):
        raise ValueError("DATABASE_URL must be a sqlite:/// or postgresql:// URL.")
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("Install psycopg[binary] to use PostgreSQL DATABASE_URL.") from exc
    raw = psycopg.connect(url, connect_timeout=max(1, int(timeout)))
    return _PostgresConnection(raw)
