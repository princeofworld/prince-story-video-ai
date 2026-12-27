"""Optional open-source voice, caption and Hyperframes renderer pipeline.

The existing provider/CPU renderer remains available. Set VIDEO_PIPELINE=opensource
(or choose a preset in the UI) to use this pipeline. Models are lazy-downloaded
into persistent storage and all heavy inference is CPU/int8 with conservative threads.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Callable

from app.pipeline import WORK, run, make_narration

PRESETS_DIR = Path(__file__).resolve().parent.parent / "presets"
MODEL_ROOT = Path(os.getenv("PRINCE_MODEL_DIR", "/data/models" if Path("/data").exists() else str(WORK / "models")))
PIPER_DIR = MODEL_ROOT / "piper"
WHISPER_DIR = MODEL_ROOT / "whisper"


def _which(name: str) -> str | None:
    return shutil.which(name)


def _run(cmd: list[str], *, timeout: int = 900, cwd: Path | None = None) -> None:
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True, timeout=timeout, cwd=str(cwd) if cwd else None)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required tool '{cmd[0]}' is not installed. Rebuild the Docker image.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{cmd[0]} timed out after {timeout}s; try a shorter story or smaller model.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc))[-1200:]
        raise RuntimeError(f"{cmd[0]} failed: {detail}") from exc


def load_preset(name: str) -> dict:
    safe = re.sub(r"[^a-z0-9_-]", "", str(name or "story-mode").lower().replace(" ", "-"))
    path = PRESETS_DIR / f"{safe}.json"
    if not path.is_file():
        path = PRESETS_DIR / "story-mode.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _load_piper_voice():
    voice_name = os.getenv("PIPER_VOICE", "hi_IN-rohan-medium")
    PIPER_DIR.mkdir(parents=True, exist_ok=True)
    model = PIPER_DIR / f"{voice_name}.onnx"
    config = PIPER_DIR / f"{voice_name}.onnx.json"
    if not model.exists() or not config.exists():
        _run(["python", "-m", "piper_tts.download_voices", "--data-dir", str(PIPER_DIR), voice_name], timeout=600)
    if not model.exists() or not config.exists():
        raise RuntimeError(f"Piper voice '{voice_name}' was not downloaded. Set PIPER_VOICE to a supported voice.")
    card = PIPER_DIR / f"{voice_name}.MODEL_CARD"
    if not card.exists():
        try:
            from urllib.request import urlopen
            parts = voice_name.split("-")
            language, speaker, quality = parts[0], parts[1], parts[2]
            family = language.split("_")[0]
            card_url = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/{family}/{language}/{speaker}/{quality}/MODEL_CARD"
            with urlopen(card_url, timeout=20) as response:
                card.write_bytes(response.read())
        except Exception:
            pass
    try:
        from piper_tts import PiperVoice
    except Exception as exc:
        raise RuntimeError("Piper is not installed. Check the pinned piper-tts dependency.") from exc
    return PiperVoice.load(str(model)), voice_name


def _synthesize_piper(text: str, target: Path) -> str:
    voice, voice_name = _load_piper_voice()
    with wave.open(str(target), "wb") as wav_file:
        voice.synthesize_wav(text, wav_file)
    return f"Piper TTS ({voice_name})"


def _synthesize_story_audio(scenes: list[dict], story: str, work: Path) -> str:
    """Interleave Piper narration and the app's existing speaker-locked dialogue."""
    piper_voice, voice_name = _load_piper_voice()
    chunks: list[Path] = []
    speaker_voice: dict[str, str] = {}
    has_dialogue = False
    scene_count = max(1, len(scenes))

    for index, scene in enumerate(scenes, 1):
        narration = str(scene.get("narration") or "").strip()
        if narration:
            piper_chunk = work / f"piper-scene-{index:02d}.wav"
            with wave.open(str(piper_chunk), "wb") as wav_file:
                piper_voice.synthesize_wav(narration, wav_file)
            chunks.append(piper_chunk)

        raw_dialogue = scene.get("dialogue", [])
        if not isinstance(raw_dialogue, list):
            continue
        dialogue_lines = []
        for raw_line in raw_dialogue:
            if not isinstance(raw_line, dict) or not str(raw_line.get("text", "")).strip():
                continue
            line = dict(raw_line)
            speaker_id = str(line.get("speaker_id", line.get("speaker", "Character"))).strip() or "Character"
            requested = str(line.get("voice", "")).lower()
            if speaker_id not in speaker_voice:
                if requested in {"male", "female"}:
                    speaker_voice[speaker_id] = requested
                else:
                    speaker_voice[speaker_id] = "female" if len(speaker_voice) % 2 == 0 else "male"
            line["voice"] = speaker_voice[speaker_id]
            dialogue_lines.append(line)

        if dialogue_lines:
            has_dialogue = True
            dialogue_dir = work / f"dialogue-scene-{index:02d}"
            dialogue_dir.mkdir(parents=True, exist_ok=True)
            dialogue_audio, _unused_srt = make_narration(
                [{"narration": "", "dialogue": dialogue_lines}],
                dialogue_dir,
                40.0 / scene_count,
            )
            if dialogue_audio and dialogue_audio.is_file() and dialogue_audio.stat().st_size:
                chunks.append(dialogue_audio)

    if not chunks:
        fallback = work / "piper-story-fallback.wav"
        with wave.open(str(fallback), "wb") as wav_file:
            piper_voice.synthesize_wav(story[:12000], wav_file)
        chunks.insert(0, fallback)

    normalized: list[Path] = []
    for index, chunk in enumerate(chunks, 1):
        target = work / f"audio-chunk-{index:03d}.wav"
        _run(["ffmpeg", "-y", "-i", str(chunk.resolve()), "-ar", "24000", "-ac", "1",
              "-c:a", "pcm_s16le", str(target.resolve())], timeout=180)
        normalized.append(target)

    concat = work / "voice-concat.txt"
    concat.write_text("".join(f"file '{p.name}'\n" for p in normalized), encoding="utf-8")
    voice_output = work / "voice.wav"
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat.name,
          "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(voice_output.resolve())],
         timeout=600, cwd=work)
    return f"Piper TTS ({voice_name}) + speaker-locked dialogue" if has_dialogue else f"Piper TTS ({voice_name})"

