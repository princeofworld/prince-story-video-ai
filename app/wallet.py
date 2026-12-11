"""Account credits, referrals and one-free-video-per-day ledger.

Credits are in-app promotional points, not money or a promise of cash redemption.
"""
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SIGNUP_CREDITS = 20
REFERRAL_CREDITS = 20
VIDEO_COST = 20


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
    db = sqlite3.connect(_db_path(), timeout=20, isolation_level=None)
    db.execute("PRAGMA busy_timeout=20000")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS wallets (
      email TEXT PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0,
      referral_code TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS credit_ledger (
      id TEXT PRIMARY KEY, email TEXT NOT NULL, amount INTEGER NOT NULL,
      reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS referrals (
      referred_email TEXT PRIMARY KEY, referrer_email TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS daily_free_videos (
      email TEXT NOT NULL, day TEXT NOT NULL, job_id TEXT NOT NULL UNIQUE,
      PRIMARY KEY(email, day)
    );
    """)
    return db


def _new_code(db):
    while True:
        code = secrets.token_urlsafe(6).replace("-", "").replace("_", "").upper()[:8]
        if not db.execute("SELECT 1 FROM wallets WHERE referral_code=?", (code,)).fetchone():
            return code


def ensure_wallet(email):
    email = (email or "").strip().lower()
    if not email:
        return
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM wallets WHERE email=?", (email,)).fetchone():
            db.execute("INSERT INTO wallets(email,balance,referral_code) VALUES(?,0,?)", (email, _new_code(db)))
        db.commit()


def register_new_user(email, referral_code=""):
    email = (email or "").strip().lower()
    code = (referral_code or "").strip().upper()
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT 1 FROM wallets WHERE email=?", (email,)).fetchone()
        if existing:
            db.commit()
            return
        own_code = _new_code(db)
        db.execute("INSERT INTO wallets(email,balance,referral_code) VALUES(?,?,?)",
                   (email, SIGNUP_CREDITS, own_code))
        db.execute("INSERT INTO credit_ledger(id,email,amount,reason) VALUES(?,?,?,?)",
                   (secrets.token_hex(16), email, SIGNUP_CREDITS, "signup_bonus"))
        referrer = db.execute("SELECT email FROM wallets WHERE referral_code=?", (code,)).fetchone() if code else None
        if referrer and referrer[0] != email:
            inviter = referrer[0]
            db.execute("INSERT INTO referrals(referred_email,referrer_email) VALUES(?,?)", (email, inviter))
            db.execute("UPDATE wallets SET balance=balance+? WHERE email=?", (REFERRAL_CREDITS, inviter))
            db.execute("INSERT INTO credit_ledger(id,email,amount,reason) VALUES(?,?,?,?)",
                       (secrets.token_hex(16), inviter, REFERRAL_CREDITS, "successful_referral"))
        db.commit()


def reserve_video(email, job_id):
    """Consume today's free slot, then 20 credits for every additional video."""
    email = (email or "").strip().lower()
    day = datetime.now(timezone.utc).date().isoformat()
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM wallets WHERE email=?", (email,)).fetchone():
            db.execute("INSERT INTO wallets(email,balance,referral_code) VALUES(?,0,?)", (email, _new_code(db)))
        used_free = db.execute("SELECT 1 FROM daily_free_videos WHERE email=? AND day=?", (email, day)).fetchone()
        if not used_free:
            db.execute("INSERT INTO daily_free_videos(email,day,job_id) VALUES(?,?,?)", (email, day, job_id))
            db.commit()
            return "daily_free", 0
        row = db.execute("SELECT balance FROM wallets WHERE email=?", (email,)).fetchone()
        if not row or row[0] < VIDEO_COST:
            db.rollback()
            raise ValueError("Aaj ka free video use ho gaya. Extra video ke liye 20 credits chahiye.")
        db.execute("UPDATE wallets SET balance=balance-? WHERE email=?", (VIDEO_COST, email))
        db.execute("INSERT INTO credit_ledger(id,email,amount,reason) VALUES(?,?,?,?)",
                   (job_id, email, -VIDEO_COST, "video_generation"))
        db.commit()
        return "credits", VIDEO_COST


def refund_video(email, job_id, reservation):
    email = (email or "").strip().lower()
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        if reservation == "daily_free":
            db.execute("DELETE FROM daily_free_videos WHERE email=? AND job_id=?", (email, job_id))
        elif reservation == "credits":
            row = db.execute("SELECT amount FROM credit_ledger WHERE id=? AND email=?", (job_id, email)).fetchone()
            if row and row[0] == -VIDEO_COST:
                db.execute("UPDATE wallets SET balance=balance+? WHERE email=?", (VIDEO_COST, email))
                db.execute("UPDATE credit_ledger SET amount=0,reason='video_failed_refund' WHERE id=?", (job_id,))
        db.commit()


def wallet_summary(email):
    email = (email or "").strip().lower()
    ensure_wallet(email)
    with closing(_connect()) as db:
        row = db.execute("SELECT balance,referral_code FROM wallets WHERE email=?", (email,)).fetchone()
    return int(row[0]), row[1]


def referral_count(email):
    with closing(_connect()) as db:
        row = db.execute("SELECT COUNT(*) FROM referrals WHERE referrer_email=?", ((email or "").strip().lower(),)).fetchone()
    return int(row[0])
