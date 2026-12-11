import asyncio
import base64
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
    raw = str(raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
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
    return [{"prompt": str(x.get("prompt", "")).strip()[:1200],
             "narration": str(x.get("narration", "")).strip()[:700]}
            for x in items if isinstance(x, dict) and str(x.get("prompt", "")).strip()]


def _gemini_scenes(story: str, style: str, count: int):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return []
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/" + quote(model, safe="") + ":generateContent?key=" + quote(key, safe="")
    prompt = (f"Create exactly {count} sequential scenes for a {style} video. Return only JSON "
              '{"scenes":[{"prompt":"visual description","narration":"spoken narration"}]}. '
              "Keep character continuity. Narrate naturally in the story's language; use natural Hindi "
              "in Devanagari for Hindi speech and natural Indian English for Latin-script Hinglish. "
              "Use short, speakable sentences. STORY:\n" + story)
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6}}
    req = Request(endpoint, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=45) as response:
        data = json.loads(response.read().decode())
    return _decode_scenes(data["candidates"][0]["content"]["parts"][0]["text"])


def _freemodel_scenes(story: str, style: str, count: int):
    key = os.getenv("FREEMODEL_API_KEY", "").strip()
    if not key:
        return []
    base = os.getenv("FREEMODEL_BASE_URL", "https://freemodel.in/v1").strip().rstrip("/")
    model = os.getenv("FREEMODEL_MODEL", "deepseek-v4.1-flash-1017").strip()
    prompt = (f"Create exactly {count} sequential scenes for a {style} video. Return only JSON "
              '{"scenes":[{"prompt":"visual description","narration":"spoken narration"}]}. '
              "Keep continuity; use short, speakable narration in the story's language.\nSTORY:\n" + story)
    body = {"model": model, "messages": [
        {"role": "system", "content": "Create coherent video storyboards. Output valid JSON only."},
        {"role": "user", "content": prompt}], "temperature": 0.6}
    req = Request(base + "/chat/completions", data=json.dumps(body).encode(),
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=60) as response:
        data = json.loads(response.read().decode())
    return _decode_scenes(data["choices"][0]["message"]["content"])


def split_story(story: str, style: str):
    count = max(6, min(8, round(len(story.split()) / 28) or 6))
    scenes = []
    for provider in (_gemini_scenes, _freemodel_scenes):
        try:
            scenes = provider(story, style, count)
        except Exception:
            scenes = []
        if scenes:
            break
    if not scenes:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", story.strip()) if s.strip()] or [story.strip()]
        scenes = []
        for i in range(count):
            a = math.floor(i * len(sentences) / count)
            b = max(a + 1, math.floor((i + 1) * len(sentences) / count))
            narration = " ".join(sentences[a:b])
            scenes.append({"prompt": f"{style} cinematic scene illustrating: {narration[:900]}",
                           "narration": narration[:700]})
    scenes = scenes[:8]
    while len(scenes) < 6:
        scenes.append({"prompt": f"{style} visual continuation, consistent characters and setting.", "narration": ""})
    return scenes


def _escape_filter_path(path: Path):
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _image_from_gemini(scene, output: Path):
    # Opt-in only: image generation is attempted only when a dedicated model is configured.
    key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_IMAGE_MODEL", "").strip()
    if not key or not model:
        return False
    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/" + quote(model, safe="") + ":generateContent?key=" + quote(key, safe="")
    prompt = ("Create one polished 3D animated-film still, widescreen composition, no words, no letters, "
              "no captions. Strong depth, physically shaded materials, cinematic lighting. Scene: " + scene["prompt"])
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]}}
    req = Request(endpoint, data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=90) as response:
        data = json.loads(response.read().decode())
    for part in data.get("candidates", [{}])[0].get("content", {}).get("parts", []):
        inline = part.get("inlineData") or part.get("inline_data")
        if inline and inline.get("data"):
            output.write_bytes(base64.b64decode(inline["data"]))
            return output.is_file() and output.stat().st_size > 1000
    return False


def _image_from_freemodel(scene, output: Path):
    # FreeModel image generation is used only when its image model is explicitly configured.
    key = os.getenv("FREEMODEL_API_KEY", "").strip()
    model = os.getenv("FREEMODEL_IMAGE_MODEL", "").strip()
    if not key or not model:
        return False
    base = os.getenv("FREEMODEL_BASE_URL", "https://freemodel.in/v1").strip().rstrip("/")
    body = {"model": model, "prompt": ("3D animated-film still, cinematic depth, detailed lighting, "
            "no text or captions. " + scene["prompt"]), "size": "1024x1024", "response_format": "b64_json"}
    req = Request(base + "/images/generations", data=json.dumps(body).encode(),
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=90) as response:
        data = json.loads(response.read().decode())
    item = (data.get("data") or [{}])[0]
    if item.get("b64_json"):
        output.write_bytes(base64.b64decode(item["b64_json"]))
    elif item.get("url"):
        with urlopen(item["url"], timeout=60) as response:
            output.write_bytes(response.read())
    return output.is_file() and output.stat().st_size > 1000


