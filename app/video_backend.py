"""Optional local CogVideoX text-to-video backend.

This module is imported only when VIDEO_ENGINE=cogvideox is selected. It
requires a CUDA GPU and the packages in requirements-gpu.txt. CPU Basic Spaces
continue to use the existing lightweight renderer without importing torch.
"""
import os
import threading
from pathlib import Path

_PIPELINE = None
_LOCK = threading.Lock()


def _get_pipeline():
    global _PIPELINE
    with _LOCK:
        if _PIPELINE is not None:
            return _PIPELINE

        import torch
        from diffusers import CogVideoXPipeline

        if not torch.cuda.is_available():
            raise RuntimeError(
                "CogVideoX needs a CUDA GPU. This Space is currently running "
                "without CUDA; select the local fallback or attach GPU hardware."
            )

        model_id = os.getenv("COGVIDEOX_MODEL", "THUDM/CogVideoX-2b").strip()
        dtype = torch.float16
        pipe = CogVideoXPipeline.from_pretrained(model_id, torch_dtype=dtype)
        pipe.enable_sequential_cpu_offload()
        pipe.vae.enable_slicing()
        pipe.vae.enable_tiling()
        _PIPELINE = pipe
        return _PIPELINE


def generate_scene_video(scene, output_path: Path, seconds: float, width: int, height: int, index: int):
    """Generate one scene clip and normalize it to the app's requested frame size."""
    import torch
    from diffusers.utils import export_to_video

    pipe = _get_pipeline()
    profile = scene.get("character_profile") or {}
    outfit = profile.get("outfit", (48, 91, 153))
    character = os.getenv("COGVIDEOX_CHARACTER", "one consistent young adult animated protagonist with short dark hair, warm medium-brown skin, expressive brown eyes, and a blue jacket").strip()
    prompt = (
        "High quality cinematic 3D animated family-film scene, coherent character "
        "design, expressive natural body movement, detailed environment, smooth "
        "motion, cinematic lighting. Keep the same protagonist throughout the story. "
        f"Use this exact recurring protagonist design in every scene: {character}. "
        f"Character clothing main color RGB {tuple(outfit)}. "
        f"Visible action: {scene.get('action', '')}. "
        f"Scene: {scene.get('prompt', '')}. "
        "No text, no subtitles, no logos."
    )
    negative = (
        "low quality, blurry, flicker, distorted face, extra limbs, duplicate "
        "characters, text, watermark, frozen pose, slideshow"
    )
    steps = max(10, min(50, int(os.getenv("COGVIDEOX_STEPS", "30"))))
    frames = max(17, min(49, int(os.getenv("COGVIDEOX_FRAMES", "49"))))
    # Reuse one seed across scenes to reduce visual identity drift.
    seed = int(os.getenv("COGVIDEOX_SEED", "1234"))
    generator = torch.Generator(device="cuda").manual_seed(seed)

    result = pipe(
        prompt=prompt,
        negative_prompt=negative,
        num_videos_per_prompt=1,
        num_inference_steps=steps,
        num_frames=frames,
        guidance_scale=float(os.getenv("COGVIDEOX_GUIDANCE", "6")),
        generator=generator,
    )
    frames_out = result.frames[0]
    raw_path = Path(output_path).with_suffix(".cogvideo.mp4")
    fps = max(8, min(12, int(os.getenv("COGVIDEOX_FPS", "8"))))
    export_to_video(frames_out, str(raw_path), fps=fps)

    # FFmpeg is already installed by this repository's runtime image.
    import subprocess
    subprocess.run(
        [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(raw_path), "-t", str(seconds),
            "-vf",
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
            str(output_path),
        ],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    raw_path.unlink(missing_ok=True)
    return output_path.exists() and output_path.stat().st_size > 0
