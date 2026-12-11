import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

WORK = Path(os.getenv("OUTPUT_DIR", "outputs"))
WORK.mkdir(parents=True, exist_ok=True)


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _decode_scenes(raw: str):
    """Parse a provider's JSON response into the shared scene schema."""
    raw = str(raw or "").strip()
    fence = chr(96) * 3
    if raw.startswith(fence):
        raw = re.sub(r"^\x60{3}(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*\x60{3}$", "", raw)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return []
        try:
            parsed = json.loads(match.group(0))
        except ValueError:
            return []
    items = parsed.get("scenes", []) if isinstance(parsed, dict) else []
    if not isinstance(items, list):
        return []
    clean = []
    for item in items:
        if isinstance(item, dict) and str(item.get("prompt", "")).strip():
            clean.append({
                "prompt": str(item.get("prompt", "")).strip()[:1200],
                "narration": str(item.get("narration", "")).strip()[:700],
            })
    return clean


def _gemini_scenes(story: str, style: str, count: int):
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return []
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + quote(model, safe="") + ":generateContent?key=" + quote(api_key, safe="")
    )
    prompt = (
        f"Turn this story into exactly {count} sequential scenes for a {style} video. "
        "Return ONLY valid JSON: {\"scenes\":[{\"prompt\":\"visual description\","
        "\"narration\":\"spoken narration\"}]}. Each scene should advance the story, "
        "keep character and setting continuity, and have concise narration. "
        "Do not add markdown fences. STORY:\n" + story
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7},
    }
    req = Request(endpoint, data=json.dumps(body).encode("utf-8"),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=45) as response:
        data = json.loads(response.read().decode("utf-8"))
    raw = data["candidates"][0]["content"]["parts"][0]["text"]
    return _decode_scenes(raw)


def _freemodel_scenes(story: str, style: str, count: int):
    """Use FreeModel's OpenAI-compatible chat endpoint when Gemini is unavailable."""
    api_key = os.getenv("FREEMODEL_API_KEY", "").strip()
    if not api_key:
        return []
    base_url = os.getenv("FREEMODEL_BASE_URL", "https://freemodel.in/v1").strip().rstrip("/")
    model = os.getenv("FREEMODEL_MODEL", "deepseek-v4.1-flash-1017").strip()
    prompt = (
        f"Turn the story into exactly {count} sequential scenes for a {style} video. "
        "Return only a valid JSON object with this exact shape: "
        "{\"scenes\":[{\"prompt\":\"visual description\",\"narration\":\"spoken narration\"}]}. "
        "Keep characters, locations and visual style consistent. No markdown fences.\n\nSTORY:\n"
        + story
    )
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You create concise, coherent video storyboards. Output valid JSON only."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
    }
    req = Request(
        base_url + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=60) as response:
        data = json.loads(response.read().decode("utf-8"))
    return _decode_scenes(data["choices"][0]["message"]["content"])

def split_story(story: str, style: str):
    words = len(story.split())
    count = max(6, min(8, round(words / 28) or 6))

    # Provider order: Gemini first, then FreeModel, then deterministic local scenes.
    scenes = []
    try:
        scenes = _gemini_scenes(story, style, count)
    except Exception:
        scenes = []
    if not scenes:
        try:
            scenes = _freemodel_scenes(story, style, count)
        except Exception:
            scenes = []

    if not scenes:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", story.strip()) if s.strip()]
        if not sentences:
            sentences = [story.strip()]
        scenes = []
        for i in range(count):
            start = math.floor(i * len(sentences) / count)
            end = max(start + 1, math.floor((i + 1) * len(sentences) / count))
            narration = " ".join(sentences[start:end])
            scenes.append({
                "prompt": f"{style} cinematic scene illustrating: {narration[:900]}",
                "narration": narration[:700],
            })

    scenes = scenes[:8]
    while len(scenes) < 6:
        scenes.append({
            "prompt": f"{style} visual continuation, consistent characters and setting.",
            "narration": "",
        })
    return scenes

