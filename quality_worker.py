"""Optional GPU worker for t2v_metrics video-text VQAScore.

Install t2v-metrics in a separate CUDA-enabled Linux environment. This file
is intentionally excluded from the Hugging Face CPU app's requirements.
"""
import base64
import hmac
import os
import tempfile
import threading
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="PRINCE Video Quality Checker", version="1.0.0")
_MODEL_NAME = os.getenv("QUALITY_MODEL", "qwen3-vl-2b").strip()
_API_KEY = os.getenv("QUALITY_CHECKER_KEY", "").strip()
_MAX_VIDEO_BYTES = max(1, min(150, int(os.getenv("QUALITY_CHECKER_MAX_MB", "100")))) * 1024 * 1024
_SCORER = None
_MODEL_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()


class ScoreRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)
    video_base64: str = Field(min_length=100, max_length=210_000_000)


def _authorize(authorization: str):
    supplied = authorization.removeprefix("Bearer ").strip()
    if not _API_KEY or not hmac.compare_digest(supplied, _API_KEY):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _get_scorer():
    global _SCORER
    with _MODEL_LOCK:
        if _SCORER is not None:
            return _SCORER
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("The quality worker requires a CUDA-enabled GPU.")
        import t2v_metrics
        _SCORER = t2v_metrics.VQAScore(model=_MODEL_NAME)
        return _SCORER


@app.get("/health")
def health():
    return {"ok": True, "model": _MODEL_NAME, "cuda_required": True}


@app.post("/score")
def score_video(payload: ScoreRequest, authorization: str = Header(default="")):
    _authorize(authorization)
    if not _JOB_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Quality worker is busy; retry later.")
    try:
        try:
            video_bytes = base64.b64decode(payload.video_base64, validate=True)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid base64 video payload.")
        if not video_bytes or len(video_bytes) > _MAX_VIDEO_BYTES:
            raise HTTPException(status_code=413, detail="Video is empty or exceeds the configured size limit.")
        with tempfile.TemporaryDirectory(prefix="prince-quality-") as temp_dir:
            video_path = Path(temp_dir) / "input.mp4"
            video_path.write_bytes(video_bytes)
            scorer = _get_scorer()
            scores = scorer(images=[str(video_path)], texts=[payload.prompt], fps=2.0)
            score = float(scores.reshape(-1)[0].item() if hasattr(scores, "reshape") else scores[0])
            if not 0.0 <= score <= 1.0:
                raise RuntimeError("VQAScore returned a value outside the expected probability range.")
            return {
                "score": score,
                "model": _MODEL_NAME,
                "metric": "VQAScore",
                "note": "Automated prompt-alignment estimate; not a guarantee of visual quality.",
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Scoring failed: {str(exc)[:300]}")
    finally:
        _JOB_LOCK.release()