def _trim_silence(source: Path, target: Path) -> str:
    auto_editor = _which("auto-editor")
    if auto_editor:
        # Keep the command deterministic and conservative: remove only long low-energy gaps.
        try:
            _run([auto_editor, str(source), "--edit", "audio:threshold=4%", "--margin", "0.12sec",
                  "--export", "audio", "--output", str(target)], timeout=600)
            if target.is_file() and target.stat().st_size > 1000:
                return "Auto-Editor"
        except RuntimeError as exc:
            shutil.copy2(source, target)
            return f"Auto-Editor failed; original narration retained ({str(exc)[:180]})"
    shutil.copy2(source, target)
    return "Auto-Editor unavailable; original narration retained"


def _transcribe(audio: Path, work: Path, fallback_text: str = "") -> tuple[Path, Path, str]:
    srt = work / "captions.srt"
    words_json = work / "words.json"
    try:
        from faster_whisper import WhisperModel
        model_name = os.getenv("WHISPER_MODEL", "tiny")
        WHISPER_DIR.mkdir(parents=True, exist_ok=True)
        model = WhisperModel(model_name, device="cpu", compute_type="int8",
                             cpu_threads=max(1, min(2, int(os.getenv("WHISPER_CPU_THREADS", "2")))),
                             download_root=str(WHISPER_DIR))
        segments, _info = model.transcribe(str(audio), beam_size=1, word_timestamps=True,
                                           vad_filter=True, vad_parameters={"min_silence_duration_ms": 350})
        srt_rows, word_rows = [], []
        for index, segment in enumerate(segments, 1):
            text = (segment.text or "").strip()
            if not text:
                continue
            def stamp(value: float) -> str:
                ms = max(0, int(value * 1000))
                h, rem = divmod(ms, 3_600_000)
                m, rem = divmod(rem, 60_000)
                sec, milli = divmod(rem, 1000)
                return f"{h:02d}:{m:02d}:{sec:02d},{milli:03d}"
            srt_rows.append(f"{len(srt_rows)+1}\n{stamp(segment.start)} --> {stamp(segment.end)}\n{text}\n")
            for word in (segment.words or []):
                word_rows.append({"word": word.word, "start": round(word.start, 3),
                                  "end": round(word.end, 3), "probability": word.probability})
        srt.write_text("\n".join(srt_rows), encoding="utf-8")
        words_json.write_text(json.dumps(word_rows, ensure_ascii=False, indent=2), encoding="utf-8")
        return srt, words_json, f"faster-whisper:{model_name}/int8"
    except Exception as exc:
        # Captions remain available even if model download/inference is unavailable.
        duration = 40.0
        try:
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                    "-of", "default=noprint_wrappers=1:nokey=1", str(audio)],
                                   check=True, capture_output=True, text=True, timeout=20)
            duration = max(1.0, float(probe.stdout.strip()))
        except Exception:
            pass
        fallback = (fallback_text or "Narration").strip()[:500]
        srt.write_text(f"1\n00:00:00,000 --> 00:00:{int(duration):02d},000\n{fallback}\n", encoding="utf-8")
        words_json.write_text("[]", encoding="utf-8")
        return srt, words_json, f"Whisper unavailable; basic caption fallback used ({str(exc)[:160]})"


