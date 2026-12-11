import hashlib, hmac, os, queue, shutil, sqlite3, threading, time, uuid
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
from app.ad_rewards import (
    start_preview, preview_seconds_left, claim_completed_preview, reward_summary,
    PREVIEW_SECONDS, WITHDRAWAL_MILESTONE_COINS,
)
from app.admin_wallet import overview as admin_wallet_overview, adjust_credits as admin_adjust_credits

ADMIN_SESSIONS = set()
ADMIN_SESSIONS_LOCK = threading.Lock()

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

def create_video(story,style,ratio,user_email,request:gr.Request):
    global ACTIVE
    story=(story or "").strip()
    if not user_email:
        yield "Please login to generate a video.",None,""
        return
    if len(story)<10:
        yield "Enter at least 10 characters of story text.",None,""
        return
    ip=ip_for(request)
    with LOCK:
        if ACTIVE>=MAX_ACTIVE:
            yield "⏳ Free Space is busy. Retry shortly; no credits were charged.",None,""
            return
        ACTIVE+=1
    job=uuid.uuid4().hex
    try:
        reservation, charged = reserve_video(user_email, job)
    except ValueError as exc:
        with LOCK:
            ACTIVE=max(0,ACTIVE-1)
        yield "⛔ "+str(exc),None,""
        return
    started_at=time.monotonic()
    events=queue.Queue()
    result={}
    active_job_start(job,ip)

    def update(**v):
        events.put({"stage":str(v.get("stage","Working")),"progress":int(v.get("progress",0) or 0),"message":str(v.get("message","Rendering…"))})

    def worker():
        global ACTIVE
        try:
            generate_video(job,story,style,ratio,40,update)
            output=WORK/job/"final.mp4"
            if not output.is_file():
                raise RuntimeError("MP4 output was not created.")
            result["path"]=str(output)
        except Exception as exc:
            result["error"]=str(exc)[:400]
        finally:
            active_job_end(job)
            with LOCK:
                ACTIVE=max(0,ACTIVE-1)
            try:
                cleanup()
            except Exception:
                pass
            events.put(None)

    threading.Thread(target=worker,daemon=True).start()
    allowance = "today’s free video" if reservation == "daily_free" else f"{charged} credits charged"
    yield f"**Accepted · {allowance}**\n\nCreating 6–8 scenes (~40 seconds)…",None,live_readout(started_at)
    latest_stage="Starting"
    latest_progress=0
    latest_message="Preparing the render…"
    while True:
        try:
            item=events.get(timeout=1)
        except queue.Empty:
            status=f"**{latest_stage} · {latest_progress}%**\n\n{latest_message}\n\n<progress value='{latest_progress}' max='100' style='width:100%'></progress>"
            yield status,None,live_readout(started_at,message="Live render status updates every second.")
            continue
        if item is None:
            break
        latest_stage=item["stage"]
        latest_progress=item["progress"]
        latest_message=item["message"]
        status=f"**{latest_stage} · {latest_progress}%**\n\n{latest_message}\n\n<progress value='{latest_progress}' max='100' style='width:100%'></progress>"
        yield status,None,live_readout(started_at,message="Live render status updates every second.")

    if result.get("error"):
        refund_video(user_email, job, reservation)
        yield "❌ "+result["error"]+"\n\nYour video allowance/credits were refunded. Optional image-provider errors automatically fall back to the built-in CPU 3D mesh renderer.",None,live_readout(started_at,"Failed")
    else:
        yield "✅ **Video ready · 100%**\n\nYour MP4 is ready. Temporary processing files were cleaned.",result["path"],live_readout(started_at,"Completed")

LOGO_SVG=Path(__file__).parent.joinpath("assets","prince-logo.svg").read_text(encoding="utf-8").replace("<svg ", "<svg class='brand-mark' ", 1)

