"""Local email/password accounts for Prince Story Video AI.

Users may register with a Gmail address, but this app never asks for or stores
their Google/Gmail password. Passwords are app-specific and PBKDF2-hashed.
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

ITERATIONS = 310_000
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _db_path():
    configured = os.getenv("AUTH_DB_PATH")
    if configured:
        path = Path(configured)
    else:
        data = Path("/data")
        root = data if data.exists() and os.access(data, os.W_OK) else Path(__file__).resolve().parent.parent
        path = root / "users.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect():
    db = sqlite3.connect(_db_path(), timeout=20)
    db.execute("PRAGMA busy_timeout=20000")
    db.execute("""CREATE TABLE IF NOT EXISTS users (
        email TEXT PRIMARY KEY,
        password_hash TEXT NOT NULL,
        salt TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()
    return db


def _password_record(password, salt=None):
    salt_bytes = bytes.fromhex(salt) if salt else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, ITERATIONS)
    return digest.hex(), salt_bytes.hex()


def create_account(email, password, confirm_password):
    email = (email or "").strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return False, "Valid email address enter karo."
    if len(password or "") < 10:
        return False, "Password kam se kam 10 characters ka hona chahiye."
    if password != confirm_password:
        return False, "Dono passwords match nahi karte."
    digest, salt = _password_record(password)
    try:
        with closing(_connect()) as db:
            db.execute("INSERT INTO users(email,password_hash,salt) VALUES(?,?,?)", (email, digest, salt))
            db.commit()
        return True, "Account create ho gaya. Welcome!"
    except sqlite3.IntegrityError:
        return False, "Is email ka account pehle se hai. Login karo."
    except sqlite3.Error:
        return False, "Account create nahi ho saka. Thodi der baad try karo."


def login(email, password):
    email = (email or "").strip().lower()
    if not email or not password:
        return False, "Email aur password dono enter karo."
    try:
        with closing(_connect()) as db:
            row = db.execute("SELECT password_hash,salt FROM users WHERE email=?", (email,)).fetchone()
        if not row:
            return False, "Email ya password galat hai."
        actual, _ = _password_record(password, row[1])
        if not hmac.compare_digest(actual, row[0]):
            return False, "Email ya password galat hai."
        return True, "Login successful."
    except sqlite3.Error:
        return False, "Login abhi available nahi hai. Dobara try karo."