def _gsap_source() -> str:
    candidates = [
        Path(__file__).resolve().parent.parent / "node_modules/gsap/dist/gsap.min.js",
        Path("/app/node_modules/gsap/dist/gsap.min.js"),
    ]
    for path in candidates:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise RuntimeError("GSAP bundle missing. Run npm ci and rebuild the Docker image.")


def _scene_html(scene: dict, index: int, seconds: float, preset: dict, gsap: str, folder: Path) -> Path:
    scene_id = f"prince-scene-{index:02d}"
    layout = str(preset.get("layout", "cinematic-wide"))
    caption_style = preset.get("caption", {}) if isinstance(preset.get("caption"), dict) else {}
    caption_size = max(22, min(56, int(caption_style.get("size", 38))))
    caption_background = {"dark-translucent": "#071326dd", "gold-dark": "#241b10e8", "high-contrast": "#000000e8"}.get(str(caption_style.get("background", "dark-translucent")), "#071326dd")
    caption_font = "DejaVu Sans" if caption_style.get("font") == "DejaVu Sans" else "Arial"
    caption_position = str(caption_style.get("position", "lower-third"))
    panel_bottom = "24%" if caption_position == "center-lower" else "11%"
    caption_shadow = "0 2px 5px #000, 0 0 2px #000" if caption_style.get("outline", True) else "none"
    motion = str(preset.get("motion", "cinematic"))
    motion_start = {"slow-zoom": "scale:0.88,rotation:-4,x:45", "punchy": "scale:0.52,rotation:-14,x:130", "cinematic": "scale:0.72,rotation:-10,x:90"}.get(motion, "scale:0.72,rotation:-10,x:90")
    motion_end = {"slow-zoom": "scale:1.12,rotation:2,x:-20", "punchy": "scale:1.18,rotation:8,x:-40", "cinematic": "scale:1.08,rotation:8,x:-25"}.get(motion, "scale:1.08,rotation:8,x:-25")
    ease = "back.out(1.4)" if motion == "punchy" else ("sine.inOut" if motion == "slow-zoom" else "power2.inOut")
    width, height = (1280, 720)  # output ratio is selected separately; presets only alter layout styling
    title = str(scene.get("title") or f"Scene {index}").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    narration = str(scene.get("narration") or scene.get("action") or scene.get("prompt") or "")
    caption = narration[:180].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    motion = preset.get("motion", "cinematic")
    html_doc = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>
