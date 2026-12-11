"""Admin-only promotional wallet, ad-revenue reporting and milestone review ledger.

Revenue entries are manually transcribed from an ad-network dashboard. This module
never collects payment identifiers or initiates/marks real-money payouts.
"""
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from contextlib import closing
from app.database import connect

MILESTONE_COINS = 200


def _connect():
    db = connect(timeout=20, isolation_level=None)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS admin_credit_audit (
      id TEXT PRIMARY KEY, actor_email TEXT NOT NULL, target_email TEXT NOT NULL,
      amount INTEGER NOT NULL, reason TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS ad_reward_wallets (
      email TEXT PRIMARY KEY, coins INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS admin_ad_revenue (
      id TEXT PRIMARY KEY, actor_email TEXT NOT NULL, source TEXT NOT NULL,
      period TEXT NOT NULL, amount_paise INTEGER NOT NULL, note TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS admin_policy (
      setting TEXT PRIMARY KEY, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS admin_milestone_reviews (
      email TEXT PRIMARY KEY, status TEXT NOT NULL, reviewed_by TEXT NOT NULL,
      note TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """)
    return db


def _policy_enabled(db):
    row = db.execute("SELECT value FROM admin_policy WHERE setting='reinvestment_50_enabled'").fetchone()
    return bool(row and row[0] == "1")


def overview(limit=100):
    with closing(_connect()) as db:
        users, credits = db.execute("SELECT COUNT(*), COALESCE(SUM(balance),0) FROM wallets").fetchone()
        ad_coins = db.execute("SELECT COALESCE(SUM(coins),0) FROM ad_reward_wallets").fetchone()[0]
        rows = db.execute(
            """SELECT w.email,w.balance,COALESCE(a.coins,0),w.created_at,
                      COALESCE(m.status,'not_reviewed')
               FROM wallets w LEFT JOIN ad_reward_wallets a ON a.email=w.email
               LEFT JOIN admin_milestone_reviews m ON m.email=w.email
               ORDER BY w.created_at DESC LIMIT ?""",
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        audit = db.execute(
            "SELECT actor_email,target_email,amount,reason,created_at FROM admin_credit_audit ORDER BY created_at DESC LIMIT 10"
        ).fetchall()
        revenue = db.execute(
            "SELECT id,source,period,amount_paise,note,created_at FROM admin_ad_revenue ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
        gross = int(db.execute("SELECT COALESCE(SUM(amount_paise),0) FROM admin_ad_revenue").fetchone()[0])
        reinvestment_enabled = _policy_enabled(db)
    reinvestment = gross // 2 if reinvestment_enabled else 0
    return {
        "users": int(users), "credits": int(credits), "ad_coins": int(ad_coins),
        "wallets": rows, "audit": audit, "revenue": revenue,
        "gross_revenue_paise": gross, "reinvestment_enabled": reinvestment_enabled,
        "reinvestment_reserve_paise": reinvestment,
    }


def milestone_status(email):
    email = (email or "").strip().lower()
    if not email:
        return "Not available"
    with closing(_connect()) as db:
        row = db.execute("SELECT coins FROM ad_reward_wallets WHERE email=?", (email,)).fetchone()
        review = db.execute("SELECT status FROM admin_milestone_reviews WHERE email=?", (email,)).fetchone()
    coins = int(row[0]) if row else 0
    if coins < MILESTONE_COINS:
        return "In progress"
    if review and review[0] == "reviewed_demo":
        return "Milestone reviewed (demo only; no payout)"
    return "Milestone reached · admin review pending (demo only)"


def review_milestone(actor_email, target_email, note="Milestone reviewed in demo ledger"):
    actor = (actor_email or "").strip().lower()
    target = (target_email or "").strip().lower()
    if not actor or not target or "@" not in target:
        raise ValueError("Valid admin and account email required.")
    with closing(_connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT coins FROM ad_reward_wallets WHERE email=?", (target,)).fetchone()
        if not row or int(row[0]) < MILESTONE_COINS:
            db.rollback()
            raise ValueError("Account has not reached the 200 demo-coin milestone.")
        db.execute(
            """INSERT INTO admin_milestone_reviews(email,status,reviewed_by,note,updated_at)
               VALUES(?,?,?,?,CURRENT_TIMESTAMP)
               ON CONFLICT(email) DO UPDATE SET status=excluded.status,
               reviewed_by=excluded.reviewed_by,note=excluded.note,updated_at=CURRENT_TIMESTAMP""",
            (target, "reviewed_demo", actor, (note or "")[:200]),
        )
        db.commit()
    return "Milestone reviewed in demo ledger. No payment was made."


def log_ad_revenue(actor_email, source, period, amount_rupees, note=""):
    actor = (actor_email or "").strip().lower()
    source = (source or "").strip()[:100]
    period = (period or "").strip()[:80]
    note = (note or "").strip()[:300]
    if not actor or len(source) < 2 or len(period) < 2:
        raise ValueError("Enter the ad-network name and reporting period.")
    try:
        amount = Decimal(str(amount_rupees)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid revenue amount in rupees.")
    if amount <= 0 or amount > Decimal("100000000"):
        raise ValueError("Revenue amount must be greater than ₹0 and within the supported range.")
    paise = int(amount * 100)
    with closing(_connect()) as db:
        db.execute(
            "INSERT INTO admin_ad_revenue(id,actor_email,source,period,amount_paise,note) VALUES(?,?,?,?,?,?)",
            (secrets.token_hex(16), actor, source, period, paise, note),
        )
        db.commit()
    return paise


def set_reinvestment_policy(actor_email, enabled):
    actor = (actor_email or "").strip().lower()
    if not actor:
        raise ValueError("Admin account required.")
    with closing(_connect()) as db:
        db.execute(
            """INSERT INTO admin_policy(setting,value) VALUES('reinvestment_50_enabled',?)
               ON CONFLICT(setting) DO UPDATE SET value=excluded.value""",
            ("1" if enabled else "0",),
        )
        db.commit()
    return bool(enabled)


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
        db.execute("INSERT INTO credit_ledger(id,email,amount,reason) VALUES(?,?,?,?)",
                   (secrets.token_hex(16), target, amount, "admin_adjustment: " + note))
        db.execute("INSERT INTO admin_credit_audit(id,actor_email,target_email,amount,reason) VALUES(?,?,?,?,?)",
                   (secrets.token_hex(16), actor, target, amount, note))
        db.commit()
    return new_balance
