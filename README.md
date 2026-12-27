---
title: Prince Story Video AI
emoji: 🎬
colorFrom: blue
colorTo: purple
sdk: gradio
app_file: app.py
python_version: "3.10"
suggested_hardware: cpu-basic
suggested_storage: small
pinned: false
---

# Prince Story Video AI

A free native Gradio Space that turns a story into a narrated, subtitled video of approximately 40 seconds with 6–8 scenes.

## Rendering pipeline
- Gemini (`GEMINI_API_KEY`) creates the storyboard first; FreeModel (`FREEMODEL_API_KEY`) is the automatic second provider. If both are unavailable, a local storyboard is created.
- The **3D** style renders actual perspective-projected 3D mesh geometry on CPU for every scene: shaded polygon meshes, volumetric character parts, buildings or trees, a ground plane, camera perspective, directional lighting and depth ordering. Optional Gemini or FreeModel image-generation models are tried first when explicitly configured; if unavailable or unsuccessful, the local mesh renderer is used. It does not substitute flat prompt cards.
- Other visual styles use the same zero-cost local image-rendering pipeline when no external media provider is configured.
- Hindi narration uses Edge-TTS Hindi voice for Devanagari text; Latin-script Hinglish uses an Indian English voice. If Edge-TTS is unavailable, eSpeak NG/eSpeak is selected with a matching Hindi or Indian English voice.
- FFmpeg stitches 6–8 scenes into an approximately 40-second MP4 and burns timed subtitles into the video.
- Intermediate files are temporary and automatically removed. Finished videos expire after `OUTPUT_RETENTION_HOURS` (default 24).

## Optional open-source AI video generation (GPU)

The default deployment remains CPU Basic and uses the lightweight local renderer. To enable actual diffusion-based text-to-video generation, use a CUDA-enabled GPU runtime, first install the PyTorch build matching that runtime's CUDA version (from the official PyTorch selector), then install `requirements-gpu.txt` in that GPU environment. Set these environment variables:

- `VIDEO_ENGINE=cogvideox`
- `COGVIDEOX_MODEL=THUDM/CogVideoX-2b` (default)
- `COGVIDEOX_STEPS=30` (10–50; higher is slower)
- `COGVIDEOX_FRAMES=49` (17–49)
- `COGVIDEOX_CHARACTER=...` (optional fixed protagonist description reused across scenes)
- `COGVIDEOX_SEED=1234` (same seed reused across scenes to reduce character drift; exact identity is not guaranteed)
- `COGVIDEOX_FALLBACK=0` (default: stop with a clear error if GPU/model loading fails; set `1` only if you explicitly want the non-AI CPU renderer as a fallback)

The model is downloaded from Hugging Face on first use and requires substantial GPU memory and disk/cache space. GPU availability, model license/terms, hardware quota and download availability depend on the hosting provider. The CPU Basic Space cannot run this diffusion model; leaving `VIDEO_ENGINE=local` preserves the existing free CPU path. CogVideoX output is generated independently per scene, so exact face/wardrobe consistency across all clips is not guaranteed yet.

## Optional free Colab GPU connection (remote worker)

A temporary Google Colab GPU can be connected to this app without changing the default CPU deployment:

