"""Persistent email/password authentication.

Hugging Face persistent storage uses /data/users.json by default. Existing
SQLite account rows are imported once without replacing JSON records. Wallets,
credits, referrals and ledgers remain in the shared persistent database layer.
When an external DATABASE_URL is configured, authentication uses that database.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from app.database import connect, IntegrityError, DB_ERRORS

ITERATIONS = 310_000
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_STORE_LOCK = threading.RLock()
_JSON_STORE_PATH = None


def _external_database_configured():
    return bool((os.getenv("DATABASE_URL") or os.getenv("AUTH_DATABASE_URL")
                 or os.getenv("PRINCE_DATABASE_URL") or "").strip())


def _json_store_path():
    global _JSON_STORE_PATH
    if _JSON_STORE_PATH is not None:
        return _JSON_STORE_PATH
    configured = (os.getenv("AUTH_USERS_JSON") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        _JSON_STORE_PATH = path
        return path

    data_dir = Path(os.getenv("PRINCE_DATA_DIR", "/data")).expanduser()
    try:
        if not data_dir.is_dir():
            raise OSError("/data persistent mount is not present")
        probe = data_dir / (".prince-json-check-" + str(os.getpid()))
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        _JSON_STORE_PATH = data_dir / "users.json"
        return _JSON_STORE_PATH
    except OSError:
        fallback = Path(__file__).resolve().parent.parent / "users.json"
        logging.warning(
            "WARNING: Hugging Face /data persistent storage is not mounted/writable. "
            "Authentication is using %s and may be lost after a Space rebuild. "
            "Attach Persistent Storage mounted at /data or set AUTH_USERS_JSON.",
            fallback,
        )
        _JSON_STORE_PATH = fallback
        return fallback


def _password_record(password, salt=None):
    salt_bytes = bytes.fromhex(salt) if salt else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, ITERATIONS)
    return digest.hex(), salt_bytes.hex()


def _read_json_store():
    path = _json_store_path()
    if not path.exists():
        return {"version": 1, "users": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
            raise ValueError("users.json has an invalid format")
        return data
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        # Never overwrite a damaged store with an empty user list.
        raise RuntimeError(f"Could not read account store {path}: {exc}") from exc


def _write_json_store(data):
    path = _json_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".users-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            if os.path.exists(temporary):
                os.unlink(temporary)
        except OSError:
            pass


def _migrate_sqlite_users_once(data):
    """Import existing SQLite accounts into JSON without replacing JSON entries."""
    if data.get("sqlite_import_complete"):
        return data
    imported = 0
    try:
        with closing(connect(timeout=20)) as db:
            try:
                rows = db.execute(
                    "SELECT email,password_hash,salt,created_at FROM users"
                ).fetchall()
            except sqlite3.Error as exc:
                # A successfully opened database without a legacy users table
                # has nothing to migrate. Connection/storage failures below
                # must not permanently mark the import as complete.
                if "no such table" in str(exc).lower():
                    rows = []
                else:
                    raise
        for email, password_hash, salt, created_at in rows:
            normalized = (email or "").strip().lower()
            if normalized and normalized not in data["users"]:
                data["users"][normalized] = {
                    "password_hash": password_hash,
                    "salt": salt,
                    "created_at": created_at,
                }
                imported += 1
    except (DB_ERRORS + (RuntimeError, ValueError, OSError)) as exc:
        logging.warning("Could not import legacy SQLite account records; migration will retry on next login: %s", exc)
        return data
    data["sqlite_import_complete"] = True
    if imported:
        logging.warning("Imported %d existing account record(s) into persistent users.json.", imported)
    return data


def _load_json_store():
    with _STORE_LOCK:
        data = _read_json_store()
        if not data.get("sqlite_import_complete"):
            data = _migrate_sqlite_users_once(data)
            _write_json_store(data)
        return data


def _sql_create_account(email, password, confirm_password):
    digest, salt = _password_record(password)
    with closing(connect(timeout=20)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
            salt TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("INSERT INTO users(email,password_hash,salt) VALUES(?,?,?)",
                   (email, digest, salt))
        db.commit()


def _sql_login(email, password):
    with closing(connect(timeout=20)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
            salt TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.commit()
        row = db.execute("SELECT password_hash,salt FROM users WHERE email=?", (email,)).fetchone()
    if not row:
        return False, "Account is not present in the configured database. Check the same persistent storage/database used at registration."
    actual, _ = _password_record(password, row[1])
    if not hmac.compare_digest(actual, row[0]):
        return False, "Email ya password galat hai."
    return True, "Login successful."


def create_account(email, password, confirm_password):
    email = (email or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return False, "Valid email address enter karo."
    if len(password or "") < 10:
        return False, "Password kam se kam 10 characters ka hona chahiye."
    if password != confirm_password:
        return False, "Dono passwords match nahi karte."
    try:
        if _external_database_configured():
            _sql_create_account(email, password, confirm_password)
        else:
            digest, salt = _password_record(password)
            with _STORE_LOCK:
                data = _load_json_store()
                if email in data["users"]:
                    return False, "Is email se account pehle se bana hua hai. Login tab use karo."
                data["users"][email] = {
                    "password_hash": digest,
                    "salt": salt,
                    "created_at": __import__("datetime").datetime.now(
                        __import__("datetime").timezone.utc
                    ).isoformat(),
                }
                _write_json_store(data)
        return True, "Account create ho gaya. Welcome! Ab isi email aur password se Login kar sakte ho."
    except IntegrityError:
        return False, "Is email se account pehle se bana hua hai. Login tab use karo."
    except (DB_ERRORS + (RuntimeError, ValueError, OSError, json.JSONDecodeError)) as exc:
        logging.exception("Account creation failed")
        return False, f"Account save nahi ho saka: {str(exc)[:180]}"


def login(email, password):
    email = (email or "").strip().lower()
    if not email or not password:
        return False, "Email aur password dono enter karo."
    try:
        if _external_database_configured():
            return _sql_login(email, password)
        with _STORE_LOCK:
            data = _load_json_store()
            row = data["users"].get(email)
        if not row:
            return False, (
                "Account is not present in the persistent account store connected to this Space. "
                "Do not create a duplicate. The original account database/volume must be reattached; "
                "if its old storage was erased, those records cannot be recovered from the email alone."
            )
        actual, _ = _password_record(password, row.get("salt", ""))
        if not hmac.compare_digest(actual, row.get("password_hash", "")):
            return False, "Email ya password galat hai."
        return True, "Login successful."
    except (DB_ERRORS + (RuntimeError, ValueError, OSError, json.JSONDecodeError)) as exc:
        logging.exception("Login failed")
        return False, f"Login/account storage error: {str(exc)[:180]}"
