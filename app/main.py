import hashlib
from contextlib import contextmanager
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .pipeline import WORK, generate_video

load_dotenv()
app = FastAPI(title="Prince Story Video AI", version="1.1.0")
ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("QUOTA_DB_PATH", str(WORK / "quota.sqlite3")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()
ACTIVE = 0
MAX_ACTIVE = max(1, int(os.getenv("MAX_CONCURRENT_JOBS", "2")))
DAILY_LIMIT = max(1, int(os.getenv("DAILY_GENERATION_LIMIT", "3")))
RETENTION_HOURS = max(1, int(os.getenv("OUTPUT_RETENTION_HOURS", "24")))
TRUST_PROXY = os.getenv("TRUST_PROXY_HEADERS", "true").lower() == "true"


class GenerateRequest(BaseModel):
    story: str = Field(min_length=10, max_length=12000)
    style: str = Field(default="Cinematic", pattern="^(Cinematic|Realistic|Anime|3D)$")
    aspect_ratio: str = Field(default="16:9", pattern="^(16:9|9:16)$")
    duration: int = Field(default=40, ge=30, le=50)


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("CREATE TABLE IF NOT EXISTS daily_usage (day TEXT NOT NULL, ip_hash TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, ip_hash))")
        yield conn
    finally:
        conn.close()


def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        real = request.headers.get("x-real-ip")
        if real:
            return real.strip()[:64]
    return request.client.host if request.client else "unknown"


def quota_state(ip: str) -> dict:
    day = datetime.now(timezone.utc).date().isoformat()
    digest = hashlib.sha256(ip.encode("utf-8")).hexdigest()
    with db() as conn:
        row = conn.execute("SELECT count FROM daily_usage WHERE day=? AND ip_hash=?", (day, digest)).fetchone()
        used = int(row[0]) if row else 0
    return {"daily_limit": DAILY_LIMIT, "used_today": used, "remaining_today": max(0, DAILY_LIMIT-used),
            "resets_at": "00:00 UTC"}


def reserve_generation(ip: str):
    day = datetime.now(timezone.utc).date().isoformat()
    digest = hashlib.sha256(ip.encode("utf-8")).hexdigest()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT OR IGNORE INTO daily_usage(day, ip_hash, count) VALUES(?,?,0)", (day, digest))
        row = conn.execute("SELECT count FROM daily_usage WHERE day=? AND ip_hash=?", (day, digest)).fetchone()
        used = int(row[0])
        if used >= DAILY_LIMIT:
            conn.rollback()
            raise HTTPException(429, detail={"code":"daily_limit","message":f"Daily limit reached ({DAILY_LIMIT} videos per IP). Try again after 00:00 UTC.","quota":{"daily_limit":DAILY_LIMIT,"used_today":used,"remaining_today":0,"resets_at":"00:00 UTC"}})
        conn.execute("UPDATE daily_usage SET count=count+1 WHERE day=? AND ip_hash=?", (day, digest))
        conn.commit()
        return {"daily_limit": DAILY_LIMIT, "used_today": used+1, "remaining_today": max(0, DAILY_LIMIT-used-1), "resets_at":"00:00 UTC"}


def cleanup_outputs():
    cutoff = time.time() - RETENTION_HOURS * 3600
    now = time.time()
    for item in WORK.iterdir():
        if item.name.startswith(".") and item.is_dir():
            try:
                if item.stat().st_mtime < now - 2 * 3600:
                    import shutil
                    shutil.rmtree(item, ignore_errors=True)
            except OSError:
                pass
        elif item.is_dir() and item.name != "__pycache__":
            try:
                if item.stat().st_mtime < cutoff:
                    import shutil
                    shutil.rmtree(item, ignore_errors=True)
                    with LOCK:
                        JOBS.pop(item.name, None)
            except OSError:
                pass
    with db() as conn:
        conn.execute("DELETE FROM daily_usage WHERE day < ?", (datetime.now(timezone.utc).date().isoformat(),))


def update_job(job_id, **values):
    with LOCK:
        if job_id not in JOBS:
            return
        JOBS[job_id].update(values)
        if "scene_status" in values:
            i = values["scene_status"]["index"] - 1
            if i < len(JOBS[job_id].get("scenes", [])):
                JOBS[job_id]["scenes"][i]["status"] = values["scene_status"]["status"]


def run_job(job_id, req, quota):
    global ACTIVE
    try:
        generate_video(job_id, req.story, req.style, req.aspect_ratio, req.duration,
                       lambda **kw: update_job(job_id, **kw))
    finally:
        with LOCK:
            ACTIVE = max(0, ACTIVE - 1)
            if job_id in JOBS:
                JOBS[job_id]["quota"] = quota


def cleanup_loop():
    while True:
        time.sleep(900)
        try:
            cleanup_outputs()
        except Exception:
            # Cleanup is best-effort and must never interrupt request handling.
            pass


@app.on_event("startup")
def start_cleanup_worker():
    threading.Thread(target=cleanup_loop, daemon=True, name="output-cleanup").start()


@app.get("/api/health")
def health():
    with LOCK:
        active = ACTIVE
    return {"ok": True, "app": "Prince Story Video AI", "mode": "web-only",
            "active_jobs": active, "max_concurrent_jobs": MAX_ACTIVE}


@app.get("/api/quota")
def quota(request: Request):
    return quota_state(client_ip(request))


@app.post("/api/generate", status_code=202)
def create_video(req: GenerateRequest, request: Request):
    global ACTIVE
    cleanup_outputs()
    with LOCK:
        if ACTIVE >= MAX_ACTIVE:
            raise HTTPException(503, detail={"code":"busy","message":"The video studio is busy right now. Please try again in a minute."})
        quota = reserve_generation(client_ip(request))
        job = uuid.uuid4().hex
        JOBS[job] = {"id":job,"status":"queued","stage":"Queued","progress":0,
                     "message":"Your request is queued.","scenes":[],"total_scenes":0,"quota":quota}
        ACTIVE += 1
        threading.Thread(target=run_job, args=(job, req, quota), daemon=True).start()
    return {"job_id":job,"quota":quota,"message":f"Request accepted. {quota['remaining_today']} daily generations remaining."}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "Job not found or expired. Completed videos are automatically removed after the retention period.")
        return dict(job)


@app.get("/videos/{job_id}/final.mp4")
def get_video(job_id: str):
    p = WORK / job_id / "final.mp4"
    if not p.exists():
        raise HTTPException(404, "Video is not ready or has expired. Generate a new video.")
    return FileResponse(p, media_type="video/mp4", filename="prince-story-video.mp4")


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
