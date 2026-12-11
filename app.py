import hashlib, hmac, html, os, queue, secrets, shutil, sqlite3, threading, time, uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import gradio as gr
import spaces


# ZeroGPU scans Gradio's registered event handlers, not standalone functions.
# Register a hidden, never-clicked no-op handler to satisfy that startup check.
# The visible generation handler remains CPU-only and never requests a GPU.
@spaces.GPU(duration=1)
def _zerogpu_startup_compatibility_probe():
    return True
from app.pipeline import WORK, generate_video
from app.auth import create_account, login
from app.wallet import register_new_user, reserve_video, refund_video, wallet_summary, referral_count
from app.ad_rewards import WITHDRAWAL_MILESTONE_COINS
from app.admin_wallet import (
    overview as admin_wallet_overview, adjust_credits as admin_adjust_credits,
    log_ad_revenue as admin_log_ad_revenue,
    set_reinvestment_policy as admin_set_reinvestment_policy,
    review_milestone as admin_review_milestone, milestone_status,
)

ADMIN_SESSIONS = set()
ADMIN_SESSIONS_LOCK = threading.Lock()

AUTH_SESSIONS = {}
AUTH_SESSIONS_LOCK = threading.Lock()

def session_email(auth_token, request=None):
    # The random bearer token is scoped to the Gradio State for this browser
    # session. Do not depend on request.session_hash: it may be absent on
    # some Gradio event paths, which previously caused valid logins to fail.
    if not auth_token:
        return None
    with AUTH_SESSIONS_LOCK:
        return AUTH_SESSIONS.get(auth_token)


LIMIT=max(1,int(os.getenv("DAILY_GENERATION_LIMIT","3")))
MAX_ACTIVE=max(1,int(os.getenv("MAX_CONCURRENT_JOBS","1")))
RETENTION=max(1,int(os.getenv("OUTPUT_RETENTION_HOURS","24")))
MAX_EXPECTED_SECONDS=max(60,int(os.getenv("MAX_EXPECTED_RENDER_SECONDS","300")))
ACTIVE=0
LOCK=threading.Lock()
WORK.mkdir(parents=True,exist_ok=True)
DATA=Path("/data") if Path("/data").exists() and os.access("/data",os.W_OK) else WORK
DB=Path(os.getenv("QUOTA_DB_PATH",str(DATA/"quota.sqlite3")))
DB.parent.mkdir(parents=True,exist_ok=True)


