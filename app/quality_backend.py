"""Client for an optional remote t2v_metrics quality-scoring worker.

The main CPU app never imports torch or t2v_metrics. Scoring is opt-in and
runs only when a separate worker URL and bearer token are configured.
"""
import base64
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


def evaluate_video(video_path: Path, story: str, endpoint: str = "", token: str = ""):
    endpoint = (endpoint or os.getenv("QUALITY_CHECKER_URL", "")).strip()
    token = (token or os.getenv("QUALITY_CHECKER_KEY", "")).strip()
    if not endpoint or not token:
        raise RuntimeError("Set QUALITY_CHECKER_URL and QUALITY_CHECKER_KEY to enable AI quality scoring.")
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RuntimeError("Final video is missing or empty.")
    max_bytes = max(1, min(150, int(os.getenv("QUALITY_CHECKER_MAX_MB", "100")))) * 1024 * 1024
    if path.stat().st_size > max_bytes:
        raise RuntimeError(f"Video exceeds the quality-check upload limit ({max_bytes // (1024 * 1024)} MB).")
    payload = {
        "prompt": str(story or "")[:12000],
        "video_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
    }
    body = json.dumps(payload).encode("utf-8")
    timeout = max(30, min(1800, int(os.getenv("QUALITY_CHECKER_TIMEOUT", "600"))))
    request = Request(
        endpoint,
        data=body,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    score = float(result["score"])
    if not 0.0 <= score <= 1.0:
        raise RuntimeError("Quality worker returned an invalid VQAScore value.")
    return {
        "status": "ok",
        "model": str(result.get("model", "unknown")),
        "score": score,
        "score_percent": round(score * 100.0, 2),
        "note": "VQAScore is an automated prompt-alignment estimate, not a guarantee of visual quality.",
    }