*{{box-sizing:border-box}} html,body{{margin:0;width:100%;height:100%;overflow:hidden;background:#070d1c;color:#fff;font-family:{caption_font},sans-serif}}
#frame{{position:relative;width:100vw;height:100vh;overflow:hidden;background:radial-gradient(circle at 72% 22%,#355b86,#14243c 48%,#070d1c)}}
#orb{{position:absolute;width:54vw;height:54vw;max-height:75vh;max-width:75vh;border-radius:50%;right:-8%;top:4%;background:radial-gradient(circle at 32% 28%,#e7c58d,#9b6d55 42%,#253c60 72%);filter:drop-shadow(0 24px 40px #0008)}}
#panel{{position:absolute;left:7%;right:7%;bottom:{panel_bottom};padding:4.5% 5%;border:1px solid #ffffff40;border-radius:26px;background:linear-gradient(120deg,{caption_background},#142e4cbb);backdrop-filter:blur(8px)}}
#title{{font-size:clamp(28px,5vw,76px);font-weight:800;line-height:1.05;margin-bottom:18px;text-shadow:0 4px 24px #0009}}
#caption{{font-size:clamp(18px,2.4vw,{caption_size}px);line-height:1.28;color:#f5e8d0;text-shadow:{caption_shadow}}}
#brand{{position:absolute;top:4%;left:5%;font-size:clamp(14px,1.5vw,24px);letter-spacing:.16em;color:#d8eaff;font-weight:700}}
#frame[data-layout="devotional-vertical"] #panel{{border-color:#d8ad63;background:linear-gradient(120deg,#241b10e8,#49351fdd)}}
#frame[data-layout="fact-reel"] #title{{text-transform:uppercase;letter-spacing:.025em}}
</style></head><body><div id="frame" data-composition-id="{scene_id}" data-start="0" data-duration="{seconds:.3f}" data-width="{width}" data-height="{height}" data-layout="{layout}">
<div id="orb"></div><div id="brand">PRINCE · @princeurfsmart</div>
<div id="panel"><div id="title">{title}</div><div id="caption">{caption}</div></div></div>
<script>{gsap}</script><script>
window.__timelines = window.__timelines || {{}};
const tl = gsap.timeline({{paused:true}});
tl.fromTo("#orb", {{{motion_start},opacity:0.35}}, {{{motion_end},opacity:1,duration:{seconds:.3f},ease:"{ease}"}}, 0);
tl.fromTo("#panel", {{y:110,opacity:0}}, {{y:0,opacity:1,duration:0.8,ease:"power3.out"}}, 0.25);
tl.fromTo("#title", {{y:30,opacity:0}}, {{y:0,opacity:1,duration:0.65,ease:"power2.out"}}, 0.5);
tl.fromTo("#caption", {{y:20,opacity:0}}, {{y:0,opacity:1,duration:0.55,ease:"power2.out"}}, 0.9);
window.__timelines["{scene_id}"] = tl;
</script></body></html>"""
    path = folder / f"scene-{index:02d}.html"
    path.write_text(html_doc, encoding="utf-8")
    return path


def render_open_pipeline(job_id: str, story: str, scenes: list[dict], ratio: str,
                         duration: float, update: Callable[..., None] | None = None,
                         preset_name: str = "story-mode") -> dict:
    """Build Piper voice -> Auto-Editor -> Whisper -> Hyperframes -> FFmpeg outputs."""
    final_dir = WORK / job_id
    final_dir.mkdir(parents=True, exist_ok=True)
    preset = load_preset(preset_name)
    work = final_dir / "opensource-work"
    work.mkdir(parents=True, exist_ok=True)
    notify = update or (lambda **_: None)
    try:
        notify(stage="Voiceover", progress=12, message="Generating Piper narration and speaker-locked dialogue…")
        narration = " ".join(str(s.get("narration") or "") for s in scenes).strip() or story
        voice = work / "voice.wav"
        voice_engine = _synthesize_story_audio(scenes, story, work)
        clean = work / "voice_clean.wav"
        trim_engine = _trim_silence(voice, clean)

        notify(stage="Captions", progress=28, message="Transcribing narration and building SRT + word timestamps…")
        fallback_speech = [narration]
        for scene in scenes:
            for line in scene.get("dialogue", []) if isinstance(scene.get("dialogue", []), list) else []:
                if isinstance(line, dict) and str(line.get("text", "")).strip():
                    fallback_speech.append(str(line["text"]).strip())
        srt, words_json, whisper_engine = _transcribe(clean, work, " ".join(fallback_speech).strip())

        notify(stage="Hyperframes", progress=42, message="Rendering animated scene MP4s with HTML/CSS + GSAP…")
        gsap = _gsap_source()
        cli = _which("hyperframes") or str(Path(__file__).resolve().parent.parent / "node_modules/.bin/hyperframes")
        if not Path(cli).exists() and not _which("hyperframes"):
            raise RuntimeError("Hyperframes CLI missing. Install package.json dependencies and rebuild.")
        cache_dir = os.getenv("HYPERFRAMES_CACHE_DIR", "/data/.cache/hyperframes")
        os.environ["HYPERFRAMES_CACHE_DIR"] = cache_dir
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        _run([cli, "browser", "ensure"], timeout=600)
        scene_clips = []
        count = max(1, len(scenes))
        for index, scene in enumerate(scenes, 1):
            seconds = duration / count
            html_path = _scene_html(scene, index, seconds, preset, gsap, work)
            clip = work / f"animated-scene-{index:02d}.mp4"
            _run([cli, "render", "--composition", html_path.name, "--output", str(clip.resolve()), "--workers", "1"], timeout=900, cwd=work)
            if not clip.is_file() or clip.stat().st_size < 1000:
                raise RuntimeError(f"Hyperframes did not produce scene {index} MP4.")
            scene_clips.append(clip)
            notify(stage=f"Hyperframes scene {index}/{count}", progress=42 + int(34*index/count),
                   message=f"Rendered animated scene {index} of {count}.")

        concat = work / "concat.txt"
        concat.write_text("".join(f"file '{p.name}'\n" for p in scene_clips), encoding="utf-8")
        silent = work / "scenes-joined.mp4"
        _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
              "-t", str(duration), "-vf",
              "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
              "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
              "-pix_fmt", "yuv420p", str(silent)], timeout=900)

        notify(stage="Final assembly", progress=82, message="Muxing voice, optional BGM and captions…")
        bgm = os.getenv("PRINCE_BGM_PATH", "").strip()
        burn = os.getenv("CAPTIONS_MODE", "burn").lower() != "soft"
        output = final_dir / "final.mp4"
        cmd = ["ffmpeg", "-y", "-i", str(silent), "-i", str(clean)]
        has_bgm = bool(bgm and Path(bgm).is_file())
        subtitle_index = 3 if has_bgm else 2
        if has_bgm:
            cmd += ["-stream_loop", "-1", "-i", bgm]
        if not burn:
            cmd += ["-i", str(srt)]
        cmd += ["-t", str(duration), "-map", "0:v:0"]
        if has_bgm:
            cmd += ["-filter_complex", "[1:a]volume=1.0[voice];[2:a]volume=0.12[bgm];[voice][bgm]amix=inputs=2:duration=first[aout]",
                    "-map", "[aout]"]
        else:
            cmd += ["-map", "1:a:0"]
        scale_filter = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p"
        if burn:
            escaped = str(srt.resolve()).replace("\\\\", "\\\\\\\\").replace(":", "\\\\:")
            cmd += ["-vf", f"subtitles='{escaped}',{scale_filter}"]
        else:
            cmd += ["-vf", scale_filter, "-map", f"{subtitle_index}:0", "-c:s", "mov_text"]
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(output)]
        _run(cmd, timeout=900)

        both = str(ratio).lower().startswith("both")
        if both or ratio == "9:16":
            vertical = final_dir / "final-9x16.mp4"
            _run(["ffmpeg", "-y", "-i", str(output), "-vf",
                  "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=24,format=yuv420p",
                  "-map", "0:v:0", "-map", "0:a:0", "-map", "0:s?",
                  "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-c:a", "aac",
                  "-c:s", "mov_text", "-b:a", "128k", "-movflags", "+faststart", str(vertical)], timeout=600)
        if not burn:
            # Sidecar SRT is retained for players that support soft subtitles.
            pass
        (final_dir / "pipeline-manifest.json").write_text(json.dumps({
            "renderer": "Hyperframes + GSAP", "voiceover": voice_engine, "voice_model": os.getenv("PIPER_VOICE", "hi_IN-rohan-medium"), "voice_model_card": str(PIPER_DIR / (os.getenv("PIPER_VOICE", "hi_IN-rohan-medium") + ".MODEL_CARD")) if (PIPER_DIR / (os.getenv("PIPER_VOICE", "hi_IN-rohan-medium") + ".MODEL_CARD")).is_file() else None, "voice_license_notice": "Review the downloaded MODEL_CARD; the default hi_IN-rohan-medium voice uses the IIT Madras IndicTTS license and has redistribution conditions.", "silence_trim": trim_engine,
            "transcription": whisper_engine, "preset": preset_name, "captions": str(srt),
            "word_timestamps": str(words_json), "duration_seconds": duration,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        notify(stage="Done", progress=100, message="Open-source pipeline complete: voice.wav, voice_clean.wav, captions.srt, words.json and MP4 exports.")
        return {"status": "completed", "outputs": {
            "16:9": {"path": str(output), "status": "ready"},
            "9:16": {"path": str(final_dir / "final-9x16.mp4") if (final_dir / "final-9x16.mp4").exists() else None,
                     "status": "ready" if (final_dir / "final-9x16.mp4").exists() else "not_requested"}},
            "engine_mode": f"🟢 Open-source CPU pipeline · {voice_engine} · {trim_engine} · {whisper_engine} · Hyperframes"}
    except Exception:
        raise
