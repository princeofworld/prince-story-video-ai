"""Client for the optional remote Matrix-3D panoramic environment worker."""
import base64
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


def generate_scene_video(scene, output_path: Path, seconds: float, ratio: str, style: str):
    endpoint = os.getenv("MATRIX3D_API_URL", "").strip()
    token = os.getenv("MATRIX3D_API_KEY", "").strip()
    if not endpoint or not token:
        raise RuntimeError(
            "Matrix-3D mode needs MATRIX3D_API_URL and MATRIX3D_API_KEY. "
            "The default CPU Space cannot run Matrix-3D locally."
        )

    payload = {
        "prompt": str(scene.get("prompt", ""))[:2500],
        "action": str(scene.get("action", ""))[:400],
        "duration": float(seconds),
        "aspect_ratio": ratio,
        "style": style,
    }
    timeout = max(600, min(10800, int(os.getenv("MATRIX3D_API_TIMEOUT", "5400"))))
    request = Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))

    encoded = data.get("video_base64")
    if not encoded:
        raise RuntimeError("Matrix-3D worker returned no panoramic video.")
    output_path.write_bytes(base64.b64decode(encoded, validate=True))
    return output_path.exists() and output_path.stat().st_size > 0
