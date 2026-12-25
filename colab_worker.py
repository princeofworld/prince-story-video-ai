"""Authenticated HTTP worker for PRINCE STORY VIDEO AI's temporary Colab GPU runtime."""
import base64
import os
import secrets
import tempfile
import threading
from pathlib import Path

import torch
from diffusers import CogVideoXPipeline
from diffusers.utils import export_to_video
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

API_TOKEN = os.environ.get("VIDEO_API_KEY", "").strip()
MODEL_ID = os.environ.get("COGVIDEOX_MODEL", "THUDM/CogVideoX-2b").strip()
STEPS = max(10, min(30, int(os.environ.get("COGVIDEOX_STEPS", "20"))))
FRAMES = max(17, min(49, int(os.environ.get("COGVIDEOX_FRAMES", "49"))))
_PIPE = None
_LOCK = threading.Lock()
app = FastAPI(title="PRINCE Colab GPU Video Worker")


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=4, max_length=3000)
    action: str = Field(default="", max_length=500)
    duration: float = Field(default=6.0, ge=1, le=12)
    aspect_ratio: str = Field(default="16:9")
    style: str = Field(default="3D", max_length=40)
    mode: str = Field(default="text-to-video")


def get_pipeline():
    global _PIPE
    with _LOCK:
        if _PIPE is None:
            if not torch.cuda.is_available():
                raise RuntimeError("No CUDA GPU is attached to this Colab runtime.")
            pipe = CogVideoXPipeline.from_pretrained(MODEL_ID, torch_dtype=torch.float16)
            pipe.enable_sequential_cpu_offload()
            pipe.vae.enable_slicing()
            pipe.vae.enable_tiling()
            _PIPE = pipe
        return _PIPE


@app.get("/health")
def health():
    return {"ok": True, "cuda": torch.cuda.is_available(), "model": MODEL_ID}


@app.post("/generate")
def generate(body: GenerateRequest, authorization: str = Header(default="")):
    if not API_TOKEN:
        raise HTTPException(503, "Worker token is not configured.")
    if not secrets.compare_digest(authorization, "Bearer " + API_TOKEN):
        raise HTTPException(401, "Unauthorized.")
    if not torch.cuda.is_available():
        raise HTTPException(503, "Colab GPU runtime is not available.")
    prompt = (
        "High-quality cinematic 3D animated family-film video, fluid visible body motion, "
        "coherent character design, detailed environment, cinematic lighting. "
        f"Action: {body.action}. Scene: {body.prompt}. No text, subtitles or logos."
    )
    generator = torch.Generator(device="cuda").manual_seed(
        int(os.environ.get("COGVIDEOX_SEED", "1234"))
    )
    try:
        pipe = get_pipeline()
        result = pipe(
            prompt=prompt,
            num_videos_per_prompt=1,
            num_inference_steps=STEPS,
            num_frames=FRAMES,
            guidance_scale=6.0,
            generator=generator,
        )
        with tempfile.TemporaryDirectory(prefix="prince-colab-") as temp:
            video_path = Path(temp) / "scene.mp4"
            export_to_video(result.frames[0], str(video_path), fps=8)
            encoded = base64.b64encode(video_path.read_bytes()).decode("ascii")
        return {"video_base64": encoded, "model": MODEL_ID}
    except Exception as exc:
        raise HTTPException(500, "Generation failed: " + str(exc)[:300])
