---
title: Prince Story Video AI
emoji: 🎬
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
---

# Prince Story Video AI

A strictly web-only story-to-video service. Generates short narrated MP4 videos from 6–8 scenes.

## Generation modes

- **Configured AI provider:** set `VIDEO_API_URL`, `VIDEO_API_KEY`, and `VIDEO_API_MODE=text-to-video` or `image-to-video`. For image-to-video, set `VIDEO_API_IMAGE_URL`. The generic adapter sends a JSON request containing prompt, duration, aspect ratio, style and mode, and expects a response with `video_url`, `url`, or `video_base64`.
- **Automatic free fallback:** if no provider key is configured, the provider call fails, the provider returns a quota/rate-limit error, or its response is invalid, the scene is rendered as a local animated scene card using FFmpeg.
- **Narration and captions:** Edge TTS is attempted, then local eSpeak NG. Timed subtitles are burned into the final MP4.
- **Storyboard:** optional Gemini scene splitting; local story splitting is used if Gemini is missing or unavailable.

The free fallback is intentionally animated text/scene cards, not photorealistic generated footage. External provider APIs may charge the operator; they are never required.

## Public traffic safeguards

- Per-IP daily generation allowance: `DAILY_GENERATION_LIMIT` (default 3).
- Global concurrent generation cap: `MAX_CONCURRENT_JOBS` (default 2).
- Daily quota counters use a SHA-256 hash of the client IP and UTC date in SQLite.
- Completed outputs are automatically deleted after `OUTPUT_RETENTION_HOURS` (default 24). Temporary scene/audio/subtitle files are removed after each job.
- Reverse-proxy IP headers are read when `TRUST_PROXY_HEADERS=true`. Only enable this when the app is behind a trusted proxy that overwrites these headers.
- For multi-replica deployments, use a shared persistent SQLite-compatible volume or replace the quota store with a shared database/rate-limit service. In-memory concurrency/job state is per process.

The default quotas are conservative starting values. Adjust them for your hosting CPU, memory, and storage budget.

## Web ad slots

The page contains standard HTML ad-slot containers only. Add a compliant web publisher script and its approved slot identifiers through your hosting configuration if desired. No mobile advertising SDKs are included.

## Hugging Face Spaces Docker deployment

This repo has Docker Space metadata and listens on port 7860. Generated files and the SQLite quota database live under `outputs/`; configure persistent storage if you need quota counters and videos to survive container restarts. Space storage and compute limits still apply.

## Run locally

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    uvicorn app.main:app --host 0.0.0.0 --port 7860

## Environment

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Optional Gemini storyboard |
| `VIDEO_API_URL`, `VIDEO_API_KEY` | Optional real video provider |
| `VIDEO_API_MODE` | `text-to-video` or `image-to-video` |
| `VIDEO_API_IMAGE_URL` | Source image URL for image-to-video |
| `VIDEO_API_PROMPT_FIELD` | Provider-specific prompt field name |
| `EDGE_TTS_VOICE` | Edge TTS voice |
| `DAILY_GENERATION_LIMIT` | Per-IP daily generation allowance |
| `MAX_CONCURRENT_JOBS` | Global concurrent job limit |
| `OUTPUT_RETENTION_HOURS` | Completed-output retention period |
| `TRUST_PROXY_HEADERS` | Trust forwarded IP headers only behind a trusted proxy |
| `QUOTA_DB_PATH` | SQLite quota database path |
| `OUTPUT_DIR`, `PORT` | Output directory and web port |

## Public information

See the website's How It Works, Examples, FAQ, Privacy Policy, and Terms of Use sections. The site is web-only; there is no mobile app, APK, or mobile SDK.
