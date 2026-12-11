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

## Pipeline
- Gemini (`GEMINI_API_KEY`) creates the storyboard first; FreeModel (`FREEMODEL_API_KEY`) is the automatic second provider. If both are unavailable, local storyboard scenes are created without an API.
- Optional text-to-video or image-to-video API can render scenes.
- Missing, unavailable, or quota-limited AI services automatically fall back to zero-cost animated scene cards rendered by FFmpeg.
- Narration uses Edge-TTS with local eSpeak NG fallback.
- Subtitles are burned into the final MP4; FFmpeg merges the scenes.
- Temporary processing files are removed after each job; completed videos expire after OUTPUT_RETENTION_HOURS (default 24).

The local fallback is animated scene-card footage, not photorealistic AI video. Third-party APIs may charge their account owner and are not required.

## Usage limits
Default daily limit is 3 generations per IP, reset at 00:00 UTC. Default free-Space concurrency is 1. IP addresses are SHA-256 hashed before quota storage. Quota DB uses /data when persistent Space storage exists; otherwise counters can reset on Space restart. Free hardware can be slow and availability is not guaranteed.

## Hugging Face native setup
This repository uses the Gradio SDK and root app.py. The recommended hardware is standard CPU (`cpu-basic`); no paid GPU is required. A never-invoked `@spaces.GPU` compatibility hook satisfies ZeroGPU startup validation if the Space is temporarily configured on ZeroGPU, while all actual generation remains CPU-only. System packages in packages.txt include ffmpeg and espeak-ng.

## GitHub sync
The workflow .github/workflows/sync-huggingface.yml pushes main to https://huggingface.co/spaces/PrinceCreateAI/prince-story-video-ai when GitHub Actions secret HF_TOKEN is configured with write access to that Space. Without the secret, validation runs and the sync step safely skips.

## Optional environment variables
- GEMINI_API_KEY, GEMINI_MODEL
- OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL
- VIDEO_API_URL, VIDEO_API_KEY, VIDEO_API_MODE, VIDEO_API_IMAGE_URL, VIDEO_API_PROMPT_FIELD
- EDGE_TTS_VOICE
- DAILY_GENERATION_LIMIT, MAX_CONCURRENT_JOBS, OUTPUT_RETENTION_HOURS
- OUTPUT_DIR, QUOTA_DB_PATH

## Web-only
The Gradio UI includes How It Works, Examples, FAQ, Privacy Policy, Terms of Use, and standard HTML ad-slot placeholders. No mobile app, APK, or mobile SDK is included.