def _escape_filter_path(path: Path):
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def make_local_clip(scene, path: Path, seconds: float, width: int, height: int, index: int):
    # Free, local animated scene card: no paid video service or external media required.
    text_file = path.with_suffix(".txt")
    text_file.write_text(textwrap.fill(scene.get("prompt", f"Scene {index}"), 34)[:420], encoding="utf-8")
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    vf = (
        f"drawtext=fontfile={font}:textfile='{_escape_filter_path(text_file)}':"
        f"fontcolor=white:fontsize={max(24, width // 38)}:line_spacing=14:"
        "x=(w-text_w)/2:y=(h-text_h)/2:box=1:boxcolor=black@0.42:boxborderw=30,"
        f"zoompan=z='min(zoom+0.0007,1.07)':d=1:s={width}x{height}:fps=24"
    )
    try:
        run(["ffmpeg", "-y", "-f", "lavfi", "-i",
             f"color=c=0x14243b:s={width}x{height}:r=24:d={seconds}",
             "-vf", vf, "-t", str(seconds), "-an", "-c:v", "libx264",
             "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)])
    finally:
        text_file.unlink(missing_ok=True)


def provider_clip(scene, path: Path, seconds: float, ratio: str, style: str):
    # Optional adapter; never called unless BOTH endpoint and key are configured.
    endpoint = os.getenv("VIDEO_API_URL", "").strip()
    key = os.getenv("VIDEO_API_KEY", "").strip()
    if not endpoint or not key:
        return False
    mode = os.getenv("VIDEO_API_MODE", "text-to-video").strip().lower()
    if mode not in {"text-to-video", "image-to-video"}:
        mode = "text-to-video"
    image_url = str(scene.get("image_url") or os.getenv("VIDEO_API_IMAGE_URL", "")).strip()
    if mode == "image-to-video" and not image_url:
        raise RuntimeError("Image-to-video selected but VIDEO_API_IMAGE_URL is not configured")
    payload = {"prompt": scene["prompt"], "duration": seconds,
               "aspect_ratio": ratio, "style": style, "mode": mode}
    if mode == "image-to-video":
        payload["image_url"] = image_url
    prompt_field = os.getenv("VIDEO_API_PROMPT_FIELD", "prompt").strip() or "prompt"
    if prompt_field != "prompt":
        payload[prompt_field] = payload.pop("prompt")
    req = Request(endpoint, data=json.dumps(payload).encode("utf-8"),
                  headers={"Authorization": "Bearer " + key,
                           "Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=240) as response:
        data = json.loads(response.read().decode("utf-8"))
    video_url = data.get("video_url") or data.get("url")
    if video_url:
        with urlopen(video_url, timeout=240) as response:
            path.write_bytes(response.read())
    elif data.get("video_base64"):
        import base64
        path.write_bytes(base64.b64decode(data["video_base64"]))
    else:
        raise RuntimeError("Video provider response needs video_url, url, or video_base64")
    return path.exists() and path.stat().st_size > 0


def _make_srt(scenes, total_seconds: int, path: Path):
    count = len(scenes)
    lines = []
    for i, scene in enumerate(scenes):
        narration = str(scene.get("narration", "")).strip()
        if not narration:
            continue
        start = total_seconds * i / count
        end = total_seconds * (i + 1) / count
        def stamp(value):
            ms = round(value * 1000)
            hours, ms = divmod(ms, 3600000)
            minutes, ms = divmod(ms, 60000)
            seconds, ms = divmod(ms, 1000)
            return f"{hours:02d}:{minutes:02d}:{seconds:02d},{ms:03d}"
        lines.extend([str(len(lines) // 3 + 1), f"{stamp(start)} --> {stamp(end)}",
                      textwrap.fill(narration.replace("-->", "—"), 72), ""])
    path.write_text("\n".join(lines), encoding="utf-8")


async def _edge_tts(text: str, output: Path):
    import edge_tts
    voice = os.getenv("EDGE_TTS_VOICE", "en-US-AriaNeural")
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(output))


def make_narration(scenes, folder: Path, total_seconds: int):
    narration = " ".join(str(s.get("narration", "")).strip() for s in scenes
                         if str(s.get("narration", "")).strip())
    audio = folder / "voice.mp3"
    if narration:
        try:
            asyncio.run(_edge_tts(narration, audio))
        except Exception:
            # Offline local TTS fallback keeps the no-paid-API pipeline usable.
            if shutil.which("espeak-ng"):
                run(["espeak-ng", "-s", "145", "-w", str(folder / "voice.wav"), narration[:12000]])
                audio = folder / "voice.wav"
            elif shutil.which("espeak"):
                run(["espeak", "-s", "145", "-w", str(folder / "voice.wav"), narration[:12000]])
                audio = folder / "voice.wav"
            else:
                audio = None
    else:
        audio = None
    subtitles = folder / "captions.srt"
    _make_srt(scenes, total_seconds, subtitles)
    return audio, subtitles


def generate_video(job_id, story, style, ratio, duration, update):
    final_dir = WORK / job_id
    final_dir.mkdir(parents=True, exist_ok=True)
    try:
        update(status="running", stage="Storyboarding", progress=3,
               message="Creating 6–8 scenes with Gemini or local fallback…")
        scenes = split_story(story, style)
        count = len(scenes)
        seconds = float(duration) / count
        update(total_scenes=count,
               scenes=[{"index": i + 1, "status": "pending", "prompt": s["prompt"]}
                       for i, s in enumerate(scenes)],
               stage="Generating scenes", progress=8)
        width, height = (1280, 720) if ratio == "16:9" else (720, 1280)

        # All intermediate video/audio/subtitle files live in this auto-deleted temp folder.
        with tempfile.TemporaryDirectory(prefix=f".{job_id}-", dir=str(WORK)) as temp_name:
            folder = Path(temp_name)
            clips = []
            provider_failed = False
            provider_configured = bool(os.getenv("VIDEO_API_URL", "").strip() and os.getenv("VIDEO_API_KEY", "").strip())
            for i, scene in enumerate(scenes):
                update(stage=f"Generating Scene {i + 1}", current_scene=i + 1,
                       progress=8 + int(67 * i / count),
                       message=f"Generating scene {i + 1} of {count}…",
                       scene_status={"index": i + 1, "status": "generating"})
                raw = folder / f"raw-{i + 1:02d}.mp4"
                normalized = folder / f"scene-{i + 1:02d}.mp4"
                used_provider = False
                if provider_configured and not provider_failed:
                    try:
                        used_provider = provider_clip(scene, raw, seconds, ratio, style)
                    except Exception as provider_error:
                        # A quota/error response disables further provider calls for this job.
                        provider_failed = True
                        update(message=f"AI video provider unavailable ({str(provider_error)[:120]}). Switching to free local scenes.")
                if not used_provider:
                    if not provider_configured:
                        update(message="Free mode: creating animated local scenes with narration and subtitles.")
                    make_local_clip(scene, raw, seconds, width, height, i + 1)
                run(["ffmpeg", "-y", "-i", str(raw), "-t", str(seconds),
                     "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
                     "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
                     str(normalized)])
                clips.append(normalized)
                update(progress=8 + int(67 * (i + 1) / count),
                       scene_status={"index": i + 1, "status": "done"})

            update(stage="Narration and subtitles", progress=78,
                   message="Creating free narration and timed subtitles…")
            audio, subtitles = make_narration(scenes, folder, int(duration))
            concat = folder / "concat.txt"
            concat.write_text("".join(f"file '{p.name}'\n" for p in clips), encoding="utf-8")
            silent_video = folder / "joined.mp4"
            run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                 "-t", str(duration), "-c:v", "libx264", "-preset", "ultrafast",
                 "-crf", "23", "-pix_fmt", "yuv420p", str(silent_video)])

            update(stage="Final render", progress=88, message="Burning subtitles and mixing narration…")
            subtitle_filter = f"subtitles='{_escape_filter_path(subtitles)}'"
            output = final_dir / "final.mp4"
            cmd = ["ffmpeg", "-y", "-i", str(silent_video)]
            if audio:
                cmd += ["-i", str(audio)]
            cmd += ["-vf", subtitle_filter, "-t", str(duration), "-c:v", "libx264",
                    "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p"]
            if audio:
                cmd += ["-map", "0:v:0", "-map", "1:a:0", "-af", "apad",
                        "-c:a", "aac", "-b:a", "128k", "-shortest"]
            else:
                cmd += ["-an"]
            cmd += ["-movflags", "+faststart", str(output)]
            run(cmd)

        update(status="done", stage="Done", progress=100,
               message="Your video is ready.", video_url=f"/videos/{job_id}/final.mp4",
               duration=duration, narration=bool(audio))
    except Exception as exc:
        update(status="error", stage="Error", message=str(exc)[:500])
