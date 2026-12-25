"""Authenticated HTTP worker for optional Matrix-3D panoramic environments.

Run this on a Linux machine with an NVIDIA CUDA GPU and a separately installed
SkyworkAI/Matrix-3D checkout. It intentionally does not install Matrix-3D in
the main Gradio Space (the default CPU deployment cannot run that pipeline).
"""
import base64
import hmac
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="PRINCE Matrix-3D Environment Worker")
_LOCK = threading.Lock()


class GenerateRequest(BaseModel):
    prompt: str = Field(min_length=5, max_length=3000)
    action: str = Field(default="", max_length=500)
    duration: float = Field(default=6, ge=2, le=20)
    aspect_ratio: str = Field(default="16:9", pattern=r"^(16:9|9:16)$")
    style: str = Field(default="3D", max_length=40)


def _root() -> Path:
    root = Path(os.getenv("MATRIX3D_ROOT", "/opt/Matrix-3D")).resolve()
    if not (root / "code" / "panoramic_image_generation.py").is_file():
        raise RuntimeError(
            "Matrix-3D checkout not found. Set MATRIX3D_ROOT to the cloned repository."
        )
    return root


def _run(command, root: Path, timeout: int):
    subprocess.run(
        command,
        cwd=str(root),
        check=True,
        timeout=timeout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "VISIBLE_GPU_NUM": "1"},
    )


@app.get("/health")
def health():
    try:
        import torch
        return {
            "ok": True,
            "cuda": bool(torch.cuda.is_available()),
            "matrix3d_root": str(_root()),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


@app.post("/generate")
def generate(body: GenerateRequest, authorization: str = Header(default="")):
    expected = os.getenv("MATRIX3D_API_KEY", "")
    supplied = authorization.removeprefix("Bearer ").strip()
    if not expected or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Invalid worker token")

    if not _LOCK.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Matrix-3D worker is busy")

    try:
        import torch
        if not torch.cuda.is_available():
            raise HTTPException(status_code=503, detail="Matrix-3D requires an NVIDIA CUDA GPU")

        root = _root()
        timeout = max(600, min(10800, int(os.getenv("MATRIX3D_JOB_TIMEOUT", "5400"))))
        prompt = (
            "Create a coherent, detailed, explorable 360-degree 3D environment. "
            "No text, captions, logos, or UI. Environment style: "
            f"{body.style}. Scene description: {body.prompt}. "
            f"Visible story context: {body.action}"
        )[:3500]

        with tempfile.TemporaryDirectory(prefix="prince-matrix3d-") as temp:
            out = Path(temp) / "world"
            _run(
                [
                    os.getenv("PYTHON", "python"), "code/panoramic_image_generation.py",
                    "--mode=t2p", f"--prompt={prompt}", f"--output_path={out}",
                ],
                root, timeout,
            )
            command = [
                os.getenv("TORCHRUN", "torchrun"), "--nproc_per_node", "1",
                "code/panoramic_image_to_video.py",
                f"--inout_dir={out}", "--resolution=480",
                "--enable_vram_management",
            ]
            if os.getenv("MATRIX3D_USE_5B", "0").lower() in {"1", "true", "yes"}:
                command.append("--use_5b_model")
            _run(command, root, timeout)

            video = out / "pano_video.mp4"
            if not video.is_file() or video.stat().st_size == 0:
                raise RuntimeError("Matrix-3D completed without producing pano_video.mp4")
            encoded = base64.b64encode(video.read_bytes()).decode("ascii")
            return {
                "video_base64": encoded,
                "format": "mp4",
                "kind": "panoramic_environment_video",
            }
    except HTTPException:
        raise
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Matrix-3D job timed out")
    except subprocess.CalledProcessError as exc:
        detail = (exc.stdout or str(exc))[-2500:]
        raise HTTPException(status_code=500, detail=f"Matrix-3D command failed: {detail}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)[:1000])
    finally:
        _LOCK.release()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app, host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "7861")),
    )
