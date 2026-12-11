"""Email/password authentication. Passwords are stored only as salted PBKDF2 hashes."""
import hashlib
import hmac
import re
import secrets
from contextlib import closing

from app.database import connect, IntegrityError, DB_ERRORS

ITERATIONS = 310_000
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def _connect():
    db = connect(timeout=20)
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
            db.execute(
                "INSERT INTO users(email,password_hash,salt) VALUES(?,?,?)",
                (email, digest, salt),
            )
            db.commit()
        return True, "Account create ho gaya. Welcome! Ab isi email aur password se Login kar sakte ho."
    except IntegrityError:
        return False, (
            "Is email se account pehle se bana hua hai. Dobara account mat banao — "
            "Login tab kholo aur wahi app password use karo."
        )
    except DB_ERRORS + (RuntimeError, ValueError, OSError) as exc:
        return False, (
            "Account database mein save nahi ho saka. Storage/database configuration "
            "check karke dobara try karo; account create hua hai ya nahi, confirm kiye "
            "bina naya email use mat karo."
        )


def login(email, password):
    email = (email or "").strip().lower()
    if not email or not password:
        return False, "Email aur password dono enter karo."
    try:
        with closing(_connect()) as db:
            row = db.execute(
                "SELECT password_hash,salt FROM users WHERE email=?",
                (email,),
            ).fetchone()
        if not row:
            return False, (
                "Account is not present in the database currently connected to this Space. "
                "Do not create a duplicate account. Check that the same Hugging Face "
                "Persistent Storage volume or DATABASE_URL used when you registered is attached."
            )
        actual, _ = _password_record(password, row[1])
        if not hmac.compare_digest(actual, row[0]):
            return False, "Email ya password galat hai."
        return True, "Login successful."
    except DB_ERRORS + (RuntimeError, ValueError, OSError):
        return False, (
            "Login database/storage abhi available nahi hai. Dobara Sign Up mat karo; "
            "database connection ya persistent storage check karke phir Login try karo."
        )
