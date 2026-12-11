"""Shared SQLite / optional PostgreSQL connection layer for account data.

Account, wallet, referral, reward and admin records all use this connection
factory so a single configured persistent database survives Space rebuilds.
"""
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

try:
    import psycopg
    IntegrityError = (sqlite3.IntegrityError, psycopg.IntegrityError)
    DB_ERRORS = (sqlite3.Error, psycopg.Error)
except ImportError:
    IntegrityError = sqlite3.IntegrityError
    DB_ERRORS = (sqlite3.Error,)


def _copy_legacy_database(source_path, target_path):
    """Move the previous local account DB into a newly mounted /data volume."""
    if not source_path.is_file() or target_path.exists():
        return
    target_path.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(str(source_path), timeout=30)
    target = sqlite3.connect(str(target_path), timeout=30)
    try:
        source.backup(target)
        target.commit()
        logging.warning(
            "Migrated the existing Prince account database from %s to persistent storage %s.",
            source_path, target_path,
        )
    finally:
        target.close()
        source.close()


def _sqlite_path():
    configured = (os.getenv("AUTH_DB_PATH") or os.getenv("PRINCE_DB_PATH") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    data_dir = Path(os.getenv("PRINCE_DATA_DIR", "/data")).expanduser()
    # os.access() can be optimistic on container mounts. Verify that this
    # process can actually create and remove a file before selecting /data.
    try:
        # Do not create /data here: creating an ordinary directory inside the
        # container would look writable but would still be erased on rebuild.
        if not data_dir.is_dir():
            raise OSError("Persistent data mount is not present.")
        probe = data_dir / (".prince-storage-check-" + str(os.getpid()))
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("ok")
        probe.unlink()
        storage_writable = True
    except OSError:
        storage_writable = False

    if storage_writable:
        # Keep an existing database filename untouched so deployed accounts
        # are not stranded by an upgrade. New installs use the requested users.db.
        existing = data_dir / "users.sqlite3"
        path = existing if existing.is_file() else data_dir / "users.db"
        legacy = Path(__file__).resolve().parent.parent / "users.sqlite3"
        if legacy.resolve() != path.resolve():
            _copy_legacy_database(legacy, path)
        return path

    # Local development fallback only. Hugging Face Space rebuilds can erase
    # this path unless persistent /data storage or DATABASE_URL is configured.
    path = Path(__file__).resolve().parent.parent / "users.sqlite3"
    logging.warning(
        "Prince account storage is using non-persistent local path %s. "
        "WARNING: /data is not mounted/writable. Accounts and credits are currently "
        "using ephemeral local storage and can be lost on rebuild. Attach Hugging Face "
        "Persistent Storage at /data, or configure AUTH_DB_PATH/PRINCE_DB_PATH or "
        "DATABASE_URL/AUTH_DATABASE_URL/PRINCE_DATABASE_URL.",
        path,
    )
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
            # psycopg begins a transaction with the first real statement.
            return _EmptyCursor()
        sql = re.sub(
            r"DEFAULT\s+CURRENT_TIMESTAMP\b",
            "DEFAULT (CURRENT_TIMESTAMP::text)",
            sql,
            flags=re.I,
        )
        ignore = bool(re.match(r"INSERT\s+OR\s+IGNORE\s+INTO\s+", sql, re.I))
        if ignore:
            sql = re.sub(
                r"INSERT\s+OR\s+IGNORE\s+INTO\s+",
                "INSERT INTO ",
                sql,
                count=1,
                flags=re.I,
            )
            sql += " ON CONFLICT DO NOTHING"
        sql = sql.replace("?", "%s")
        cursor = self.raw.cursor()
        cursor.execute(sql, tuple(params or ()))
        return cursor

    def executescript(self, script):
        cursor = self.raw.cursor()
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)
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
    url = (os.getenv("DATABASE_URL") or os.getenv("AUTH_DATABASE_URL") or os.getenv("PRINCE_DATABASE_URL") or "").strip()
    if not url:
        db = sqlite3.connect(_sqlite_path(), timeout=timeout, isolation_level=isolation_level)
        db.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        return db

    if url.startswith("sqlite:///"):
        raw_path = url[len("sqlite:///"):]
        path = Path(raw_path).expanduser()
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
