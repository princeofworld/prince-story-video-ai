import asyncio
import json
import os
import subprocess
import tempfile
import traceback
import uuid
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app.pipeline as pipeline


def probe(path):
    raw = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ], text=True).strip()
    return float(raw)


def assert_hindi(value, label):
    import re
    assert re.search(r"[\u0900-\u097F]", value), f"{label} has no Devanagari: {value!r}"
    assert not re.search(r"[A-Za-z]", value), f"{label} contains Latin letters: {value!r}"


def main():
    stage = "CI setup"
    stage_log = []

    def update(**event):
        nonlocal stage
        stage = str(event.get("stage", stage))
        line = f"[E2E_STAGE] {stage} | {event.get('message', '')} | engine={event.get('engine_mode', pipeline.video_engine_status())}"
        stage_log.append(line)
        print(line, flush=True)

    story = "एक दिन शेरू जंगल में रानी से मिला। दोनों ने मिलकर खोए हुए बच्चे को उसके परिवार तक पहुँचाया।"
    contract = {
        "speaker_lock": {
            "version": 1,
            "speakers": [
                {"id": "narrator", "name": "कथावाचक", "voice": "narrator"},
                {"id": "sheru", "name": "शेरू", "voice": "male"},
                {"id": "rani", "name": "रानी", "voice": "female"},
            ],
        },
        "scenes": [
            {
                "prompt": f"3D animated scene {i + 1}, Sheru and Rani in a forest",
                "narration": "एक दिन शेरू जंगल में गया।",
                "action": "चलना",
                "dialogue": [
                    {"speaker_id": "sheru", "text": "रानी, बच्चे को ढूँढना होगा।"},
                    {"speaker_id": "rani", "text": "हाँ, मैं तुम्हारे साथ हूँ।"},
                ],
            }
            for i in range(6)
        ],
    }

    print("[E2E_STAGE] Story input | Hindi story accepted", flush=True)
    scenes = pipeline._decode_scenes(json.dumps(contract, ensure_ascii=False))
    assert len(scenes) == 6, f"Expected 6 scenes, got {len(scenes)}"
    for i, scene in enumerate(scenes, 1):
        assert_hindi(scene["narration"], f"scene {i} narration")
        for line in scene["dialogue"]:
            assert_hindi(line["text"], f"scene {i} dialogue")
            assert line["voice"] == contract["speaker_lock"]["speakers"][1 if line["speaker_id"] == "sheru" else 2]["voice"]
    assert scenes[0]["dialogue"][0]["speaker_id"] == "sheru"
    assert scenes[0]["dialogue"][1]["speaker_id"] == "rani"
    try:
        bad = json.loads(json.dumps(contract, ensure_ascii=False))
        bad["scenes"][0]["dialogue"][0]["speaker_id"] = "unknown"
        pipeline._decode_scenes(json.dumps(bad, ensure_ascii=False))
        raise AssertionError("Unknown speaker_id was accepted")
    except ValueError as exc:
        assert "speaker-lock" in str(exc)
    try:
        bad = json.loads(json.dumps(contract, ensure_ascii=False))
        bad["scenes"][0]["dialogue"][0]["text"] = "Hello Sheru"
        pipeline._decode_scenes(json.dumps(bad, ensure_ascii=False))
        raise AssertionError("Latin-script dialogue was accepted")
    except ValueError as exc:
        assert "Hindi-only" in str(exc)
    print("[E2E_STAGE] Hindi-only dialogues + speaker-lock | PASS (narrator, Sheru, Rani)", flush=True)

    # Use deterministic offline storyboard + eSpeak fallback; no paid API or internet.
    pipeline._gemini_scenes = lambda _story, _style, _count: scenes
    pipeline._freemodel_scenes = lambda *_args: []
    async def offline_tts(*_args, **_kwargs):
        raise RuntimeError("CI forces offline Hindi eSpeak fallback")
    pipeline._edge_tts = offline_tts

    def fast_scene_clip(scene, path, seconds, width, height, index, force_local_mesh=False):
        # The renderer itself is smoke-tested elsewhere in ci.yml. This test
        # isolates the full 40s audio/subtitle/dual-export assembly path.
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi", "-i",
            f"color=c=0x17304a:s={width}x{height}:r=24:d={seconds}",
            "-an", "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", str(path)
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    pipeline.make_local_clip = fast_scene_clip
    os.environ["VIDEO_ENGINE"] = "local"
    os.environ.pop("VIDEO_API_URL", None)
    os.environ.pop("VIDEO_API_KEY", None)
    with tempfile.TemporaryDirectory(prefix="prince-e2e-") as temp:
        pipeline.WORK = Path(temp) / "outputs"
        pipeline.WORK.mkdir(parents=True, exist_ok=True)
        job = "e2e-" + uuid.uuid4().hex
        stage = "Story input -> storyboard -> Hindi TTS -> FFmpeg dual export"
        result = pipeline.generate_video(
            job, story, "3D", "Both (16:9 + 9:16)", 55, update
        )
        if not isinstance(result, dict) or result.get("status") != "completed":
            raise AssertionError(f"pipeline result={result!r}")
        assert result["duration_seconds"] == 40.0, result
        outputs = result["outputs"]
        for ratio, label in (("16:9", "landscape"), ("9:16", "vertical")):
            item = outputs[ratio]
            path = Path(item["path"])
            assert item["status"] == "ready", f"{ratio} status={item}"
            assert path.is_file() and path.stat().st_size > 1000, f"{ratio} output missing: {path}"
            duration = probe(path)
            assert 1 <= duration <= 40.05, f"{ratio} duration exceeds 40s: {duration}"
            streams = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)
            ], text=True))
            assert any(x.get("codec_type") == "video" for x in streams["streams"]), f"{ratio} has no video"
            assert any(x.get("codec_type") == "audio" for x in streams["streams"]), f"{ratio} has no Hindi voice audio"
            print(f"[E2E_OUTPUT] {label} {ratio} | status=ready | path={path} | duration={duration:.3f}s | audio=present", flush=True)
        assert "CPU MESH + CAMERA" in result["engine_mode"]
        print("[E2E_RESULT] PASS | story input -> Hindi-only speaker-locked dialogue -> narrator/character TTS -> 16:9 + 9:16 MP4 | duration cap=40s", flush=True)

    # Ensure engine selection cannot silently report CPU when Colab is selected.
    os.environ["VIDEO_ENGINE"] = "remote"
    os.environ.pop("VIDEO_API_URL", None)
    os.environ.pop("VIDEO_API_KEY", None)
    label = pipeline.video_engine_status()
    assert "NOT CONNECTED" in label and "stops instead of silently" in label
    print("[E2E_STAGE] Engine mode disclosure | PASS (unconfigured Colab is NOT CONNECTED, no CPU fallback)", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[E2E_FAIL_STAGE] {type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        raise
