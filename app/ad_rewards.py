"""Demo ad-reward progress. No ad network, cash value, or payout is enabled."""
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

PREVIEW_SECONDS = 15
COINS_PER_COMPLETED_PREVIEW = 1
WITHDRAWAL_MILESTONE_COINS = 200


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
    db.executescript("""
    CREATE TABLE IF NOT EXISTS ad_reward_wallets (
      email TEXT PRIMARY KEY, coins INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS ad_reward_sessions (
      session_id TEXT PRIMARY KEY, email TEXT NOT NULL, started_at REAL NOT NULL,
      claimed INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS ad_reward_ledger (
      id TEXT PRIMARY KEY, email TEXT NOT NULL, coins INTEGER NOT NULL,
      reason TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """)
    return db


def reward_summary(email):
    email = (email or "").strip().lower()
    if not email:
        return 0
    with closing(_connect()) as db:
        row = db.execute("SELECT coins FROM ad_reward_wallets WHERE email=?", (email,)).fetchone()
        return int(row[0]) if row else 0


def start_preview(email):
    email = (email or "").strip().lower()
    if not email:
        raise ValueError("Please login to use Ad Rewards.")
    session_id = secrets.token_urlsafe(24)
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO ad_reward_wallets(email,coins) VALUES(?,0)", (email,))
        db.execute(
            "INSERT INTO ad_reward_sessions(session_id,email,started_at,claimed) VALUES(?,?,?,0)",
            (session_id, email, time.time()),
        )
        db.commit()
    return session_id


def preview_seconds_left(email, session_id):
    email = (email or "").strip().lower()
    with closing(_connect()) as db:
        row = db.execute(
            "SELECT started_at,claimed FROM ad_reward_sessions WHERE session_id=? AND email=?",
            (session_id or "", email),
        ).fetchone()
    if not row or row[1]:
        return None
    return max(0, PREVIEW_SECONDS - int(time.time() - row[0]))


def claim_completed_preview(email, session_id):
    """Award one demo coin only after the server-measured preview duration."""
    email = (email or "").strip().lower()
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT started_at,claimed FROM ad_reward_sessions WHERE session_id=? AND email=?",
            (session_id or "", email),
        ).fetchone()
        if not row:
            db.rollback()
            raise ValueError("Ad preview session expired. Start a new preview.")
        started_at, claimed = row
        if claimed:
            db.rollback()
            raise ValueError("This preview reward has already been claimed.")
        if time.time() - started_at < PREVIEW_SECONDS:
            db.rollback()
            raise ValueError("Please complete the full preview before claiming the demo coin.")
        db.execute("UPDATE ad_reward_sessions SET claimed=1 WHERE session_id=?", (session_id,))
        db.execute("UPDATE ad_reward_wallets SET coins=coins+? WHERE email=?",
                   (COINS_PER_COMPLETED_PREVIEW, email))
        db.execute(
            "INSERT INTO ad_reward_ledger(id,email,coins,reason) VALUES(?,?,?,?)",
            (session_id, email, COINS_PER_COMPLETED_PREVIEW, "completed_demo_preview"),
        )
        db.commit()
    return reward_summary(email)