1. Open [the PRINCE Colab GPU notebook](https://colab.research.google.com/github/princeofworld/prince-story-video-ai/blob/main/notebooks/PRINCE_Colab_Free_GPU_Worker.ipynb).
2. Select a GPU runtime if Colab offers one, then run the notebook cells in order. Free GPU availability and runtime limits are controlled by Colab and are not guaranteed.
3. The notebook starts the authenticated CogVideoX worker and creates a temporary Cloudflare tunnel. Copy the displayed endpoint and token.
4. In the Hugging Face Space Settings → Variables and secrets, set `VIDEO_ENGINE=remote`, `VIDEO_API_URL=https://...trycloudflare.com/generate`, `VIDEO_API_KEY` as a Secret, and `VIDEO_API_TIMEOUT=1800`.
5. Restart the Space and keep the Colab notebook running while generating videos. When Colab disconnects, start a fresh session and replace the endpoint and token.

The remote worker uses CogVideoX-2B by default and generates actual diffusion-based video clips; the main app still adds Hindi narration, subtitles, and FFmpeg stitching. Each scene is generated separately, so exact character identity across scenes is not guaranteed. The API key is required for every generation request. Never publish or share the token. This is a user-operated temporary GPU bridge, not permanent free hosting.

Other open-source GPU options include [official CogVideoX](https://github.com/zai-org/CogVideo) and [Wan2GP](https://github.com/Rotabla42/Wan2GP). The included connector currently integrates CogVideoX through Colab; Wan2GP remains an alternative standalone UI and is not yet wired as an API backend.

## Optional Matrix-3D panoramic environment mode

Matrix-3D is integrated as an **optional world/environment generator**, not as the main character-animation model. In this mode, each storyboard scene is sent to a separately hosted Matrix-3D GPU worker. Its 360-degree panoramic environment video is then normalized and stitched with the app's Hindi/English narration and subtitles. It does **not** generate a consistent animated protagonist; use the existing local 3D character renderer or the CogVideoX option when character motion is the priority.

The main Hugging Face CPU Space does not install Matrix-3D or run it locally. The worker must run on Linux with an NVIDIA CUDA GPU and an installed Matrix-3D checkout:

1. Review and accept the model access conditions on [Skywork/Matrix-3D on Hugging Face](https://huggingface.co/Skywork/Matrix-3D), then clone [the official Matrix-3D repository](https://github.com/SkyworkAI/Matrix-3D) with its submodules on a CUDA Linux GPU machine.
2. Follow the official repository's installation instructions, download its checkpoints, and verify that the Matrix-3D panorama-image and panorama-video commands work locally. The published whole-pipeline minimum is 16 GB GPU memory; 480p video generation uses about 15 GB in low-VRAM mode. Hardware availability and model access are not guaranteed.
3. Install the isolated worker API dependencies with `pip install -r requirements-matrix3d-worker.txt`.
4. Start the worker with `MATRIX3D_ROOT=/path/to/Matrix-3D`, a strong `MATRIX3D_API_KEY`, and `python matrix3d_worker.py`. Keep the key private and expose the endpoint only over HTTPS.
5. In the Hugging Face Space Settings → Variables and secrets, set `VIDEO_ENGINE=matrix3d`, `MATRIX3D_API_URL=https://YOUR-WORKER/generate`, and `MATRIX3D_API_KEY` as a Secret. Optionally set `MATRIX3D_API_TIMEOUT=5400`, then restart the Space.

The worker defaults to 480p with Matrix-3D's VRAM-management mode and processes one job at a time. This is a panorama/environment tour, not character animation; the final app crops the panorama to the selected 16:9 or 9:16 output. Matrix-3D is **not** connected to the existing free CogVideoX Colab notebook, and a free Colab GPU is not guaranteed to have enough memory for its complete pipeline. Keep `VIDEO_ENGINE=local` or `remote` to preserve the existing generation paths.


## Optional AI video story-match quality check (t2v_metrics)

The [t2v_metrics project](https://github.com/linzhiqiu/t2v_metrics) is an evaluator, not a video generator. PRINCE can optionally send the completed MP4 and original story prompt to a separate GPU worker and receive a VQAScore prompt-alignment estimate. The score is a rough automated signal, not a certified quality grade and not a guarantee that characters, narration, subtitles, or every story detail are correct.

The main Hugging Face CPU Space does **not** install PyTorch, Transformers, or t2v_metrics. Quality scoring stays disabled unless both `QUALITY_CHECKER_URL` and `QUALITY_CHECKER_KEY` are configured:

1. On a separate Linux machine with an NVIDIA CUDA GPU, install the PyTorch build matching its CUDA runtime first.
2. Install the isolated worker dependencies with `pip install -r requirements-quality-worker.txt`.
3. Set a long random `QUALITY_CHECKER_KEY`, optionally choose `QUALITY_MODEL=qwen3-vl-2b`, then start `uvicorn quality_worker:app --host 0.0.0.0 --port 7862`. Put the endpoint behind HTTPS and do not expose the worker without its bearer token.
4. Set `QUALITY_CHECKER_URL=https://YOUR-WORKER/score` and `QUALITY_CHECKER_KEY` as a Secret in the Hugging Face Space. Optionally set `QUALITY_CHECKER_TIMEOUT=600` and `QUALITY_CHECKER_MAX_MB=100`, then restart the Space.
5. Generate a video. PRINCE will run the quality check after the final MP4 is ready. If the worker is unavailable or scoring fails, the video remains available and the failure is recorded in `quality.json`; generation is not failed by the optional checker.

The worker requires CUDA and model downloads, and actual VRAM needs depend on the selected model and runtime. No GPU test has been performed as part of this repository integration. The score should be used as a prompt-alignment hint, not as an automatic pass/fail gate. See the upstream [VQAScore usage and model notes](https://github.com/linzhiqiu/t2v_metrics#video-text-scoring).

## Hindi character-dialogue shorts and dual exports

The generation UI now defaults to a 50-second Hindi short with a narrator plus named character dialogue. Storyboard providers are asked for Devanagari Hindi narration and concise, speaker-attributed dialogue. Edge-TTS uses a dedicated narrator voice and a stable voice per named character (EDGE_TTS_NARRATOR_VOICE, EDGE_TTS_CHARACTER_VOICE_MALE, and EDGE_TTS_CHARACTER_VOICE_FEMALE); eSpeak Hindi is the local fallback. No background-music track is added.

Choose Both (16:9 + 9:16) to render one 16:9 master and derive a 9:16 center-cropped MP4 in the same job. The page previews the 16:9 file and exposes the vertical MP4 as a separate download. Keep important characters and action near the center of the frame because the vertical version is cropped from the wide master.

For genuine diffusion-generated motion, connect the optional authenticated Colab GPU worker and select VIDEO_ENGINE=remote; the default CPU deployment continues to use the built-in 3D mesh renderer with camera motion. A CPU render is not the same as diffusion-generated character animation, and free GPU availability is not guaranteed.

## Zero-cost operation
The CPU 3D mesh renderer, camera motion, narration fallback and FFmpeg stitching require no paid image/video API. Image-model calls are opt-in and only attempted when `GEMINI_IMAGE_MODEL` or `FREEMODEL_IMAGE_MODEL` is explicitly configured; check the provider's pricing/free quota before enabling them. No Vercel, Render, paid video service, mobile app or APK is required.

## Accounts and login
- Returning users see the Login tab by default; Create Account is a separate tab. Users can sign in with their existing account email/ID and app password. New accounts use an email address (including Gmail) and a separate password for this app.
- New accounts receive 20 in-app credits. A valid one-time referral code awards the referrer 20 additional credits.
- Passwords are stored only as salted PBKDF2-HMAC-SHA256 hashes; raw passwords are never stored.
- Never enter a Google/Gmail account password into this app. A Gmail address is only used as the account email; Google Sign-In requires a separate official OAuth integration and configured credentials.
- Password hashes and normalized account IDs are stored in `/data/users.json` when Hugging Face Persistent Storage is mounted and writable. The app imports existing SQLite `users` records into this JSON store once, without replacing records already present in JSON. Wallet balances, credits, referrals, video usage and admin ledgers remain in the shared SQLite database (`/data/users.sqlite3` if already present, otherwise `/data/users.db`) so the existing credit/video workflow is preserved. If `/data` is absent or not writable, the app logs a prominent warning and falls back to local files that may be erased by a Space rebuild. Set `AUTH_USERS_JSON` to override the JSON file path, or use `DATABASE_URL` / `AUTH_DATABASE_URL` / `PRINCE_DATABASE_URL` for external database-backed authentication. `AUTH_DB_PATH` / `PRINCE_DB_PATH` configure the SQLite database used by wallets and ledgers.
- For reliable account retention across Space rebuilds, open the Hugging Face Space Settings → Storage and attach Persistent Storage (choose an appropriate size) mounted at `/data`. Verify the storage is attached to this same Space; a normal container folder is not persistent.
- **Required for existing users:** attach a Persistent Storage volume to this exact Space (`PrinceCreateAI/prince-story-video-ai`) at mount path `/data`, then restart the Space. Keep the same volume attached on every redeploy. The account JSON is `/data/users.json`; the credit/wallet database is `/data/users.sqlite3` or `/data/users.db`. Do not delete or replace either file. If users were registered before persistent storage was attached and the old container filesystem has already been discarded, those account records cannot be reconstructed from an email address; restore the old database backup or reconnect the original volume. The app performs a real write check before selecting `/data`. It keeps an existing `/data/users.sqlite3` database in place for upgrades; a fresh install creates `/data/users.db`. Alternatively set `AUTH_DB_PATH` to a file on an attached persistent volume, or set `DATABASE_URL` to `sqlite:////data/users.db` / an external `postgresql://...` URL (PostgreSQL uses the included psycopg driver). `AUTH_DATABASE_URL` is also accepted. Never point account storage at a temporary directory. A newly available `/data` volume automatically receives a safe SQLite backup of the legacy repository-root `users.sqlite3` file when the target database does not yet exist.
- Passwords remain salted PBKDF2-HMAC-SHA256 hashes (310,000 iterations); raw passwords and login credentials are never persisted. A reload/restart invalidates the in-memory login session for security, so users log in again with the same email and app password. Account and wallet records remain in the configured database; the signup bonus is not re-awarded on later logins. A wallet interrupted during signup is safely initialized at the next login.
- If login reports that the account is not found, do not create a duplicate account: check that the Space is connected to the same persistent `/data` volume or `DATABASE_URL` used when the account was created. Data from an ephemeral filesystem cannot be recovered automatically after it has been erased.
- Login is bound to an opaque server-side session token; logout invalidates that token. Guest visitors can still generate videos without signing up, subject to the IP-based daily limit.

## Usage limits and live status
- Each account receives one free video per UTC day. Additional videos cost 20 in-app credits; failed renders are refunded.
- The wallet shows the user's balance, personal referral code and successful referral count. Referral rewards are one-time per newly registered account.
- Credits are promotional in-app points, not cash or a guaranteed rupee balance. Cash/UPI withdrawal is not enabled; do not advertise credits as redeemable money.
- Signed-in users see only their own Ad Rewards coin balance, the ₹200 milestone counter/status and a timestamped history of completed demo previews. A preview must run for 15 seconds before one demo coin can be claimed; the server checks elapsed time and prevents duplicate claims. Guest users cannot access personal reward records.
- No ad network is integrated, no real ad impression or revenue is recorded, and demo coins have no cash value. The ₹200 progress bar is explicitly pending real ad-network monetization, publisher verification and compliance review. No withdrawal or UPI payout is enabled.
- Default concurrent renders: 1.
- IP addresses are SHA-256 hashed before quota storage.
- The live panel shows elapsed time, distinct active users, active rendering jobs and a configurable maximum-time target. The target is an estimate, not a guaranteed deadline.
- Quota and active-job state use `/data` when persistent Space storage is available; otherwise local storage can reset on restart.

## Hugging Face native setup
This repository uses the Gradio SDK and root `app.py`. Recommended hardware is standard CPU (`cpu-basic`). System packages in `packages.txt` provide FFmpeg, eSpeak NG and subtitle/font support. A hidden, never-invoked `@spaces.GPU` compatibility hook remains registered for ZeroGPU startup validation; actual generation is CPU-only.

## GitHub sync
The workflow `.github/workflows/sync-huggingface.yml` pushes `main` to https://huggingface.co/spaces/PrinceCreateAI/prince-story-video-ai when the GitHub Actions secret `HF_TOKEN` is configured with write access. Without the secret, the sync step safely skips.

## Optional environment variables
- `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_IMAGE_MODEL`, `VIDEO_ENGINE`, `COGVIDEOX_MODEL`, `COGVIDEOX_STEPS`, `COGVIDEOX_FRAMES`, `COGVIDEOX_FALLBACK`
- `FREEMODEL_API_KEY`, `FREEMODEL_BASE_URL`, `FREEMODEL_MODEL`, `FREEMODEL_IMAGE_MODEL`
- `EDGE_TTS_VOICE`, `EDGE_TTS_RATE`
- `DAILY_GENERATION_LIMIT`, `MAX_CONCURRENT_JOBS`, `MAX_EXPECTED_RENDER_SECONDS`, `OUTPUT_RETENTION_HOURS`
- `OUTPUT_DIR`, `QUOTA_DB_PATH`, `AUTH_DB_PATH`, `DATABASE_URL` (or `AUTH_DATABASE_URL`)
- `PRINCE_ADMIN_EMAIL` (exact email used by the Prince admin account) and `ADMIN_PASSKEY` (strong secret stored only as a Space secret; legacy `PRINCE_ADMIN_PASSKEY` is accepted). Both are required; no default passkey exists.

## Admin-only wallet and website ad placements
- A separate **Admin-only Wallet Management** panel is offered only after login with the exact `PRINCE_ADMIN_EMAIL` account and successful `ADMIN_PASSKEY` verification. The passkey is checked server-side using constant-time comparison; an in-memory server session gate protects refresh and adjustment callbacks. Restarting the Space locks admin sessions.
- The admin panel can inspect promotional credit balances and apply audited positive/negative in-app credit adjustments. It cannot issue cash, UPI transfers or withdrawals. Regular accounts do not receive the admin entry or panel.
- Website display-ad placeholders are reserved in non-blocking locations above and below the generator. They do not cover the story form, progress, elapsed-time readout or finished MP4. These are placeholders only: an ad-network account, approved tags and publisher verification are still needed before revenue exists. Actual publisher revenue share depends on the network's terms; a placeholder cannot guarantee 100% revenue.

## Web-only
The Gradio UI includes How It Works, Examples, FAQ, Privacy Policy, Terms of Use and HTML ad-slot placeholders. The product/web-only tagline appears once under the developer contact bar in the top branding card; no duplicate branding footer is rendered. This project is web-only.


## Display ads, community rewards and admin revenue ledger
- Non-blocking display-ad placeholders are placed around the generator and information area. Live ads require an approved ad-network account and provider tags; this app does not control the network's share or guarantee 100% of gross or net proceeds.
- Signed-in users see their own demo reward balance, completed preview history and ₹200-equivalent milestone progress. The UI does not impose a hard daily preview cap. Demo coins are not rupees, verified ad impressions or withdrawable money.
- Launch policy note: early community users are prioritized in the proposed rewards plan. Once traffic grows, the proposed plan reserves 50% of reported ad revenue for platform scaling. This is a future operating policy, not a current cash promise or payout feature.
- Prince's passkey-protected admin dashboard can manually record gross figures copied from the external ad-network dashboard. The dashboard tracks 100% of the amounts entered into its ledger, but it cannot independently verify that every network earning was entered; the ad-network dashboard remains the source of truth. These entries are gross revenue, not calculated net profit, and the ledger is not a live ad-network integration or payment processor. The optional 50% scaling reserve calculates half of manually reported gross revenue; it does not transfer money.
- Admin milestone review is demo-only. The app does not collect UPI/bank details, create a real payout queue, or send/mark real-money payouts.

## Open-source CPU production pipeline (new)

The new preset-driven pipeline is selected in the generator by default. It is additive: choosing **Legacy Renderer** retains the previous local mesh / configured GPU-provider route. Login, signup, /data account persistence, wallet balances, referral records, admin access, and the existing branding are unchanged.

### Stages

1. **Voiceover:** Piper TTS (piper-tts==1.9.2, OHF-Voice/piper1-gpl) synthesizes narrator segments and the assembled track is voice.wav. Existing speaker-locked character dialogue remains supported through the app's existing free Edge-TTS path, with eSpeak fallback when the network voice is unavailable; dialogue is interleaved with Piper narration before silence trimming. The default Piper voice is hi_IN-rohan-medium; the first generation downloads the model into PRINCE_MODEL_DIR (default /data/models). Override with PIPER_VOICE.
2. **Silence trimming:** Auto-Editor (auto-editor==31.13.0) attempts conservative audio silence removal and writes voice_clean.wav. If the executable or export is unavailable, the original WAV is retained and the pipeline reports that fallback in pipeline-manifest.json.
3. **Captions:** faster-whisper (1.2.1) runs on CPU with int8 quantization and the tiny model by default. It writes captions.srt and word-level words.json. Models are downloaded on first use into PRINCE_MODEL_DIR. PyAV is pinned to 18.0.0 because of the upstream decoder compatibility note for faster-whisper 1.2.1.
4. **Animation:** Hyperframes (0.10.75, Apache-2.0) + GSAP (3.14.2) renders each HTML/CSS/GSAP scene to an MP4. Hyperframes' pinned Chrome Headless Shell is provisioned on first use and cached in HYPERFRAMES_CACHE_DIR. No second animation renderer is used by the new path.
5. **Assembly:** FFmpeg concatenates the scene clips, mixes the clean narration and optional BGM (PRINCE_BGM_PATH), and writes a burned-caption MP4 by default. Set CAPTIONS_MODE=soft to mux an SRT sidecar as a soft subtitle stream. The UI exposes 16:9, 9:16, and both exports.

### Presets

- **Story Mode** → presets/story-mode.json: cinematic transitions and dark translucent lower-third captions.
- **Bhakti Status** → presets/bhakti-status.json: gentle zoom and warm devotional caption treatment.
- **Fact Reel** → presets/fact-reel.json: punchy title motion and high-contrast captions.
- **Legacy Renderer**: existing generation path retained for compatibility.

Preset JSON controls the composition layout, GSAP motion profile, and caption styling. The generated job directory also contains pipeline-manifest.json for diagnostics.

### Free CPU / memory settings

The Docker image pins Node.js 22.19.0, Python 3.12 on Debian Trixie, Hyperframes, GSAP, Piper, Auto-Editor, faster-whisper and PyAV. It installs FFmpeg, fonts, espeak-ng and headless Chrome runtime libraries. Whisper defaults to tiny, CPU int8, two CPU threads; Hyperframes runs in low-memory mode and one job at a time. Scene animation is rendered at a light 1280×720 working size, then FFmpeg exports the final 16:9 master at 1920×1080 and the 9:16 version at 1080×1920. Piper and Whisper models and the Hyperframes browser are downloaded lazily on first use, not baked into the image.

Important variables:

- VIDEO_PIPELINE=opensource (default in Docker); set to legacy to disable the new route globally.
- PIPER_VOICE=hi_IN-rohan-medium, PRINCE_MODEL_DIR=/data/models
- WHISPER_MODEL=tiny, WHISPER_CPU_THREADS=2
- HYPERFRAMES_CACHE_DIR=/data/.cache/hyperframes, PRODUCER_LOW_MEMORY_MODE=1
- CAPTIONS_MODE=burn|soft, PRINCE_BGM_PATH=/path/to/track.mp3

No Gemini or FreeModel key is required by this pipeline. Existing GEMINI_API_KEY and FREEMODEL_API_KEY remain optional for the previous storyboard/image-provider features and are not removed or repurposed.

### Storage and licenses

Attach the Space's existing Persistent Storage at /data; do not replace users.json, users.sqlite3, or users.db. The pipeline stores downloaded voice/model/browser caches under /data and generated job files under OUTPUT_DIR. If /data is not mounted, caches are ephemeral and will need to be downloaded again after a rebuild.

License note: Piper's engine is GPL-3.0-or-later. The default Hindi Rohan voice uses the IIT Madras IndicTTS custom license; keep its copyright notice and review the current model card and redistribution/downstream-recipient conditions before commercial distribution. Other Piper voices can be non-commercial (Pratham/Priyamvada are CC BY-NC-SA), so changing PIPER_VOICE requires checking that voice's MODEL_CARD. Hyperframes is Apache-2.0; GSAP and the other dependencies retain their own licenses. This project does not bundle a third-party BGM track.

### GitHub validation

The workflow now validates Python syntax, runs preset tests, installs the pinned npm dependencies, and checks the Hyperframes CLI on pull requests. The Hugging Face push remains limited to non-PR runs on main and still requires the existing HF_TOKEN secret. The Dockerfile does not download Piper/Whisper models at build time.

Quick local checks:

~~~bash
python -m py_compile app.py app/pipeline.py app/open_pipeline.py
python -m unittest tests.test_open_pipeline_presets
npm install --no-audit --no-fund
npx hyperframes --version
npx hyperframes doctor
docker build -t prince-story-video-ai:test .
~~~
