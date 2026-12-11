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

A web-only story-to-video studio that renders one approximately 40-second MP4 from 6–8 scenes.

## Zero-cost default mode

- **No paid video API is needed.** When no video provider key is configured, FFmpeg creates animated local scene cards with gentle motion.
- **Narration:** free Edge TTS is attempted first. If it is unavailable, the container falls back to locally installed eSpeak NG.
- **Subtitles:** timed captions are generated from scene narration and burned into the final video.
- **Storyboard:** optional Google Gemini API creates the scene plan. Set `GEMINI_API_KEY` to use it; if missing or unavailable, a local story splitter continues without blocking video creation.
- **Optional video provider:** only used when both `VIDEO_API_URL` and `VIDEO_API_KEY` are configured.

Local scene cards are intentionally a free fallback, not photorealistic generative AI footage. Gemini availability and free-tier quotas are controlled by Google and may change; the application does not require Gemini to run.

## Hugging Face Spaces

This repository includes a Docker Space configuration. Create a Docker Space and connect this repository. The image listens on port **7860**. Add `GEMINI_API_KEY` as a Space secret if you want Gemini storyboarding; it is optional. No paid video provider secret is required.

Generated MP4s are stored under `outputs/` in the running container. Hugging Face Space local storage may be ephemeral and is subject to the Space's storage limits.

## Run locally

Requires Python 3.12+, FFmpeg with libass/drawtext support, and (optionally) eSpeak NG.

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    uvicorn app.main:app --host 0.0.0.0 --port 7860

Open http://localhost:7860. With no keys configured, local animated scenes and local speech synthesis are used.

## Docker

    docker build -t prince-story-video-ai .
    docker run --rm -p 7860:7860 prince-story-video-ai

## Configuration

| Variable | Required | Purpose |
|---|---:|---|
| `GEMINI_API_KEY` | No | Google Gemini storyboard generation |
| `GEMINI_MODEL` | No | Defaults to `gemini-2.5-flash` |
| `EDGE_TTS_VOICE` | No | Edge TTS voice, defaults to `en-US-AriaNeural` |
| `VIDEO_API_URL` + `VIDEO_API_KEY` | No | Optional external video provider |
| `OUTPUT_DIR` | No | Generated MP4 directory |
| `PORT` | No | Defaults to Hugging Face port 7860 |

## API

- `POST /api/generate` with `story`, `style`, `aspect_ratio`, and `duration` returns a job ID.
- `GET /api/jobs/{job_id}` returns progress and scene statuses.
- `GET /videos/{job_id}/final.mp4` serves the final MP4.
- `GET /api/health` is the health check.

Web application only. No mobile app or APK workflow is included.