def make_3d_scene_image(scene, path: Path, width: int, height: int, index: int):
    """Create a true image frame locally with shaded depth; never a text-prompt card."""
    try:
        if _image_from_gemini(scene, path):
            return
    except Exception:
        pass
    try:
        if _image_from_freemodel(scene, path):
            return
    except Exception:
        pass

    from PIL import Image, ImageDraw, ImageFilter
    import hashlib
    seed = int(hashlib.sha256((scene.get("prompt", "") + str(index)).encode()).hexdigest()[:8], 16)
    horizon = int(height * (0.58 + (seed % 9) / 100))
    img = Image.new("RGB", (width, height), (16, 28, 52))
    px = img.load()
    for y in range(height):
        t = y / max(1, height - 1)
        if t < horizon / height:
            c = (int(20 + 30*t), int(42 + 54*t), int(82 + 80*t))
        else:
            c = (int(19 - 7*t), int(46 - 12*t), int(48 - 10*t))
        for x in range(width):
            px[x, y] = c
    d = ImageDraw.Draw(img, "RGBA")
    # Atmospheric sun and distant layered mountain geometry.
    sx = int(width * (0.68 if seed & 1 else 0.30))
    sy = int(height * 0.24)
    for r, alpha in [(int(height*.18), 18), (int(height*.12), 28), (int(height*.07), 50)]:
        d.ellipse((sx-r, sy-r, sx+r, sy+r), fill=(255, 190, 116, alpha))
    d.ellipse((sx-height*.045, sy-height*.045, sx+height*.045, sy+height*.045), fill=(255, 218, 160, 245))
    d.polygon([(0,horizon),(int(width*.18),int(height*.31)),(int(width*.36),horizon),
               (int(width*.60),int(height*.34)),(int(width*.82),horizon),(width,int(height*.38)),(width,height),(0,height)],
              fill=(42, 65, 91, 255))
    d.polygon([(0,int(height*.72)),(int(width*.23),int(height*.43)),(int(width*.48),int(height*.73)),
               (int(width*.74),int(height*.46)),(width,int(height*.70)),(width,height),(0,height)],
              fill=(24, 48, 61, 255))
    # Perspective ground plane with converging geometry and soft shadows.
    d.polygon([(int(width*.40),horizon),(int(width*.60),horizon),(width,height),(0,height)],
              fill=(30, 68, 61, 255))
    for k in range(9):
        yy = horizon + int((height-horizon) * (k+1)/10)
        d.line((0, yy, width, yy), fill=(135, 175, 155, max(18, 65-k*5)), width=max(1, width//900))
    for k in range(12):
        xx = int(width*k/11)
        d.line((width*.5, horizon, xx, height), fill=(150, 190, 164, 50), width=max(1,width//1000))
    prompt = scene.get("prompt", "").lower()
    # A scene-specific 3D focal object: buildings, trees, or a character-like figure.
    if any(w in prompt for w in ("city","building","kingdom","house","temple","village","castle")):
        bx, by = int(width*.52), int(height*.53)
        bw, bh = int(width*.22), int(height*.25)
        d.polygon([(bx,by),(bx+bw,by-int(bh*.12)),(bx+bw,by+bh),(bx,by+bh)], fill=(77,111,139,255))
        d.polygon([(bx,by),(bx+int(bw*.20),by-int(bh*.34)),(bx+bw+int(bw*.2),by-int(bh*.46)),(bx+bw,by-int(bh*.12))], fill=(145,170,183,255))
        d.polygon([(bx+bw,by-int(bh*.12)),(bx+bw+int(bw*.2),by-int(bh*.46)),(bx+bw+int(bw*.2),by+int(bh*.55)),(bx+bw,by+bh)], fill=(43,75,103,255))
        for j in range(3):
            for i in range(3):
                wx=bx+int(bw*(.16+i*.28)); wy=by+int(bh*(.14+j*.25))
                d.rounded_rectangle((wx,wy,wx+int(bw*.12),wy+int(bh*.14)),radius=4,fill=(255,211,135,230))
    elif any(w in prompt for w in ("forest","tree","garden","jungle","plant")):
        for j in range(7):
            tx=int(width*(.12+j*.13)); ty=int(height*(.55+(seed%5)*.012))
            d.ellipse((tx-int(width*.055),ty-int(height*.17),tx+int(width*.055),ty+int(height*.015)),fill=(35,105,76,255))
            d.ellipse((tx-int(width*.036),ty-int(height*.14),tx+int(width*.036),ty-int(height*.01)),fill=(75,150,95,210))
            d.polygon([(tx-int(width*.012),ty),(tx+int(width*.012),ty),(tx+int(width*.018),height),(tx-int(width*.018),height)],fill=(78,57,43,255))
    else:
        cx, cy = int(width*.52), int(height*.54)
        # Stylized volumetric explorer with cast shadow and rim-lit head/body.
        d.ellipse((cx-int(width*.07),int(height*.76),cx+int(width*.12),int(height*.81)),fill=(0,0,0,85))
        d.polygon([(cx-int(width*.055),cy+int(height*.12)),(cx+int(width*.045),cy+int(height*.12)),
                   (cx+int(width*.075),int(height*.77)),(cx-int(width*.09),int(height*.77))],fill=(43,75,126,255))
        d.ellipse((cx-int(width*.045),cy-int(height*.08),cx+int(width*.045),cy+int(height*.02)),fill=(190,139,105,255))
        d.ellipse((cx-int(width*.052),cy-int(height*.09),cx+int(width*.052),cy-int(height*.035)),fill=(42,35,33,255))
        d.line((cx-int(width*.05),cy+int(height*.2),cx-int(width*.13),cy+int(height*.39)),fill=(190,139,105,255),width=max(8,width//65))
        d.line((cx+int(width*.05),cy+int(height*.2),cx+int(width*.13),cy+int(height*.37)),fill=(190,139,105,255),width=max(8,width//65))
    # Foreground depth, edge highlights and cinematic vignette.
    d.polygon([(0,height),(0,int(height*.84)),(int(width*.18),int(height*.79)),(int(width*.34),height)],fill=(13,31,38,190))
    d.polygon([(width,height),(width,int(height*.82)),(int(width*.78),int(height*.80)),(int(width*.65),height)],fill=(11,27,36,190))
    img = img.filter(ImageFilter.GaussianBlur(0.25))
    img.save(path, format="PNG", optimize=True)


def make_local_clip(scene, path: Path, seconds: float, width: int, height: int, index: int):
    image_path = path.with_suffix(".png")
    make_3d_scene_image(scene, image_path, width, height, index)
    try:
        frames = max(1, int(round(seconds * 24)))
        vf = (f"zoompan=z='min(zoom+0.0008,1.08)':"
              f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps=24,"
              "eq=saturation=1.12:contrast=1.05,format=yuv420p")
        run(["ffmpeg","-y","-loop","1","-i",str(image_path),"-vf",vf,"-frames:v",str(frames),
             "-an","-c:v","libx264","-preset","ultrafast","-crf","24",str(path)])
    finally:
        image_path.unlink(missing_ok=True)


def provider_clip(scene, path: Path, seconds: float, ratio: str, style: str):
    # Optional external video adapter is deliberately disabled unless explicitly configured.
    endpoint=os.getenv("VIDEO_API_URL","").strip()
    key=os.getenv("VIDEO_API_KEY","").strip()
    if not endpoint or not key:
        return False
    mode=os.getenv("VIDEO_API_MODE","text-to-video").strip().lower()
    if mode not in {"text-to-video","image-to-video"}: mode="text-to-video"
    payload={"prompt":scene["prompt"],"duration":seconds,"aspect_ratio":ratio,"style":style,"mode":mode}
    req=Request(endpoint,data=json.dumps(payload).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"},method="POST")
    with urlopen(req,timeout=240) as response: data=json.loads(response.read().decode())
    url=data.get("video_url") or data.get("url")
    if url:
        with urlopen(url,timeout=240) as response: path.write_bytes(response.read())
    elif data.get("video_base64"): path.write_bytes(base64.b64decode(data["video_base64"]))
    else: raise RuntimeError("Video provider response did not include video data.")
    return path.exists() and path.stat().st_size>0


def _make_srt(scenes,total_seconds,path):
    lines=[]
    def stamp(value):
        ms=round(value*1000); h,ms=divmod(ms,3600000); m,ms=divmod(ms,60000); s,ms=divmod(ms,1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    for i,scene in enumerate(scenes):
        narration=str(scene.get("narration","")).strip()
        if not narration: continue
        start=total_seconds*i/len(scenes); end=total_seconds*(i+1)/len(scenes)
        lines.extend([str(sum(1 for x in lines if x=="")+1),f"{stamp(start)} --> {stamp(end)}",
                      textwrap.fill(narration.replace("-->","—"),64),""])
    path.write_text("\n".join(lines),encoding="utf-8")


def _edge_tts(text,output):
    import edge_tts
    hindi=bool(re.search(r"[\u0900-\u097F]",text))
    voice=os.getenv("EDGE_TTS_VOICE", "hi-IN-SwaraNeural" if hindi else "en-IN-NeerjaNeural")
    rate=os.getenv("EDGE_TTS_RATE","-8%")
    async def speak():
        await edge_tts.Communicate(text,voice,rate=rate).save(str(output))
    asyncio.run(speak())


def make_narration(scenes,folder,total_seconds):
    narration=" ".join(str(s.get("narration","")).strip() for s in scenes if str(s.get("narration","")).strip())
    audio=folder/"voice.mp3"
    if narration:
        try:
            _edge_tts(narration,audio)
        except Exception:
            hindi=bool(re.search(r"[\u0900-\u097F]",narration))
            voice="hi" if hindi else "en-in"
            if shutil.which("espeak-ng"):
                run(["espeak-ng","-v",voice,"-s","138","-a","170","-w",str(folder/"voice.wav"),narration[:12000]])
                audio=folder/"voice.wav"
            elif shutil.which("espeak"):
                run(["espeak","-v",voice,"-s","138","-a","170","-w",str(folder/"voice.wav"),narration[:12000]])
                audio=folder/"voice.wav"
            else: audio=None
    else: audio=None
    subtitles=folder/"captions.srt"
    _make_srt(scenes,total_seconds,subtitles)
    return audio,subtitles


def generate_video(job_id,story,style,ratio,duration,update):
    final_dir=WORK/job_id
    final_dir.mkdir(parents=True,exist_ok=True)
    try:
        update(status="running",stage="Storyboarding",progress=3,message="Creating 6–8 connected scenes…")
        scenes=split_story(story,style)
        count=len(scenes); seconds=float(duration)/count
        update(total_scenes=count,scenes=[{"index":i+1,"status":"pending","prompt":s["prompt"]} for i,s in enumerate(scenes)],
               stage="Generating scenes",progress=8)
        width,height=(1280,720) if ratio=="16:9" else (720,1280)
        with tempfile.TemporaryDirectory(prefix=f".{job_id}-",dir=str(WORK)) as temp_name:
            folder=Path(temp_name); clips=[]
            for i,scene in enumerate(scenes):
                update(stage=f"Generating Scene {i+1}",current_scene=i+1,progress=8+int(67*i/count),
                       message=f"Rendering {'3D scene image and camera motion' if style=='3D' else 'animated scene'} {i+1}/{count}…",
                       scene_status={"index":i+1,"status":"generating"})
                raw=folder/f"raw-{i+1:02d}.mp4"; normalized=folder/f"scene-{i+1:02d}.mp4"
                if style=="3D":
                    make_local_clip(scene,raw,seconds,width,height,i+1)
                else:
                    make_local_clip(scene,raw,seconds,width,height,i+1)
                run(["ffmpeg","-y","-i",str(raw),"-t",str(seconds),"-vf",
                     f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
                     "-an","-c:v","libx264","-preset","ultrafast","-crf","24",str(normalized)])
                clips.append(normalized)
                update(progress=8+int(67*(i+1)/count),scene_status={"index":i+1,"status":"done"})
            update(stage="Narration and subtitles",progress=78,message="Creating Hindi/English narration and timed subtitles…")
            audio,subtitles=make_narration(scenes,folder,int(duration))
            concat=folder/"concat.txt"
            concat.write_text("".join(f"file '{p.name}'\n" for p in clips),encoding="utf-8")
            silent=folder/"joined.mp4"
            run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-t",str(duration),
                 "-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p",str(silent)])
            update(stage="Final render",progress=88,message="Burning subtitles and mixing narration…")
            output=final_dir/"final.mp4"
            cmd=["ffmpeg","-y","-i",str(silent)]
            if audio: cmd+=["-i",str(audio)]
            cmd+=["-vf",f"subtitles='{_escape_filter_path(subtitles)}'","-t",str(duration),
                  "-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p"]
            if audio: cmd+=["-map","0:v:0","-map","1:a:0","-af","apad","-c:a","aac","-b:a","128k","-shortest"]
            else: cmd+=["-an"]
            cmd+=["-movflags","+faststart",str(output)]
            run(cmd)
        update(status="done",stage="Done",progress=100,message="Your video is ready.",
               video_url=f"/videos/{job_id}/final.mp4",duration=duration,narration=bool(audio))
    except Exception as exc:
        update(status="error",stage="Error",message=str(exc)[:500])