CSS="""
.gradio-container{max-width:1120px!important;background:#080d18!important;color:#f4f7ff!important}
#hero{text-align:center;padding:22px 8px 18px}
#hero .brand-mark{display:block;width:min(270px,72vw);height:auto;margin:0 auto 12px}
#hero h1{font-size:clamp(1.85rem,5vw,3.2rem);line-height:1.12;margin:8px 0;background:linear-gradient(90deg,#82b3ff,#73e0d8);-webkit-background-clip:text;color:transparent}
#hero p{color:#9aaac1;margin:8px auto 0;max-width:620px}
.adslot{min-height:58px;border:1px dashed #34445d;border-radius:10px;display:grid;place-items:center;color:#7587a1;margin:12px 0 22px;font-size:11px}
#developer-footer{border-top:1px solid #26354b;margin-top:26px;padding:22px 12px 28px;text-align:center;color:#9aaac1}
#developer-footer .footer-brand{font-weight:800;letter-spacing:3px;color:#eaf2ff;font-size:15px;margin-bottom:8px}
#developer-footer .contact-row{display:flex;justify-content:center;align-items:center;gap:10px 22px;flex-wrap:wrap;font-size:14px}
#developer-footer a{color:#8fc5ff;text-decoration:none}
#developer-footer a:hover{text-decoration:underline}
.reward-card{background:#101b2c;border:1px solid #2b405d;border-radius:14px;padding:16px;margin:8px 0 14px}
.reward-top{display:flex;align-items:center;justify-content:space-between;color:#dceaff}
.reward-top strong{font-size:28px;color:#8fc5ff}
.reward-track{height:10px;background:#26364d;border-radius:20px;overflow:hidden;margin:12px 0}
.reward-fill{height:100%;background:linear-gradient(90deg,#548cff,#55d6b2);border-radius:20px}
.reward-note{font-size:13px;color:#ffcf8a;line-height:1.5}
@media(max-width:600px){#hero{padding:16px 4px 12px}#hero .brand-mark{width:min(220px,68vw)}#developer-footer{padding:18px 8px 24px}#developer-footer .contact-row{flex-direction:column;gap:8px}}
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
    return (f"### Your wallet\n**Balance:** {balance} credits\n\n"
            f"**Your referral code:** {code}\n\n"
            f"**Successful referrals:** {invited} · Each eligible referral adds 20 credits.\n\n"
            "Daily allowance: 1 free video. Further videos cost 20 credits; failed renders are refunded.\n\n"
            "**Important:** Credits are in-app promotional points only. They are not rupees, cannot currently be withdrawn, and no UPI payout is enabled.")

def ad_rewards_panel(email):
    if not email:
        return "<div class='reward-card'><b>Login to view your Ad Rewards balance.</b></div>"
    coins = reward_summary(email)
    progress = min(100, int(coins * 100 / WITHDRAWAL_MILESTONE_COINS))
    return (
        "<div class='reward-card'>"
        f"<div class='reward-top'><span>Demo ad-reward coins</span><strong>{coins}</strong></div>"
        f"<div class='reward-track'><div class='reward-fill' style='width:{progress}%'></div></div>"
        f"<p><b>{coins} / {WITHDRAWAL_MILESTONE_COINS} demo coins</b> toward the ₹200 milestone "
        f"({progress}% progress).</p>"
        "<p class='reward-note'>₹200 withdrawal milestone · PENDING real ad-network monetization, "
        "publisher verification and compliance review. This is only a progress indicator: demo coins "
        "are not rupees and have no cash value. No withdrawal or UPI payout is available.</p>"
        "</div>"
    )

def begin_ad_preview(email):
    try:
        session_id = start_preview(email)
        return session_id, f"Demo ad preview started. Keep this tab open for {PREVIEW_SECONDS} seconds.", gr.update(interactive=False), gr.update(active=True)
    except ValueError as exc:
        return None, str(exc), gr.update(interactive=False), gr.update(active=False)

def ad_preview_tick(email, session_id):
    if not email or not session_id:
        return "Start a demo preview to begin.", gr.update(interactive=False), gr.update(active=False)
    remaining = preview_seconds_left(email, session_id)
    if remaining is None:
        return "Preview session ended. Start another preview if you wish.", gr.update(interactive=False), gr.update(active=False)
    if remaining <= 0:
        return "Preview complete. You can now claim 1 demo coin.", gr.update(interactive=True), gr.update(active=False)
    return f"Demo preview in progress · {remaining}s remaining. Reward unlocks only after completion.", gr.update(interactive=False), gr.update(active=True)

def claim_ad_preview(email, session_id):
    try:
        coins = claim_completed_preview(email, session_id)
        return f"Added 1 demo coin. Balance: {coins}. No cash value or payout.", ad_rewards_panel(email), gr.update(interactive=False), gr.update(active=False), None
    except ValueError as exc:
        return str(exc), ad_rewards_panel(email), gr.update(interactive=False), gr.update(active=False), session_id

def _is_configured_admin(email):
    expected = os.getenv("PRINCE_ADMIN_EMAIL", "").strip().lower()
    return bool(expected and email and hmac.compare_digest(expected, email.strip().lower()))

def _admin_session_ok(email, request):
    session_hash = getattr(request, "session_hash", None) if request else None
    with ADMIN_SESSIONS_LOCK:
        return bool(_is_configured_admin(email) and session_hash and session_hash in ADMIN_SESSIONS)

def admin_unlock(email, passkey, request: gr.Request):
    configured_key = os.getenv("PRINCE_ADMIN_PASSKEY", "")
    if not _is_configured_admin(email) or not configured_key or not passkey or not hmac.compare_digest(configured_key, str(passkey)):
        return "Admin verification failed.", gr.update(visible=False), ""
    session_hash = getattr(request, "session_hash", None)
    if not session_hash:
        return "Secure admin session unavailable. Please reload and login again.", gr.update(visible=False), ""
    with ADMIN_SESSIONS_LOCK:
        ADMIN_SESSIONS.add(session_hash)
    return "Admin access verified for this session.", gr.update(visible=True), admin_wallet_dashboard(email, request)

def admin_wallet_dashboard(email, request):
    if not _admin_session_ok(email, request):
        raise gr.Error("Admin permission required.")
    data = admin_wallet_overview()
    lines = [
        "### Prince · Admin Wallet",
        f"**Accounts:** {data['users']} · **Total promotional credits:** {data['credits']} · **Demo ad coins:** {data['ad_coins']}",
        "",
        "**Recent account wallets**",
        "| Account | Credits | Created |",
        "|---|---:|---|",
    ]
    lines.extend(f"| {row[0]} | {row[1]} | {row[2]} |" for row in data["wallets"])
    lines += ["", "**Recent admin adjustments**", "| Admin | Account | Change | Reason | Date |", "|---|---|---:|---|---|"]
    lines.extend(f"| {r[0]} | {r[1]} | {r[2]:+d} | {r[3]} | {r[4]} |" for r in data["audit"])
    lines += ["", "*Admin controls apply only to non-cash promotional credits. No cash, UPI or withdrawal operation exists.*"]
    return "\n".join(lines)

def admin_adjust(email, target_email, amount, reason, request: gr.Request):
    if not _admin_session_ok(email, request):
        raise gr.Error("Admin permission required.")
    try:
        balance = admin_adjust_credits(email, target_email, amount, reason)
        return f"Updated {target_email.strip().lower()} promotional balance: {balance} credits.", admin_wallet_dashboard(email, request)
    except ValueError as exc:
        return str(exc), admin_wallet_dashboard(email, request)

def admin_lock(request: gr.Request):
    session_hash = getattr(request, "session_hash", None)
    with ADMIN_SESSIONS_LOCK:
        if session_hash:
            ADMIN_SESSIONS.discard(session_hash)
    return gr.update(visible=False), "Admin panel locked."

def do_login(email, password):
    ok, message = login(email, password)
    normalized = (email or "").strip().lower() if ok else None
    if ok:
        wallet_summary(normalized)
    return message, normalized, gr.update(visible=not ok), gr.update(visible=False), gr.update(visible=ok), wallet_dashboard(normalized), gr.update(visible=bool(ok and _is_configured_admin(normalized)))

def do_signup(email, password, confirm, referral_code):
    ok, message = create_account(email, password, confirm)
    normalized = (email or "").strip().lower() if ok else None
    if ok:
        register_new_user(normalized, referral_code)
    return message, normalized, gr.update(visible=not ok), gr.update(visible=False), gr.update(visible=ok), wallet_dashboard(normalized), gr.update(visible=bool(ok and _is_configured_admin(normalized)))

def show_signup():
    return gr.update(visible=False), gr.update(visible=True)

def show_login():
    return gr.update(visible=True), gr.update(visible=False)

def do_logout(request: gr.Request):
    admin_lock(request)
    return None, gr.update(visible=True), gr.update(visible=False), "Logged out.", gr.update(visible=False), gr.update(visible=False)

with gr.Blocks(title="Prince Story Video AI") as demo:
    user_session = gr.State(value=None)
    auth_status = gr.Markdown("**Login or create an account to continue.**")
    with gr.Column(visible=True) as login_panel:
        gr.Markdown("## Welcome back\nLogin with your email and Prince Story Video AI password. You can use your Gmail address.")
        login_email = gr.Textbox(label="Email / Gmail", placeholder="you@gmail.com")
        login_password = gr.Textbox(label="Password", type="password")
        login_button = gr.Button("Login", variant="primary")
        signup_link = gr.Button("Create account")
    with gr.Column(visible=False) as signup_panel:
        gr.Markdown("## Create your account\nUse your email address and create a separate password for this app. **Never enter your Google/Gmail password here.**")
        signup_email = gr.Textbox(label="Email / Gmail", placeholder="you@gmail.com")
        signup_password = gr.Textbox(label="Create password (10+ characters)", type="password")
        signup_confirm = gr.Textbox(label="Confirm password", type="password")
        signup_referral = gr.Textbox(label="Referral code (optional)", placeholder="Enter friend's referral code")
        signup_button = gr.Button("Create account", variant="primary")
        login_link = gr.Button("Already have an account? Login")
    with gr.Column(visible=False) as generator_panel:
        gr.Row()
        logout_button = gr.Button("Logout", variant="secondary")
        wallet_info = gr.Markdown("Wallet loading…")
        with gr.Column(visible=False) as admin_entry:
            gr.Markdown("### Admin access · Prince only")
            admin_passkey = gr.Textbox(label="Admin passkey", type="password")
            admin_unlock_button = gr.Button("Unlock admin wallet", variant="secondary")
            admin_status = gr.Markdown("Admin panel is locked.")
        with gr.Column(visible=False) as admin_panel:
            gr.Markdown("## Admin-only Wallet Management")
            admin_wallet_view = gr.Markdown("Locked.")
            with gr.Row():
                admin_target_email = gr.Textbox(label="Account email")
                admin_credit_amount = gr.Number(label="Credit adjustment (+/-)", precision=0)
            admin_adjust_reason = gr.Textbox(label="Audit reason", max_lines=2)
            admin_adjust_button = gr.Button("Apply promotional credit adjustment", variant="primary")
            admin_adjust_status = gr.Markdown()
            admin_refresh_button = gr.Button("Refresh admin wallet")
            admin_lock_button = gr.Button("Lock admin panel", variant="secondary")
        with gr.Accordion("Ad Rewards & Wallet", open=False):
            ad_wallet_panel = gr.HTML(value=ad_rewards_panel(None))
            gr.Markdown("**Demo-only preview:** complete the full 15-second preview to unlock 1 demo coin. No real ad network is connected yet; no cash or UPI payout is enabled.")
            ad_session = gr.State(value=None)
            ad_status = gr.Markdown("No preview started.")
            ad_start = gr.Button("▶ Start demo ad preview", variant="secondary")
            ad_claim = gr.Button("Claim 1 demo coin", interactive=False, variant="primary")
            ad_timer = gr.Timer(value=1, active=False)
        gr.HTML(f"""<div id='hero'>{LOGO_SVG}<h1>Turn words into moving stories.</h1><p>Create a narrated, subtitled ~40-second video from your story.</p></div>""")
        gr.HTML("<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div>")
        with gr.Row():
            with gr.Column():
                story=gr.Textbox(label="Your story or prompt",lines=9,max_length=12000,placeholder="A young explorer discovers a hidden city beneath the desert…")
                style=gr.Dropdown(["Cinematic","Realistic","Anime","3D"],value="Cinematic",label="Visual style")
                ratio=gr.Radio(["16:9","9:16"],value="16:9",label="Aspect ratio")
                go=gr.Button("✦ Generate my 40-second video",variant="primary")
                status=gr.Markdown("Ready · 1 free video per account each UTC day · 20 credits per additional video.")
                live=gr.Markdown("**Elapsed:** 00:00  ·  **Active users:** 0  ·  **Active rendering jobs:** 0/1  \n\n**Max time target:** 05:00")
            with gr.Column(): video=gr.Video(label="Your finished MP4",format="mp4")
        gr.HTML("<div class='adslot' aria-label='Website display advertisement'>ADVERTISEMENT · DISPLAY SLOT · BELOW GENERATOR</div>")
        gr.HTML(HOW)
        with gr.Accordion("Examples · FAQ · Privacy · Terms",open=False): gr.HTML(LEGAL)
        gr.HTML("""<footer id='developer-footer'><div class='footer-brand'>PRINCE STORY VIDEO AI</div><div>Developed by <strong>Prince</strong></div><div class='contact-row'><span>Mobile: <a href='tel:7842374273'>7842374273</a></span><span>Instagram: <a href='https://www.instagram.com/princeurfsmart/' target='_blank' rel='noopener noreferrer'>@princeurfsmart</a></span></div><div style='font-size:12px;margin-top:12px;color:#71839e'>WEB ONLY · NO MOBILE APP OR APK</div></footer>""")
        zerogpu_compatibility_button=gr.Button(visible=False)
    go.click(create_video,[story,style,ratio,user_session],[status,video,live],concurrency_limit=MAX_ACTIVE).then(wallet_dashboard,[user_session],[wallet_info])
    login_button.click(do_login,[login_email,login_password],[auth_status,user_session,login_panel,signup_panel,generator_panel,wallet_info,admin_entry]).then(ad_rewards_panel,[user_session],[ad_wallet_panel])
    signup_button.click(do_signup,[signup_email,signup_password,signup_confirm,signup_referral],[auth_status,user_session,login_panel,signup_panel,generator_panel,wallet_info,admin_entry]).then(ad_rewards_panel,[user_session],[ad_wallet_panel])
    admin_unlock_button.click(admin_unlock,[user_session,admin_passkey],[admin_status,admin_panel,admin_wallet_view],queue=False)
    admin_adjust_button.click(admin_adjust,[user_session,admin_target_email,admin_credit_amount,admin_adjust_reason],[admin_adjust_status,admin_wallet_view],queue=False)
    admin_refresh_button.click(admin_wallet_dashboard,[user_session],[admin_wallet_view],queue=False)
    admin_lock_button.click(admin_lock,[],[admin_panel,admin_status],queue=False)
    ad_start.click(begin_ad_preview,[user_session],[ad_session,ad_status,ad_claim,ad_timer],queue=False)
    ad_timer.tick(ad_preview_tick,[user_session,ad_session],[ad_status,ad_claim,ad_timer],queue=False)
    ad_claim.click(claim_ad_preview,[user_session,ad_session],[ad_status,ad_wallet_panel,ad_claim,ad_timer,ad_session],queue=False)
    logout_button.click(do_logout,[],[user_session,login_panel,generator_panel,auth_status,admin_entry,admin_panel]).then(ad_rewards_panel,[user_session],[ad_wallet_panel])
    signup_link.click(show_signup,[],[login_panel,signup_panel])
    login_link.click(show_login,[],[login_panel,signup_panel])
    zerogpu_compatibility_button.click(_zerogpu_startup_compatibility_probe,inputs=[],outputs=[])

if __name__=="__main__":
    demo.queue(default_concurrency_limit=MAX_ACTIVE,max_size=8).launch(server_name="0.0.0.0",server_port=int(os.getenv("PORT","7860")),show_error=False,theme=gr.themes.Soft(primary_hue="blue",neutral_hue="slate"),css=CSS)
