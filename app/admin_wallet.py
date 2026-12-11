"""Admin-only controls for promotional in-app credits (never cash or payouts)."""
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path


def _db_path():
    import os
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
    CREATE TABLE IF NOT EXISTS admin_credit_audit (
      id TEXT PRIMARY KEY, actor_email TEXT NOT NULL, target_email TEXT NOT NULL,
      amount INTEGER NOT NULL, reason TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """)
    return db


def overview(limit=25):
    with closing(_connect()) as db:
        users, credits = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(balance),0) FROM wallets"
        ).fetchone()
        try:
            ad_coins = db.execute(
                "SELECT COALESCE(SUM(coins),0) FROM ad_reward_wallets"
            ).fetchone()[0]
        except sqlite3.OperationalError:
            ad_coins = 0
        rows = db.execute(
            "SELECT email,balance,created_at FROM wallets ORDER BY created_at DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        audit = db.execute(
            "SELECT actor_email,target_email,amount,reason,created_at "
            "FROM admin_credit_audit ORDER BY created_at DESC LIMIT 10"
        ).fetchall()
    return {
        "users": int(users), "credits": int(credits), "ad_coins": int(ad_coins),
        "wallets": rows, "audit": audit,
    }


def adjust_credits(actor_email, target_email, amount, reason):
    actor = (actor_email or "").strip().lower()
    target = (target_email or "").strip().lower()
    note = (reason or "").strip()[:200]
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise ValueError("Enter a whole-number credit adjustment.")
    if not actor or not target or not (1 <= len(target) <= 254) or "@" not in target:
        raise ValueError("Enter a valid target account email.")
    if amount == 0 or abs(amount) > 5000:
        raise ValueError("Adjustment must be between 1 and 5,000 credits (positive or negative).")
    if len(note) < 3:
        raise ValueError("Add an audit reason (at least 3 characters).")
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT balance FROM wallets WHERE email=?", (target,)).fetchone()
        if not row:
            db.rollback()
            raise ValueError("That account has no wallet.")
        new_balance = int(row[0]) + amount
        if new_balance < 0:
            db.rollback()
            raise ValueError("Adjustment would make the wallet balance negative.")
        db.execute("UPDATE wallets SET balance=? WHERE email=?", (new_balance, target))
        db.execute(
            "INSERT INTO credit_ledger(id,email,amount,reason) VALUES(?,?,?,?)",
            (secrets.token_hex(16), target, amount, "admin_adjustment: " + note),
        )
        db.execute(
            "INSERT INTO admin_credit_audit(id,actor_email,target_email,amount,reason) "
            "VALUES(?,?,?,?,?)",
            (secrets.token_hex(16), actor, target, amount, note),
        )
        db.commit()
    return new_balance