def active_job_start(job_id, ip):
    digest=hashlib.sha256(ip.encode()).hexdigest()
    with closing(sqlite3.connect(DB,timeout=20)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS active_jobs(job_id TEXT PRIMARY KEY,ip_hash TEXT NOT NULL,started_at REAL NOT NULL)")
        db.execute("INSERT OR REPLACE INTO active_jobs(job_id,ip_hash,started_at) VALUES(?,?,?)",(job_id,digest,time.time()))
        db.commit()


def active_job_end(job_id):
    with closing(sqlite3.connect(DB,timeout=20)) as db:
        db.execute("DELETE FROM active_jobs WHERE job_id=?",(job_id,))
        db.commit()


def active_job_counts():
    with closing(sqlite3.connect(DB,timeout=10)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS active_jobs(job_id TEXT PRIMARY KEY,ip_hash TEXT NOT NULL,started_at REAL NOT NULL)")
        row=db.execute("SELECT COUNT(*),COUNT(DISTINCT ip_hash) FROM active_jobs").fetchone()
        return int(row[0]),int(row[1])


def format_duration(seconds):
    seconds=max(0,int(seconds))
    minutes,secs=divmod(seconds,60)
    hours,minutes=divmod(minutes,60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def live_readout(started_at, state="Rendering", message=""):
    elapsed=time.monotonic()-started_at
    jobs,users=active_job_counts()
    remaining=MAX_EXPECTED_SECONDS-elapsed
    if state=="Rendering":
        estimate=(f"**Max time target:** {format_duration(remaining)} remaining (not a guaranteed deadline)" if remaining>0 else "**Max time target:** target exceeded; rendering continues.")
        return f"**Elapsed:** {format_duration(elapsed)}  ·  **Active users:** {users}  ·  **Active rendering jobs:** {jobs}/{MAX_ACTIVE}  \n\n{estimate}  \n\n{message}"
    return f"**{state}**  ·  **Total time:** {format_duration(elapsed)}  ·  **Active users now:** {users}  ·  **Active rendering jobs:** {jobs}/{MAX_ACTIVE}"

def ip_for(request):
    if request and request.headers:
        value=request.headers.get("x-forwarded-for","") or request.headers.get("x-real-ip","")
        if value: return value.split(",")[0].strip()[:64]
    return str(request.client.host)[:64] if request and request.client else "unknown"

def reserve(ip):
    day=datetime.now(timezone.utc).date().isoformat()
    digest=hashlib.sha256(ip.encode()).hexdigest()
    with closing(sqlite3.connect(DB,timeout=20,isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=20000")
        db.execute("CREATE TABLE IF NOT EXISTS daily_usage(day TEXT,ip_hash TEXT,count INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(day,ip_hash))")
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO daily_usage VALUES(?,?,0)",(day,digest))
        used=db.execute("SELECT count FROM daily_usage WHERE day=? AND ip_hash=?",(day,digest)).fetchone()[0]
        if used>=LIMIT:
            db.rollback()
            raise ValueError(f"Daily limit reached ({LIMIT} videos per IP). Try again after 00:00 UTC.")
        db.execute("UPDATE daily_usage SET count=count+1 WHERE day=? AND ip_hash=?",(day,digest))
        db.commit()
    return max(0,LIMIT-used-1)

def refund(ip):
    day=datetime.now(timezone.utc).date().isoformat()
    digest=hashlib.sha256(ip.encode()).hexdigest()
    with closing(sqlite3.connect(DB,timeout=10)) as db:
        db.execute("UPDATE daily_usage SET count=MAX(0,count-1) WHERE day=? AND ip_hash=?",(day,digest)); db.commit()

def cleanup():
    cutoff=time.time()-RETENTION*3600
    for p in WORK.iterdir():
        try:
            if p.is_dir() and ((p.name.startswith(".") and p.stat().st_mtime<time.time()-7200) or (not p.name.startswith(".") and p.name!="__pycache__" and p.stat().st_mtime<cutoff)):
                shutil.rmtree(p,ignore_errors=True)
        except OSError: pass
    with closing(sqlite3.connect(DB,timeout=10)) as db:
        db.execute("DELETE FROM daily_usage WHERE day < ?",(datetime.now(timezone.utc).date().isoformat(),)); db.commit()

def create_video(story, style, ratio, auth_token, request: gr.Request):
    global ACTIVE
    story = (story or "").strip()
    email = session_email(auth_token, request)
    if not email:
        yield "Please sign up or log in before generating a video.", None, ""
        return
    if len(story) < 10:
        yield "Enter at least 10 characters of story text.", None, ""
        return
    ip = ip_for(request)
    with LOCK:
        if ACTIVE >= MAX_ACTIVE:
            yield "⏳ Free Space is busy. Retry shortly; no credits were charged.", None, ""
            return
        ACTIVE += 1
    job = uuid.uuid4().hex
    try:
        reservation, charged = reserve_video(email, job)
    except ValueError as exc:
        with LOCK:
            ACTIVE = max(0, ACTIVE - 1)
        yield "⛔ " + str(exc), None, ""
        return
    started_at = time.monotonic()
    events = queue.Queue()
    result = {}
    active_job_start(job, ip)

    def update(**v):
        events.put({"stage": str(v.get("stage", "Working")),
                    "progress": int(v.get("progress", 0) or 0),
                    "message": str(v.get("message", "Rendering…"))})

    def worker():
        global ACTIVE
        try:
            generate_video(job, story, style, ratio, 40, update)
            output = WORK / job / "final.mp4"
            if not output.is_file():
                raise RuntimeError("MP4 output was not created.")
            result["path"] = str(output)
        except Exception as exc:
            result["error"] = str(exc)[:400]
        finally:
            active_job_end(job)
            with LOCK:
                ACTIVE = max(0, ACTIVE - 1)
            try:
                cleanup()
            except Exception:
                pass
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()
    allowance = ("today’s free video" if reservation == "daily_free" else f"{charged} credits charged")
    yield f"**Accepted · {allowance}**\n\nCreating 6–8 scenes (~40 seconds)…", None, live_readout(started_at)
    latest_stage, latest_progress, latest_message = "Starting", 0, "Preparing the render…"
    while True:
        try:
            item = events.get(timeout=1)
        except queue.Empty:
            status = f"**{latest_stage} · {latest_progress}%**\n\n{latest_message}\n\n<progress value='{latest_progress}' max='100' style='width:100%'></progress>"
            yield status, None, live_readout(started_at, message="Live render status updates every second.")
            continue
        if item is None:
            break
        latest_stage, latest_progress, latest_message = item["stage"], item["progress"], item["message"]
        status = f"**{latest_stage} · {latest_progress}%**\n\n{latest_message}\n\n<progress value='{latest_progress}' max='100' style='width:100%'></progress>"
        yield status, None, live_readout(started_at, message="Live render status updates every second.")

    if result.get("error"):
        refund_video(email, job, reservation)
        yield "❌ " + result["error"] + "\n\nYour allowance/credits were refunded. Optional image-provider errors automatically fall back to the built-in CPU 3D mesh renderer.", None, live_readout(started_at, "Failed")
    else:
        yield "✅ **Video ready · 100%**\n\nYour MP4 is ready. Temporary processing files were cleaned.", result["path"], live_readout(started_at, "Completed")

LOGO_SVG=Path(__file__).parent.joinpath("assets","prince-logo.svg").read_text(encoding="utf-8").replace("<svg ", "<svg class='brand-mark' ", 1)

CSS="""
:root{color-scheme:dark;--page:#070b14;--canvas:#0d1322;--surface:#111a2e;--surface-2:#162239;--border:#263650;--text:#f8fafc;--muted:#cbd5e1;--subtle:#94a3b8;--sky:#38bdf8;--indigo:#6366f1}
html,body{background:var(--page)!important;color:var(--text)!important}
.gradio-container{max-width:1120px!important;background:radial-gradient(ellipse at 12% 8%,rgba(14,165,233,.10),transparent 34%),radial-gradient(ellipse at 88% 24%,rgba(139,92,246,.10),transparent 38%),linear-gradient(180deg,var(--page),var(--canvas) 36%,var(--page))!important;background-size:160% 160%!important;animation:prince-canvas-flow 28s ease-in-out infinite;color:var(--text)!important}
.gradio-container,.gradio-container *{box-sizing:border-box}
.gradio-container .prose,.gradio-container .markdown-text,.gradio-container label,.gradio-container h1,.gradio-container h2,.gradio-container h3,.gradio-container h4{color:var(--text)}
.gradio-container p,.gradio-container small,.gradio-container .secondary-text{color:var(--muted)}
.gradio-container .block,.gradio-container .panel,.gradio-container .form,.gradio-container .tabitem,.gradio-container .accordion{background:var(--surface)!important;border:1px solid var(--border)!important;border-radius:14px!important;box-shadow:0 12px 32px rgba(0,0,0,.18)}
.gradio-container .wrap,.gradio-container .gap{color:var(--text)}
.gradio-container input,.gradio-container textarea,.gradio-container select,.gradio-container [role=combobox]{background:#0b1425!important;color:var(--text)!important;border:1px solid #33445f!important;border-radius:10px!important}
.gradio-container input::placeholder,.gradio-container textarea::placeholder{color:#8292aa!important}
.gradio-container input:focus,.gradio-container textarea:focus,.gradio-container select:focus{border-color:var(--sky)!important;box-shadow:0 0 0 2px rgba(56,189,248,.16)!important}
.gradio-container button{border-radius:10px!important;transition:background .16s ease,border-color .16s ease,transform .16s ease}
.gradio-container button.primary,.gradio-container button[variant=primary]{background:linear-gradient(110deg,#0284c7,#4f46e5)!important;border:1px solid #38bdf8!important;color:#fff!important;font-weight:700!important;box-shadow:0 8px 22px rgba(37,99,235,.2)!important}
.gradio-container button.primary:hover,.gradio-container button[variant=primary]:hover{filter:brightness(1.08);transform:translateY(-1px)}
.gradio-container button.secondary,.gradio-container button[variant=secondary]{background:#17243a!important;border:1px solid #3a4c68!important;color:var(--text)!important}
.gradio-container button:focus-visible{outline:2px solid var(--sky)!important;outline-offset:2px}
.gradio-container .tabs{border-bottom:1px solid var(--border)!important}
.gradio-container .tab-nav button{color:var(--muted)!important}
.gradio-container .tab-nav button.selected{color:var(--sky)!important;border-color:var(--sky)!important}
#hero{text-align:center;padding:24px 8px 20px}
#hero .brand-mark{display:block;width:min(250px,70vw);height:auto;margin:0 auto 12px;filter:drop-shadow(0 8px 22px rgba(56,189,248,.12))}
#hero .developer-identity{display:flex;justify-content:center;align-items:center;flex-wrap:wrap;gap:7px 11px;max-width:900px;margin:0 auto 16px;padding:9px 15px;border:1px solid rgba(96,165,250,.28);border-radius:999px;background:linear-gradient(110deg,rgba(14,165,233,.10),rgba(99,102,241,.10),rgba(16,185,129,.08));box-shadow:0 8px 26px rgba(2,6,23,.22),inset 0 1px rgba(255,255,255,.05);color:#e2e8f0;font-size:13px;line-height:1.45}
#hero .developer-identity .identity-role{color:#bae6fd;font-weight:700;letter-spacing:.025em}
#hero .developer-identity strong{color:#fff;font-weight:800}
#hero .developer-identity a{color:#bae6fd;text-decoration:none;font-weight:650}
#hero .developer-identity a:hover{text-decoration:underline;color:#fff}
#hero .developer-identity .identity-divider{color:#64748b}
#hero .brand-tagline{display:inline-flex;justify-content:center;align-items:center;flex-wrap:wrap;gap:8px;margin:0 auto 14px;padding:7px 13px;border:1px solid rgba(96,165,250,.22);border-radius:999px;background:rgba(17,26,46,.72);color:#b9d7f3;font-size:11px;font-weight:750;letter-spacing:.10em;line-height:1.5;text-align:center}
#hero .brand-tagline span{color:#64748b}
#hero h1{font-size:clamp(1.85rem,5vw,3.2rem);line-height:1.12;margin:8px 0;background:linear-gradient(95deg,#f8fafc 8%,#7dd3fc 52%,#a5b4fc 92%);-webkit-background-clip:text;background-clip:text;color:transparent}
#hero p{color:var(--muted);margin:8px auto 0;max-width:620px}
.adslot{min-height:58px;border:1px dashed #34445d;border-radius:12px;display:grid;place-items:center;color:var(--subtle);background:rgba(17,26,46,.62);margin:12px 0 22px;font-size:11px;letter-spacing:.08em}
#user-dashboard-header{align-items:flex-start!important;gap:12px!important;margin:0 0 12px}
#user-dashboard-title{min-width:0}
#user-menu{width:auto!important;flex:0 0 auto!important;margin-left:auto}
#user-menu>div:first-child{border:1px solid #3a4c68!important;border-radius:10px!important;background:#17243a!important;padding:4px 12px!important;min-height:40px}
#user-menu button{width:100%;white-space:nowrap}
#credit-wallet{background:linear-gradient(145deg,#14233b,#111a2e)!important;border:1px solid #365274!important;border-left:3px solid var(--sky)!important;border-radius:14px!important;padding:15px 17px!important;margin:8px 0 14px!important}
#credit-wallet strong{color:#f8fafc}
#ad-rewards-panel .ad-rewards-card{background:linear-gradient(145deg,#121f35,#111a2e);border:1px solid #334763;border-radius:14px;padding:15px 16px;margin:8px 0 16px;box-shadow:0 10px 26px rgba(0,0,0,.14)}
.ad-rewards-heading{font-size:16px;font-weight:700;color:#f8fafc;margin-bottom:10px}
.ad-rewards-slot{min-height:68px;display:grid;place-items:center;border:1px dashed #405572;border-radius:10px;padding:10px;overflow:hidden;background:rgba(7,11,20,.32)}
.ad-slot-placeholder{display:flex;flex-direction:column;gap:4px;text-align:center;color:var(--muted);font-size:13px}
.ad-slot-placeholder strong{color:#f8fafc;font-size:14px}
.ad-rewards-note{font-size:12px;color:var(--subtle);margin:9px 0 0;line-height:1.5}
#video-workspace{background:transparent!important;border:0!important;box-shadow:none!important;padding:0!important}
#story-prompt,#output-video{background:var(--surface)!important;border:1px solid var(--border)!important;border-radius:14px!important;padding:12px!important}
#primary-generate{min-height:48px;font-size:15px!important;letter-spacing:.01em}

@keyframes prince-canvas-flow{0%,100%{background-position:0% 0%}50%{background-position:100% 100%}}
@keyframes prince-card-gradient{0%,100%{background-position:0% 50%;border-color:#263650;box-shadow:0 12px 32px rgba(0,0,0,.18),0 0 0 rgba(56,189,248,0)}50%{background-position:100% 50%;border-color:#405477;box-shadow:0 15px 36px rgba(0,0,0,.22),0 0 18px rgba(99,102,241,.09)}}
@keyframes prince-card-float{0%,100%{transform:translateY(0)}50%{transform:translateY(-2px)}}
.gradio-container .panel,.gradio-container .tabitem,.gradio-container .accordion,#credit-wallet,#story-prompt,#output-video,#ad-rewards-panel .ad-rewards-card{background-image:linear-gradient(125deg,rgba(17,26,46,.98),rgba(19,33,58,.98),rgba(25,29,57,.98),rgba(17,26,46,.98))!important;background-size:260% 260%!important;animation:prince-card-gradient 24s ease-in-out infinite,prince-card-float 10s ease-in-out infinite}
#video-workspace{background:radial-gradient(ellipse at 8% 18%,rgba(14,165,233,.07),transparent 38%),radial-gradient(ellipse at 92% 78%,rgba(139,92,246,.07),transparent 42%)!important;background-size:180% 180%!important;animation:prince-canvas-flow 32s ease-in-out infinite}
@media(prefers-reduced-motion:reduce){.gradio-container,#video-workspace,.gradio-container .panel,.gradio-container .tabitem,.gradio-container .accordion,#credit-wallet,#story-prompt,#output-video,#ad-rewards-panel .ad-rewards-card{animation:none!important;transform:none!important;transition:none!important;background-position:50% 50%!important}}
@media(max-width:600px){#user-dashboard-header{align-items:center!important}#user-menu{min-width:54px}#hero{padding:17px 4px 13px}#hero .brand-mark{width:min(215px,66vw)}#hero .developer-identity{max-width:96%;border-radius:16px;padding:9px 12px;gap:5px 8px;font-size:12px}#credit-wallet{padding:13px!important}}
/* Authentication cards stay readable on desktop and stack naturally on phones. */
#auth-panel{width:100%!important;min-width:0!important}
#auth-panel-cards{width:100%!important;align-items:stretch!important;gap:16px!important}
#login-card,#signup-card{min-width:0!important;padding:18px!important;border:1px solid #304563!important;border-radius:16px!important;background:linear-gradient(145deg,rgba(17,29,50,.98),rgba(18,25,45,.98))!important;box-shadow:0 14px 34px rgba(0,0,0,.22)!important}
#login-card h2,#signup-card h2{margin-top:0!important;color:#f8fafc!important}
#login-card button,#signup-card button{width:100%!important;min-height:46px!important;margin-top:8px!important}
@media(max-width:640px){#auth-panel-cards{flex-direction:column!important}#login-card,#signup-card{width:100%!important}}

/* Official, restrained brand system */
.gradio-container{max-width:1040px!important;min-height:0!important;padding-bottom:28px!important}
html,body{min-height:100%!important;background:#080d18!important}
.gradio-container{background:linear-gradient(180deg,#0b1424 0%,#080d18 100%)!important;animation:none!important}
#hero{max-width:880px;margin:14px auto 18px!important;padding:22px 24px 20px!important;border:1px solid #22334b;border-radius:20px;background:#101b2e;box-shadow:0 18px 48px rgba(0,0,0,.24)}
#hero .brand-mark{width:min(210px,58vw)!important;margin-bottom:14px!important;filter:none!important}
#hero .developer-identity{border-radius:12px!important;background:#14243a!important;border-color:#2a405c!important;box-shadow:none!important}
#hero .brand-tagline{border-radius:8px!important;background:#0c1728!important;letter-spacing:.06em!important}
#hero h1{font-size:clamp(1.65rem,4vw,2.55rem)!important;letter-spacing:-.035em!important}
#hero p{font-size:14px!important}
#auth-panel{max-width:480px!important;width:100%!important;margin:0 auto 28px!important;padding:22px!important;border:1px solid #263a55!important;border-radius:18px!important;background:#101b2e!important;box-shadow:0 20px 55px rgba(0,0,0,.28)!important}
#auth-panel>div:first-child{text-align:center!important}
#auth-panel h3{margin:0 0 5px!important;font-size:22px!important;letter-spacing:-.02em}
#auth-panel p{font-size:13px!important;color:#aebed2!important}
#auth-switcher{display:grid!important;grid-template-columns:1fr 1fr!important;gap:8px!important;margin:16px 0 18px!important;padding:5px!important;border:1px solid #2a3b54!important;border-radius:12px!important;background:#0a1424!important}
#auth-switcher button{min-height:42px!important;margin:0!important;border:1px solid transparent!important;box-shadow:none!important}
#auth-switcher button.secondary{background:transparent!important;border-color:transparent!important;color:#aebed2!important}
#login-card,#signup-card{width:100%!important;min-width:0!important;margin:0!important;padding:0!important;border:0!important;border-radius:0!important;background:transparent!important;box-shadow:none!important;animation:none!important}
#login-card input,#signup-card input{min-height:46px!important}
#login-card button,#signup-card button{width:100%!important;min-height:48px!important;margin-top:14px!important}
#auth-status{max-width:480px;margin:0 auto 14px!important}
.gradio-container .block,.gradio-container .panel,.gradio-container .form,.gradio-container .tabitem,.gradio-container .accordion{box-shadow:none}
#video-workspace{margin-top:20px!important}
@media(max-width:640px){
 .gradio-container{padding-left:12px!important;padding-right:12px!important}
 #hero{margin:8px auto 14px!important;padding:17px 13px!important;border-radius:16px!important}
 #hero .brand-mark{width:min(185px,58vw)!important}
 #hero .developer-identity{max-width:100%!important;border-radius:12px!important}
 #auth-panel{max-width:100%!important;padding:18px!important;margin-bottom:18px!important}
}

"""
HOW="<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px'><div><h3>1 · Storyboard</h3><p>Split a prompt into 6–8 connected scenes.</p></div><div><h3>2 · Narrate</h3><p>Edge-TTS, eSpeak NG fallback, optional LLM and video providers.</p></div><div><h3>3 · Render</h3><p>Burn subtitles and merge an MP4 with FFmpeg.</p></div></div>"
LEGAL="""
<h3>Examples</h3><p>Fantasy: a mapmaker finds a floating kingdom. Learning: a water drop explains the rain cycle. Positive: one kind act inspires a neighbourhood.</p>
<h3>FAQ</h3><p><b>Is it free?</b> Local animated scene cards, narration and FFmpeg fallback require no paid AI API. <b>Photorealistic?</b> No, fallback is animated scene-card video. <b>Limit?</b> One free video per account per UTC day; extra videos cost 20 credits. <b>Storage?</b> Temporary files are cleaned; finished MP4s expire after the configured retention period.</p>
<h3>Privacy Policy</h3><p>Stories are processed to create videos and may be sent to AI providers configured by the operator. Do not submit sensitive personal data. A one-way IP hash and UTC date are stored for daily quota enforcement. Hosting providers may retain infrastructure logs. Generated videos are temporary and automatically deleted according to the retention setting.</p>
<h3>Terms of Use</h3><p>Submit only content you have permission to use. Do not submit unlawful, infringing, abusive or privacy-invasive material. Outputs may be imperfect; review before sharing. Availability and third-party quotas are not guaranteed. The service may limit requests to protect capacity.</p>
<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div>
"""
def wallet_dashboard(email):
    if not email:
        return "Wallet: login required."
    balance, code = wallet_summary(email)
    invited = referral_count(email)
    return (f"### Your account credit wallet\n**Balance:** {balance} credits\n\n"
            f"**Your referral code:** {code}\n\n"
            f"**Successful referrals:** {invited} · Each eligible referral adds 20 credits.\n\n"
            "Daily allowance: 1 free video. Further videos cost 20 credits; failed renders are refunded.\n\n"
            "**Important:** Credits are promotional in-app points, not cash. No cash withdrawal or UPI payout is enabled.")

def ad_rewards_panel(email):
    # Only operator-configured partner markup is rendered here. Keep this value
    # server-side in environment configuration; never accept ad scripts from users.
    configured_slot = (
        os.getenv("PRINCE_AD_SLOT_HTML", "") or os.getenv("AD_SLOT_HTML", "")
    ).strip()
    if configured_slot:
        slot_content = configured_slot
    else:
        slot_content = (
            "<div class='ad-slot-placeholder'>"
            "<strong>Partner placement slot</strong>"
            "<span>Ready for an approved ad tag or partner integration.</span>"
            "</div>"
        )
    return (
        "<section class='ad-rewards-card'>"
        "<div class='ad-rewards-heading'>Ad Slot &amp; Rewards</div>"
        "<div class='ad-rewards-slot'>" + slot_content + "</div>"
        "<p class='ad-rewards-note'>Your account credits and referral balance are shown above. "
        "Partner campaigns can be connected through the server-side "
        "<code>PRINCE_AD_SLOT_HTML</code> environment setting.</p>"
        "</section>"
    )


def _is_configured_admin(email):
    expected = os.getenv("PRINCE_ADMIN_EMAIL", "").strip().lower()
    return bool(expected and email and hmac.compare_digest(expected, email.strip().lower()))

def _admin_session_ok(auth_token, request):
    email = session_email(auth_token, request)
    with ADMIN_SESSIONS_LOCK:
        return bool(_is_configured_admin(email) and auth_token and auth_token in ADMIN_SESSIONS)

def admin_unlock(passkey, auth_token, request: gr.Request):
    email = session_email(auth_token, request)
    configured_key = os.getenv("ADMIN_PASSKEY", "")
    if not _is_configured_admin(email) or not configured_key or not passkey or not hmac.compare_digest(configured_key, str(passkey)):
        return "Admin verification failed.", gr.update(visible=False), ""
    if not auth_token:
        return "Secure admin session unavailable. Reload and login again.", gr.update(visible=False), ""
    with ADMIN_SESSIONS_LOCK:
        ADMIN_SESSIONS.add(auth_token)
    return "Admin access verified for this session.", gr.update(visible=True), admin_wallet_dashboard(auth_token, request)

def _inr(paise):
    return f"₹{int(paise or 0)/100:,.2f}"

def admin_wallet_dashboard(auth_token, request: gr.Request):
    if not _admin_session_ok(auth_token, request):
        raise gr.Error("Admin permission required.")
    data = admin_wallet_overview()
    lines = [
        "### Prince · Admin Wallet & Ad Revenue",
        f"**Accounts:** {data['users']} · **Promotional credits:** {data['credits']} · **Demo ad coins:** {data['ad_coins']}",
        f"**100% of manually reported display-ad revenue recorded in this ledger:** {_inr(data['gross_revenue_paise'])} (gross)",
        f"**50% scaling reserve:** {_inr(data['reinvestment_reserve_paise'])} · Policy {'ON' if data['reinvestment_enabled'] else 'OFF'}",
        "",
        "*Ledger coverage means 100% of the amounts manually entered here are included in this total; it does not mean the app can see or verify 100% of network earnings. Revenue must be copied from the external ad-network dashboard. Figures are gross, not calculated net profit, and may exclude deductions, taxes or fees.*",
        "", "**User accounts & ₹200 demo milestone status**", "| Account | Credits | Demo coins | Milestone | Review | Created |", "|---|---:|---:|---|---|---|",
    ]
    for row in data["wallets"]:
        status = "Reached" if int(row[2]) >= WITHDRAWAL_MILESTONE_COINS else "In progress"
        review = "Reviewed (demo)" if row[4] == "reviewed_demo" else ("Pending review" if status == "Reached" else "—")
        lines.append(f"| {row[0]} | {row[1]} | {row[2]} | {status} | {review} | {row[3]} |")
    lines += ["", "**Recent display-ad revenue entries**", "| Source | Period | Gross amount | Note | Logged |", "|---|---|---:|---|---|"]
    lines.extend(f"| {r[1]} | {r[2]} | {_inr(r[3])} | {r[4]} | {r[5]} |" for r in data["revenue"])
    lines += ["", "**Recent promotional credit adjustments**", "| Admin | Account | Change | Reason | Date |", "|---|---|---:|---|---|"]
    lines.extend(f"| {r[0]} | {r[1]} | {r[2]:+d} | {r[3]} | {r[4]} |" for r in data["audit"])
    lines += ["", "*Milestone review is demo-only. It does not authorize, record or make a payment. No UPI/bank details are collected.*",
              "*Ad-network earnings originate in the ad network account. This panel only logs amounts Prince enters from that dashboard.*"]
    return "\n".join(lines)

def admin_log_revenue(amount, source, period, note, auth_token, request: gr.Request):
    if not _admin_session_ok(auth_token, request):
        raise gr.Error("Admin permission required.")
    email = session_email(auth_token, request)
    try:
        paise = admin_log_ad_revenue(email, source, period, amount, note)
        return f"Logged {_inr(paise)} as reported gross ad-network revenue.", admin_wallet_dashboard(auth_token, request)
    except ValueError as exc:
        return str(exc), admin_wallet_dashboard(auth_token, request)

def admin_toggle_reinvestment(enabled, auth_token, request: gr.Request):
    if not _admin_session_ok(auth_token, request):
        raise gr.Error("Admin permission required.")
    email = session_email(auth_token, request)
    admin_set_reinvestment_policy(email, bool(enabled))
    return ("50% scaling reserve enabled." if enabled else "50% scaling reserve disabled; future policy only.",
            admin_wallet_dashboard(auth_token, request))

def admin_review_user_milestone(target_email, auth_token, request: gr.Request):
    if not _admin_session_ok(auth_token, request):
        raise gr.Error("Admin permission required.")
    email = session_email(auth_token, request)
    try:
        message = admin_review_milestone(email, target_email)
        return message, admin_wallet_dashboard(auth_token, request)
    except ValueError as exc:
        return str(exc), admin_wallet_dashboard(auth_token, request)

def admin_adjust(target_email, amount, reason, auth_token, request: gr.Request):
    if not _admin_session_ok(auth_token, request):
        raise gr.Error("Admin permission required.")
    email = session_email(auth_token, request)
    try:
        balance = admin_adjust_credits(email, target_email, amount, reason)
        return f"Updated {target_email.strip().lower()} promotional balance: {balance} credits.", admin_wallet_dashboard(auth_token, request)
    except ValueError as exc:
        return str(exc), admin_wallet_dashboard(auth_token, request)

def admin_lock(auth_token, request: gr.Request):
    with ADMIN_SESSIONS_LOCK:
        if auth_token:
            ADMIN_SESSIONS.discard(auth_token)
    return gr.update(visible=False), "Admin panel locked."

def do_login(email, password, request: gr.Request):
    auth_token = None
    normalized = None
    ok = False
    try:
        ok, message = login(email, password)
        normalized = (email or "").strip().lower() if ok else None
        if ok:
            auth_token = secrets.token_urlsafe(32)
            with AUTH_SESSIONS_LOCK:
                AUTH_SESSIONS[auth_token] = normalized
            # Repair a wallet left incomplete by an interrupted signup. This is
            # idempotent: existing balances/referrals are never reset or re-awarded.
            register_new_user(normalized)
            wallet_summary(normalized)
        # Build every output before returning so a dashboard/database exception
        # cannot leave the Login button looking as if it did nothing.
        account_text = wallet_dashboard(normalized)
        rewards_html = ad_rewards_panel(normalized)
        account_label_text = f"Signed in as **{normalized or ''}**" if ok else ""
        admin_visible = bool(ok and _is_configured_admin(normalized))
        return (auth_token, message, gr.update(visible=not ok), gr.update(visible=ok),
                account_label_text, account_text, rewards_html, gr.update(visible=admin_visible),
                gr.update(visible=False), gr.update(visible=bool(ok)))
    except Exception as exc:
        if auth_token:
            with AUTH_SESSIONS_LOCK:
                AUTH_SESSIONS.pop(auth_token, None)
        # Keep the user on Login and surface a useful message in the page.
        detail = str(exc).strip().replace("\\n", " ")[:180]
        message = ("Login/database error: " + detail) if detail else (
            "Login abhi complete nahi hua. Database/storage unavailable hai; dobara Sign Up mat karo."
        )
        return (None, message, gr.update(visible=True), gr.update(visible=False),
                "", "Wallet login ke baad load hoga.", ad_rewards_panel(None),
                gr.update(visible=False), gr.update(visible=False), gr.update(visible=False))

def do_signup(email, password, confirm, referral_code, request: gr.Request):
    ok, message = create_account(email, password, confirm)
    normalized = (email or "").strip().lower() if ok else None
    auth_token = None
    if ok:
        try:
            register_new_user(normalized, referral_code)
            wallet_summary(normalized)
        except Exception:
            return (None, "Account created, but wallet setup needs a retry. Please login.",
                    gr.update(visible=True), gr.update(visible=False), "", "Wallet will load after login.",
                    ad_rewards_panel(None), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False))
        auth_token = secrets.token_urlsafe(32)
        with AUTH_SESSIONS_LOCK:
            AUTH_SESSIONS[auth_token] = normalized
    return (auth_token, message, gr.update(visible=not ok), gr.update(visible=ok),
            f"Signed in as **{normalized or ''}**", wallet_dashboard(normalized),
            ad_rewards_panel(normalized), gr.update(visible=bool(ok and _is_configured_admin(normalized))),
            gr.update(visible=False), gr.update(visible=bool(ok)))

def show_signup():
    return gr.update(visible=False), gr.update(visible=True)

def show_login():
    return gr.update(visible=True), gr.update(visible=False)

def refresh_wallet(auth_token, request: gr.Request):
    return wallet_dashboard(session_email(auth_token, request))

def do_logout(auth_token, request: gr.Request):
    with AUTH_SESSIONS_LOCK:
        if auth_token:
            AUTH_SESSIONS.pop(auth_token, None)
    with ADMIN_SESSIONS_LOCK:
        if auth_token:
            ADMIN_SESSIONS.discard(auth_token)
    return (None, gr.update(visible=True), gr.update(visible=False),
            "Logged out. Please log in again to access the video workspace.",
            gr.update(visible=False), gr.update(visible=False), "Admin panel locked.",
            gr.update(visible=False))

with gr.Blocks(title="Prince Story Video AI") as demo:
    auth_token = gr.State(value=None)
    gr.HTML(f"""<div id="hero">{LOGO_SVG}<div class="developer-identity" aria-label="Developer and administrator contact details"><span class="identity-role">Developer / Admin</span><strong>Prince</strong><span class="identity-divider">·</span><span>Mobile <a href="tel:7842374273">7842374273</a></span><span class="identity-divider">·</span><span>Instagram <a href="https://www.instagram.com/princeurfsmart/" target="_blank" rel="noopener noreferrer">@princeurfsmart</a></span></div><div class="brand-tagline">PRINCE STORY VIDEO AI <span>•</span> WEB ONLY - NO MOBILE APP OR APK</div><h1>Turn words into moving stories.</h1><p>Create a narrated, subtitled ~40-second video from your story.</p></div>""")
    auth_status = gr.Markdown("**Please log in or create an account to access the video workspace.**")
    with gr.Column(visible=True, elem_id="auth-panel") as auth_panel:
        gr.Markdown("### Welcome to Prince Story Video AI")
        gr.Markdown("Sign in to continue, or create your account in seconds.")
        with gr.Row(elem_id="auth-switcher"):
            auth_login_tab = gr.Button("Login", variant="primary", elem_id="auth-login-tab")
            auth_signup_tab = gr.Button("Create account", variant="secondary", elem_id="auth-signup-tab")
        with gr.Column(visible=True, elem_id="login-card") as login_card:
            login_email = gr.Textbox(label="Email / Account ID", placeholder="you@example.com")
            login_password = gr.Textbox(label="Password", type="password")
            login_button = gr.Button("Sign in", variant="primary")
            gr.Markdown("Your account and credits stay associated with this email.")
        with gr.Column(visible=False, elem_id="signup-card") as signup_card:
            signup_email = gr.Textbox(label="Email / Account ID", placeholder="you@example.com")
            signup_password = gr.Textbox(label="Create password (10+ characters)", type="password")
            signup_confirm = gr.Textbox(label="Confirm password", type="password")
            signup_referral = gr.Textbox(label="Referral code (optional)")
            signup_button = gr.Button("Create account", variant="primary")
            gr.Markdown("Use a separate password for this app. Never enter your Google password.")
        with gr.Column(visible=False) as account_panel:
            with gr.Row(elem_id="user-dashboard-header"):
                with gr.Column(scale=8, elem_id="user-dashboard-title"):
                    gr.Markdown("## PRINCE")
                with gr.Column(scale=0, min_width=58):
                    with gr.Accordion("⋮", open=False, elem_id="user-menu"):
                        account_label = gr.Markdown()
                        gr.Markdown("### Account & referrals")
                        wallet_info = gr.Markdown("Your personal demo-credit balance will appear here.", elem_id="credit-wallet")
                        with gr.Accordion("Partner & rewards", open=False):
                            ad_wallet_panel = gr.HTML(value=ad_rewards_panel(None), elem_id="ad-rewards-panel")
                        gr.Markdown("---")
                        logout_button = gr.Button("Logout", variant="secondary")
            with gr.Column(visible=False) as admin_entry:
                gr.Markdown("---")
                gr.Markdown("## ADMIN DASHBOARD · RESTRICTED")
                gr.Markdown("Separate administrator area. Access requires the configured admin account and ADMIN_PASSKEY.")
                admin_passkey = gr.Textbox(label="Admin passkey", type="password")
                admin_unlock_button = gr.Button("Unlock admin wallet", variant="secondary")
                admin_status = gr.Markdown("Admin panel is locked.")
            with gr.Column(visible=False) as admin_panel:
                gr.Markdown("## ADMIN-ONLY OVERVIEW & REVENUE LEDGER")
                admin_wallet_view = gr.Markdown("Locked.")
                with gr.Row():
                    admin_target_email = gr.Textbox(label="Account email")
                    admin_credit_amount = gr.Number(label="Credit adjustment (+/-)", precision=0)
                admin_adjust_reason = gr.Textbox(label="Audit reason", max_lines=2)
                admin_adjust_button = gr.Button("Apply promotional credit adjustment", variant="primary")
                admin_adjust_status = gr.Markdown()
                gr.Markdown("### Display-ad revenue ledger")
                gr.Markdown("Enter gross figures from the external ad-network dashboard. This panel does not connect to the network or control its revenue share.")
                with gr.Row():
                    admin_revenue_amount = gr.Number(label="Reported gross revenue (₹)", precision=2)
                    admin_revenue_source = gr.Textbox(label="Ad network / source", placeholder="Approved ad network")
                    admin_revenue_period = gr.Textbox(label="Reporting period", placeholder="2026-12")
                admin_revenue_note = gr.Textbox(label="Revenue note (optional)", max_lines=2)
                admin_revenue_button = gr.Button("Log ad-network revenue", variant="primary")
                admin_revenue_status = gr.Markdown()
                admin_reinvest_toggle = gr.Checkbox(label="Enable proposed 50% scaling reserve (tracking only)", value=False)
                admin_reinvest_button = gr.Button("Save reinvestment policy")
                admin_reinvest_status = gr.Markdown()
                gr.Markdown("### ₹200 demo milestone review (no payouts)")
                admin_milestone_email = gr.Textbox(label="User account email for review")
                admin_milestone_review_button = gr.Button("Mark milestone reviewed (demo only)")
                admin_milestone_status = gr.Markdown()
                admin_refresh_button = gr.Button("Refresh admin dashboard")
                admin_lock_button = gr.Button("Lock admin panel", variant="secondary")
    with gr.Column(visible=False, elem_id="video-workspace") as workspace_panel:
        with gr.Row():
            with gr.Column():
                story = gr.Textbox(label="Your story or prompt", lines=9, max_length=12000,
                                   placeholder="A young explorer discovers a hidden city beneath the desert…", elem_id="story-prompt")
                style = gr.Dropdown(["Cinematic", "Realistic", "Anime", "3D"], value="Cinematic", label="Visual style")
                ratio = gr.Radio(["16:9", "9:16"], value="16:9", label="Aspect ratio")
                go = gr.Button("✦ Generate my 40-second video", variant="primary", elem_id="primary-generate")
                status = gr.Markdown("Your authenticated workspace is ready. Enter a story to begin.")
                live = gr.Markdown("**Elapsed:** 00:00  ·  **Active users:** 0  ·  **Active rendering jobs:** 0/1  \n\n**Max time target:** 05:00")
            with gr.Column():
                video = gr.Video(label="Your finished MP4", format="mp4", elem_id="output-video")
    # Branding is shown once in the top hero card; no duplicate footer.
    zerogpu_compatibility_button = gr.Button(visible=False)

    auth_login_tab.click(show_login, inputs=[], outputs=[login_card, signup_card], queue=False)
    auth_signup_tab.click(show_signup, inputs=[], outputs=[login_card, signup_card], queue=False)

    # Give immediate visible feedback on tap, then run authentication through
    # Gradio's normal queue so callback failures are surfaced consistently.
    login_button.click(lambda: "Checking account…", inputs=[], outputs=[auth_status], queue=False).then(
        do_login, [login_email, login_password],
        [auth_token, auth_status, auth_panel, account_panel, account_label, wallet_info, ad_wallet_panel, admin_entry, admin_panel, workspace_panel]
    )
    signup_button.click(do_signup, [signup_email, signup_password, signup_confirm, signup_referral],
        [auth_token, auth_status, auth_panel, account_panel, account_label, wallet_info, ad_wallet_panel, admin_entry, admin_panel, workspace_panel],
        queue=False)
    logout_button.click(do_logout, [auth_token],
        [auth_token, auth_panel, account_panel, auth_status, admin_entry, admin_panel, admin_status, workspace_panel])
    go.click(create_video, [story, style, ratio, auth_token], [status, video, live],
             concurrency_limit=MAX_ACTIVE).then(refresh_wallet, [auth_token], [wallet_info])
    admin_unlock_button.click(admin_unlock, [admin_passkey, auth_token],
                              [admin_status, admin_panel, admin_wallet_view], queue=False)
    admin_adjust_button.click(admin_adjust, [admin_target_email, admin_credit_amount, admin_adjust_reason, auth_token],
                              [admin_adjust_status, admin_wallet_view], queue=False)
    admin_revenue_button.click(admin_log_revenue,
        [admin_revenue_amount, admin_revenue_source, admin_revenue_period, admin_revenue_note, auth_token],
        [admin_revenue_status, admin_wallet_view], queue=False)
    admin_reinvest_button.click(admin_toggle_reinvestment, [admin_reinvest_toggle, auth_token],
        [admin_reinvest_status, admin_wallet_view], queue=False)
    admin_milestone_review_button.click(admin_review_user_milestone, [admin_milestone_email, auth_token],
        [admin_milestone_status, admin_wallet_view], queue=False)
    admin_refresh_button.click(admin_wallet_dashboard, [auth_token], [admin_wallet_view], queue=False)
    admin_lock_button.click(admin_lock, [auth_token], [admin_panel, admin_status], queue=False)
    zerogpu_compatibility_button.click(_zerogpu_startup_compatibility_probe, inputs=[], outputs=[])

if __name__ == "__main__":
    demo.queue(default_concurrency_limit=MAX_ACTIVE, max_size=8).launch(
        server_name="0.0.0.0", server_port=int(os.getenv("PORT", "7860")),
        show_error=False, theme=gr.themes.Soft(primary_hue="blue", neutral_hue="slate"), css=CSS)
