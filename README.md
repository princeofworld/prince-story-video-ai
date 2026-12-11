# Prince Story Video AI

A web-only story-to-video studio. Enter a story, choose Cinematic / Realistic / Anime / 3D, select landscape or portrait, and generate one downloadable MP4 from 6–8 sequential scenes.

## Features
- Responsive browser UI with live progress, preview player, and MP4 download.
- FastAPI backend with background generation jobs.
- Optional OpenAI-compatible LLM endpoint for storyboard splitting.
- Configurable text-to-video HTTP provider.
- FFmpeg demo fallback when keys are absent. Demo clips are locally generated text visuals, not AI footage.
- Docker image includes FFmpeg and DejaVu fonts.

## Run locally
Requires Python 3.12+ and FFmpeg with drawtext support.

    python -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    cp .env.example .env
    uvicorn app.main:app --host 0.0.0.0 --port 8000

Open http://localhost:8000. Without API keys, the full pipeline runs using local demo clips.

## Docker
    docker build -t prince-story-video-ai .
    docker run --rm -p 8000:8000 -v "$(pwd)/outputs:/app/outputs" --env-file .env prince-story-video-ai

## Provider configuration
LLM_API_URL, LLM_API_KEY, and LLM_MODEL configure an OpenAI-compatible chat completions endpoint returning JSON with a scenes array.
VIDEO_API_URL and VIDEO_API_KEY configure a text-to-video endpoint. The adapter sends {prompt,duration,aspect_ratio,style} and expects JSON containing video_url, url, or video_base64. Keep keys on the server.

## API
- POST /api/generate with story, style, aspect_ratio, duration returns job_id.
- GET /api/jobs/{job_id} returns progress and scene statuses.
- GET /videos/{job_id}/final.mp4 streams the finished MP4.
- GET /api/health is a health check.

Web application only. No Android/iOS app or APK workflows are included.
