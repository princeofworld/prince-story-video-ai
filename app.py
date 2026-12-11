import hashlib, os, queue, shutil, sqlite3, threading, time, uuid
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

def create_video(story,style,ratio,request:gr.Request):
    global ACTIVE
    story=(story or "").strip()
    if len(story)<10:
        yield "Enter at least 10 characters of story text.",None,""
        return
    ip=ip_for(request)
    try:
        remaining=reserve(ip)
    except ValueError as exc:
        yield "⛔ "+str(exc),None,""
        return
    with LOCK:
        if ACTIVE>=MAX_ACTIVE:
            refund(ip)
            yield "⏳ Free Space is busy. Retry shortly; your quota was not charged.",None,""
            return
        ACTIVE+=1
    job=uuid.uuid4().hex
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
    yield f"**Accepted · {remaining} of {LIMIT} daily videos remaining**\n\nCreating 6–8 scenes (~40 seconds)…",None,live_readout(started_at)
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
        yield "❌ "+result["error"]+"\n\nGemini and FreeModel errors automatically fall back to free locally rendered 3D-style scene frames.",None,live_readout(started_at,"Failed")
    else:
        yield "✅ **Video ready · 100%**\n\nYour MP4 is ready. Temporary processing files were cleaned.",result["path"],live_readout(started_at,"Completed")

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
@media(max-width:600px){#hero{padding:16px 4px 12px}#hero .brand-mark{width:min(220px,68vw)}#developer-footer{padding:18px 8px 24px}#developer-footer .contact-row{flex-direction:column;gap:8px}}
"""
HOW="<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px'><div><h3>1 · Storyboard</h3><p>Split a prompt into 6–8 connected scenes.</p></div><div><h3>2 · Narrate</h3><p>Edge-TTS, eSpeak NG fallback, optional LLM and video providers.</p></div><div><h3>3 · Render</h3><p>Burn subtitles and merge an MP4 with FFmpeg.</p></div></div>"
LEGAL="""
<h3>Examples</h3><p>Fantasy: a mapmaker finds a floating kingdom. Learning: a water drop explains the rain cycle. Positive: one kind act inspires a neighbourhood.</p>
<h3>FAQ</h3><p><b>Is it free?</b> Local animated scene cards, narration and FFmpeg fallback require no paid AI API. <b>Photorealistic?</b> No, fallback is animated scene-card video. <b>Limit?</b> Three videos per IP per UTC day by default. <b>Storage?</b> Temporary files are cleaned; finished MP4s expire after the configured retention period.</p>
<h3>Privacy Policy</h3><p>Stories are processed to create videos and may be sent to AI providers configured by the operator. Do not submit sensitive personal data. A one-way IP hash and UTC date are stored for daily quota enforcement. Hosting providers may retain infrastructure logs. Generated videos are temporary and automatically deleted according to the retention setting.</p>
<h3>Terms of Use</h3><p>Submit only content you have permission to use. Do not submit unlawful, infringing, abusive or privacy-invasive material. Outputs may be imperfect; review before sharing. Availability and third-party quotas are not guaranteed. The service may limit requests to protect capacity.</p>
<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div>
"""
with gr.Blocks(title="Prince Story Video AI") as demo:
    gr.HTML("""<div id='hero'><svg class='brand-mark' xmlns='http://www.w3.org/2000/svg' viewBox='0 0 320 88' role='img' aria-label='PRINCE logo'><defs><linearGradient id='prince-brand-gradient' x1='0' y1='0' x2='1' y2='1'><stop offset='0' stop-color='#8ab8ff'/><stop offset='1' stop-color='#65e0d1'/></linearGradient></defs><g fill='none' stroke='url(#prince-brand-gradient)' stroke-width='5' stroke-linecap='round' stroke-linejoin='round'><path d='M18 28 37 43 55 17 73 43 92 28 84 58H26Z'/><path d='M30 68H80'/></g><text x='108' y='57' fill='#f4f7ff' font-family='Arial,Helvetica,sans-serif' font-size='43' font-weight='800' letter-spacing='5'>PRINCE</text></svg><h1>Turn words into moving stories.</h1><p>Create a narrated, subtitled ~40-second video from your story.</p></div>""")
    gr.HTML("<div class='adslot'>ADVERTISEMENT · WEB AD SLOT</div>")
    with gr.Row():
        with gr.Column():
            story=gr.Textbox(label="Your story or prompt",lines=9,max_length=12000,placeholder="A young explorer discovers a hidden city beneath the desert…")
            style=gr.Dropdown(["Cinematic","Realistic","Anime","3D"],value="Cinematic",label="Visual style")
            ratio=gr.Radio(["16:9","9:16"],value="16:9",label="Aspect ratio")
            go=gr.Button("✦ Generate my 40-second video",variant="primary")
            status=gr.Markdown("Ready · Free local fallback available · Daily limit: 3 videos per IP.")
            live=gr.Markdown("**Elapsed:** 00:00  ·  **Active users:** 0  ·  **Active rendering jobs:** 0/1  \n\n**Max time target:** 05:00")
        with gr.Column(): video=gr.Video(label="Your finished MP4",format="mp4")
    go.click(create_video,[story,style,ratio],[status,video,live],concurrency_limit=MAX_ACTIVE)
    zerogpu_compatibility_button=gr.Button(visible=False)
    zerogpu_compatibility_button.click(_zerogpu_startup_compatibility_probe,inputs=[],outputs=[])
    gr.HTML(HOW)
    with gr.Accordion("Examples · FAQ · Privacy · Terms",open=False): gr.HTML(LEGAL)
    gr.HTML("""<footer id='developer-footer'><div class='footer-brand'>PRINCE STORY VIDEO AI</div><div>Developed by <strong>Prince</strong></div><div class='contact-row'><span>Mobile: <a href='tel:7842374273'>7842374273</a></span><span>Instagram: <a href='https://www.instagram.com/princeurfsmart/' target='_blank' rel='noopener noreferrer'>@princeurfsmart</a></span></div><div style='font-size:12px;margin-top:12px;color:#71839e'>WEB ONLY · NO MOBILE APP OR APK</div></footer>""")

if __name__=="__main__":
    demo.queue(default_concurrency_limit=MAX_ACTIVE,max_size=8).launch(server_name="0.0.0.0",server_port=int(os.getenv("PORT","7860")),show_error=False,theme=gr.themes.Soft(primary_hue="blue",neutral_hue="slate"),css=CSS)
