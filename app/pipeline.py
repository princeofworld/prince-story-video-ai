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


def _is_hindi_speech(text: str):
    text = str(text or "").strip()
    return bool(re.search(r"[\u0900-\u097F]", text)) and not bool(re.search(r"[A-Za-z]", text))


def _decode_scenes(raw: str):
    """Parse storyboard JSON under the speaker-lock v1 contract."""
    raw = str(raw or "").strip()
    if raw.startswith(chr(96) * 3):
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
    if not isinstance(parsed, dict):
        return []
    items = parsed.get("scenes", [])
    contract = parsed.get("speaker_lock")
    if not isinstance(items, list) or not isinstance(contract, dict) or contract.get("version") != 1:
        raise ValueError("Storyboard contract error: speaker_lock.version=1 and scenes[] are required.")
    raw_speakers = contract.get("speakers")
    if not isinstance(raw_speakers, list) or not raw_speakers:
        raise ValueError("Storyboard contract error: speaker_lock.speakers[] is required.")
    speakers = {}
    for item in raw_speakers:
        if not isinstance(item, dict):
            raise ValueError("Storyboard contract error: every speaker must be an object.")
        speaker_id = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip()
        voice = str(item.get("voice", "")).strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", speaker_id):
            raise ValueError("Storyboard contract error: speaker id must be a stable lowercase identifier.")
        if not name or voice not in {"narrator", "male", "female"}:
            raise ValueError(f"Storyboard contract error: invalid name/voice for speaker '{speaker_id}'.")
        if speaker_id in speakers:
            raise ValueError(f"Storyboard contract error: duplicate speaker id '{speaker_id}'.")
        speakers[speaker_id] = {"speaker_id": speaker_id, "speaker": name, "voice": voice}
    if "narrator" not in speakers or speakers["narrator"]["voice"] != "narrator":
        raise ValueError("Storyboard contract error: narrator speaker id with voice=narrator is required.")
    decoded = []
    for index, scene in enumerate(items):
        if not isinstance(scene, dict) or not str(scene.get("prompt", "")).strip():
            continue
        narration = str(scene.get("narration", "")).strip()[:400]
        if narration and not _is_hindi_speech(narration):
            raise ValueError(f"Storyboard Hindi-only check failed at scene {index + 1} narrator.")
        dialogue = []
        raw_dialogue = scene.get("dialogue", [])
        if not isinstance(raw_dialogue, list):
            raise ValueError(f"Storyboard contract error at scene {index + 1}: dialogue must be an array.")
        for line in raw_dialogue[:3]:
            if not isinstance(line, dict):
                raise ValueError(f"Storyboard contract error at scene {index + 1}: dialogue line must be an object.")
            speaker_id = str(line.get("speaker_id", "")).strip()
            spoken = str(line.get("text", "")).strip()[:220]
            if speaker_id not in speakers or speaker_id == "narrator":
                raise ValueError(f"Storyboard speaker-lock error at scene {index + 1}: unknown character speaker_id '{speaker_id}'.")
            if not spoken or not _is_hindi_speech(spoken):
                raise ValueError(f"Storyboard Hindi-only check failed at scene {index + 1}, speaker '{speaker_id}'.")
            locked = speakers[speaker_id]
            dialogue.append({"speaker_id": speaker_id, "speaker": locked["speaker"],
                             "text": spoken, "voice": locked["voice"]})
        decoded.append({"prompt": str(scene.get("prompt", "")).strip()[:1200],
                        "narration": narration, "action": str(scene.get("action", "")).strip()[:240],
                        "dialogue": dialogue, "speaker_lock": speakers})
    used_character_ids = {line["speaker_id"] for scene in decoded for line in scene["dialogue"]}
    if len(used_character_ids) < 2:
        raise ValueError("Storyboard speaker-lock error: dialogue must include at least two distinct character speaker ids.")
    return decoded


def _gemini_scenes(story: str, style: str, count: int):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return []
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    endpoint = "https://generativelanguage.googleapis.com/v1beta/models/" + quote(model, safe="") + ":generateContent?key=" + quote(key, safe="")
    prompt = (f"Create exactly {count} sequential scenes for a {style} video. Return only JSON matching speaker-lock v1: "
              '{"speaker_lock":{"version":1,"speakers":[{"id":"narrator","name":"कथावाचक","voice":"narrator"},{"id":"sheru","name":"शेरू","voice":"male"},{"id":"rani","name":"रानी","voice":"female"}]},'
              '"scenes":[{"prompt":"visual description","narration":"Hindi Devanagari line","action":"visible action","dialogue":[{"speaker_id":"sheru","text":"Hindi dialogue"}]}]}. '
              "Every dialogue must reference a registered speaker id; id, display name and voice are globally locked. "
              "All narration and dialogue must be Hindi Devanagari only, with no Latin-script words. Keep total spoken content within 40 seconds. "
              "No music or sound effects. Preserve character appearance and give every scene a visible action. STORY:\n" + story)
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
    prompt = (f"Create exactly {count} sequential scenes for a {style} video. Return only JSON matching speaker-lock v1: "
              '{"speaker_lock":{"version":1,"speakers":[{"id":"narrator","name":"कथावाचक","voice":"narrator"},{"id":"sheru","name":"शेरू","voice":"male"},{"id":"rani","name":"रानी","voice":"female"}]},'
              '"scenes":[{"prompt":"visual description","narration":"Hindi Devanagari line","action":"visible action","dialogue":[{"speaker_id":"sheru","text":"Hindi dialogue"}]}]}. '
              "Only use registered speaker ids; id, display name and voice are globally locked. All speech must be Hindi Devanagari only with no Latin-script words. "
              "Keep total speech within 40 seconds. No music or sound effects. Preserve character identity. STORY:\n" + story)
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
                           "narration": narration[:120], "action": narration[:100], "dialogue": [],
                           "speaker_lock": {"narrator":{"speaker_id":"narrator","speaker":"कथावाचक","voice":"narrator"}}})
    scenes = scenes[:8]
    while len(scenes) < 6:
        scenes.append({"prompt": f"{style} visual continuation, consistent characters and setting.", "narration": "", "action": "look around the scene",
                       "dialogue": [], "speaker_lock": {"narrator":{"speaker_id":"narrator","speaker":"कथावाचक","voice":"narrator"}}})

    # Derive one stable character identity from the complete story, not each
    # individual scene. Every rendered scene receives the same visual profile.
    identity_seed = int(__import__("hashlib").sha256(story.encode("utf-8")).hexdigest()[:8], 16)
    outfit_palette = [
        ((42, 91, 158), (35, 49, 78), (54, 35, 29)),
        ((126, 67, 52), (49, 59, 83), (38, 28, 24)),
        ((54, 125, 91), (55, 61, 74), (67, 43, 32)),
        ((128, 91, 157), (47, 55, 73), (31, 27, 24)),
    ]
    outfit, trousers, hair = outfit_palette[identity_seed % len(outfit_palette)]
    character_profile = {
        "outfit": outfit,
        "trousers": trousers,
        "hair": hair,
        "skin": (190, 139, 104),
    }
    for scene in scenes:
        scene["character_profile"] = character_profile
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


def make_3d_scene_image(scene, path: Path, width: int, height: int, index: int, use_image_providers: bool = True):
    """Render a genuine low-poly 3D scene with perspective, mesh geometry and lighting.

    This CPU software renderer deliberately avoids pretending that flat 2D cards are 3D.
    Optional image providers remain an enhancement; the local mesh renderer is the fallback.
    """
    if use_image_providers:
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

    # Combine visual prompt and narration so Hindi/Hinglish story details also
    # influence the environment instead of every unknown scene becoming a generic character shot.
    prompt = (str(scene.get("prompt", "")) + " " + str(scene.get("narration", ""))).lower()
    seed = int(hashlib.sha256((prompt + str(index)).encode()).hexdigest()[:8], 16)
    palette = [
        ((34, 94, 112), (19, 42, 65), (226, 166, 93)),
        ((73, 111, 82), (24, 53, 58), (231, 185, 115)),
        ((95, 89, 139), (31, 40, 76), (238, 177, 112)),
    ][seed % 3]
    image = Image.new("RGB", (width, height), palette[1])
    pix = image.load()
    for y in range(height):
        t = y / max(1, height - 1)
        c = tuple(int(a * (1-t) + b*t) for a, b in zip((18, 30, 57), (104, 139, 155)))
        for x in range(width):
            pix[x, y] = c
    draw = ImageDraw.Draw(image, "RGB")

    vertices = []
    faces = []

    def mesh(points, polygons, color, material="matte"):
        base = len(vertices)
        vertices.extend(points)
        for poly in polygons:
            for j in range(1, len(poly)-1):
                faces.append((tuple(base+k for k in (poly[0], poly[j], poly[j+1])), color, material))

    def cube(cx, cy, cz, sx, sy, sz, color):
        x0,x1=cx-sx/2,cx+sx/2; y0,y1=cy-sy/2,cy+sy/2; z0,z1=cz-sz/2,cz+sz/2
        p=[(x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0),
           (x0,y0,z1),(x1,y0,z1),(x1,y1,z1),(x0,y1,z1)]
        mesh(p,[(0,1,2,3),(4,7,6,5),(0,4,5,1),(1,5,6,2),(2,6,7,3),(3,7,4,0)],color)

    def sphere(cx,cy,cz,rx,ry,rz,color,segments=14,rings=9):
        p=[]
        for j in range(rings+1):
            lat=-math.pi/2+math.pi*j/rings
            for i in range(segments):
                lon=2*math.pi*i/segments
                p.append((cx+rx*math.cos(lat)*math.cos(lon),
                          cy+ry*math.cos(lat)*math.sin(lon),
                          cz+rz*math.sin(lat)))
        f=[]
        for j in range(rings):
            for i in range(segments):
                a=j*segments+i; b=j*segments+(i+1)%segments
                c=(j+1)*segments+(i+1)%segments; d=(j+1)*segments+i
                f.append((a,b,c,d))
        mesh(p,f,color)

    def cylinder(cx,cy,z0,z1,r,color,segments=12,top_radius=None):
        rt=r if top_radius is None else top_radius
        p=[]
        for z,rad in ((z0,r),(z1,rt)):
            for i in range(segments):
                a=2*math.pi*i/segments
                p.append((cx+rad*math.cos(a),cy+rad*math.sin(a),z))
        f=[tuple(range(segments-1,-1,-1)),tuple(range(segments,2*segments))]
        for i in range(segments):
            f.append((i,(i+1)%segments,(i+1)%segments+segments,i+segments))
        mesh(p,f,color)

    def limb(start,end,r,color,segments=10):
        # Build a cylinder between arbitrary 3D points for poseable arms/legs.
        direction=(end[0]-start[0],end[1]-start[1],end[2]-start[2])
        length=math.sqrt(sum(v*v for v in direction)) or 1.0
        axis=tuple(v/length for v in direction)
        ref=(0.0,1.0,0.0) if abs(axis[2])>0.92 else (0.0,0.0,1.0)
        u=(axis[1]*ref[2]-axis[2]*ref[1],axis[2]*ref[0]-axis[0]*ref[2],axis[0]*ref[1]-axis[1]*ref[0])
        ul=math.sqrt(sum(v*v for v in u)) or 1.0
        u=tuple(v/ul for v in u)
        v=(axis[1]*u[2]-axis[2]*u[1],axis[2]*u[0]-axis[0]*u[2],axis[0]*u[1]-axis[1]*u[0])
        points=[]
        for center in (start,end):
            for i in range(segments):
                angle=2*math.pi*i/segments
                points.append(tuple(center[k]+r*(math.cos(angle)*u[k]+math.sin(angle)*v[k]) for k in range(3)))
        polys=[tuple(range(segments-1,-1,-1)),tuple(range(segments,2*segments))]
        for i in range(segments):
            polys.append((i,(i+1)%segments,(i+1)%segments+segments,i+segments))
        mesh(points,polys,color)

    # Story-aware environment classification (English, Hinglish and Hindi).
    has = lambda *words: any(word in prompt for word in words)
    is_space = has("space","planet","galaxy","rocket","astronaut","अंतरिक्ष","ग्रह","चाँद","चांद","तारे")
    is_water = has("ocean","sea","river","lake","beach","underwater","समुद्र","नदी","झील","सागर","समुद्र तट")
    is_desert = has("desert","sand dune","रेगिस्तान","मरुस्थल","रेत")
    is_mountain = has("mountain","snow"," हिमालय","पहाड़","पर्वत","बर्फ")
    is_forest=has("forest","tree","garden","jungle","plant","जंगल","वन","पेड़","पेड़","बगीचा")
    is_building=has("city","building","kingdom","house","temple","village","castle","palace","शहर","महल","मंदिर","गाँव","गांव","घर","किला")

    # Ground and distant forms change with the detected story setting.
    ground_color = (20, 55, 91) if is_water else (112, 91, 61) if is_desert else (224, 231, 238) if is_mountain else (22, 28, 49) if is_space else (39, 76, 75)
    cube(0,2,-0.18,18,22,.35,ground_color)
    for j in range(5):
        x=-7+j*3.4
        rock_color = (55+j*3,83+j*2,105+j*2)
        if is_desert: rock_color=(154+j*5,111+j*3,70+j*2)
        if is_mountain: rock_color=(150+j*4,166+j*3,180+j*2)
        if is_space: rock_color=(34+j*4,39+j*3,75+j*5)
        sphere(x,5+(j%2),1.1,2.5,1.3,2.0,rock_color,12,7)
    sphere(-4,5,7,.85,.25,.85,(250,197,127),18,10)
    if is_space:
        # Layered planets and stars make the scene read as a spatial environment.
        for j in range(18):
            x=((j*37)%17)-8
            y=((j*19)%12)+3
            z=3+(j%4)*1.4
            sphere(x,y,z,.045,.045,.045,(225,232,255),7,4)
        sphere(4.4,5.8,5.4,1.55,1.55,1.55,(91,112,190),18,12)
        sphere(4.0,5.2,6.1,.42,.42,.42,(160,185,225),12,8)
        sphere(-4.6,6.4,4.4,.78,.78,.78,(195,112,103),16,10)
    elif is_water:
        # A layered shoreline, waves and rock islands establish depth.
        cube(0,1.2,.02,18,20,.08,(24,91,133))
        for j in range(7):
            x=-7+j*2.2
            cube(x,-1.0+(j%2)*.35,.12,1.25,.035,.025,(118,194,211))
        sphere(-4.8,3.8,.85,2.0,1.1,.9,(79,112,103),14,8)
        sphere(4.8,4.5,.65,1.7,1.0,.7,(84,124,108),14,8)
    elif is_desert:
        # Sand dunes and rock formations replace the generic green landscape.
        for j in range(6):
            x=-7+j*2.8
            sphere(x,3+(j%2)*.7,.35,2.3,1.4,.5,(173+j*4,126+j*3,76+j*2),14,8)
        cube(0,-1.0,.02,18,9,.12,(174,132,83))
    elif is_mountain:
        # Triangulated peaks with snow caps provide a distinct alpine setting.
        for j in range(5):
            x=-7+j*3.3
            base=len(vertices)
            mesh([(x-2.0,4,0),(x+2.0,4,0),(x,4,5.0+(j%2)*1.4),
                  (x-1.0,3.9,3.7),(x,3.9,5.0+(j%2)*1.4),(x+.9,3.9,3.6)],
                 [(0,1,2),(3,4,5)],(104+j*7,124+j*8,145+j*7))
    elif is_building:
        # Main building: separate wall, side wall, roof and entrance meshes.
        cube(1.1,1.8,1.45,3.1,2.8,2.9,(174,139,103))
        cube(2.72,1.8,1.45,.18,2.8,2.9,(112,91,78))
        mesh([(-.65,.35,2.85),(1.1,.35,4.15),(2.85,.35,2.85),
              (-.65,3.25,2.85),(1.1,3.25,4.15),(2.85,3.25,2.85)],
             [(0,1,2),(3,5,4),(0,3,4,1),(1,4,5,2)],(102,63,65))
        cube(1.1,.34,.75,.72,.08,1.5,(62,48,51))
        for xx in (-.05,.9,1.85):
            for zz in (1.2,2.15):
                cube(xx,.25,zz,.36,.08,.48,(245,195,112))
        for xx in (-4.8,4.5):
            cube(xx,2,.8,1.3,1.4,1.6,(124,111,103))
            mesh([(xx-.8,1.1,1.6),(xx,1.1,2.5),(xx+.8,1.1,1.6)],[(0,1,2)],(83,65,70))
    elif is_forest:
        for j in range(9):
            x=-6+j*1.5
            cylinder(x,1.2,0,1.8,.16,(91,64,44))
            sphere(x,1.2,2.5, .9,.8,1.15,(45,112+(j%3)*8,76),12,8)
            sphere(x-.25,.9,2.7,.55,.5,.72,(69,145,91),12,7)
    # Render the same foreground hero in every environment. Stable colours
    # and proportions make the protagonist recognisable across scene cuts.
    profile = scene.get("character_profile") or {}
    outfit = tuple(profile.get("outfit", (48, 91, 153)))
    trousers = tuple(profile.get("trousers", (48, 61, 94)))
    hair = tuple(profile.get("hair", (45, 38, 36)))
    skin = tuple(profile.get("skin", (190, 139, 104)))
    # Keep the hero slightly off-centre so the environment remains visible.
    hero_x = -1.35
    cube(hero_x,.9,1.45,1.05,.72,1.35,outfit)
    sphere(hero_x,.65,2.45,.47,.43,.49,skin,16,10)
    sphere(hero_x,.62,2.77,.49,.45,.2,hair,16,7)
    action_text=(str(scene.get("action", ""))+" "+str(scene.get("prompt", ""))+" "+str(scene.get("narration", ""))).lower()
    is_jump=any(w in action_text for w in ("jump","leap","कूद","उछल"))
    is_run=any(w in action_text for w in ("run","running"," दौड़","दौड़","भाग","sprint"))
    is_walk=any(w in action_text for w in ("walk","walking","चल","जा रहा","जा रही"))
    is_wave=any(w in action_text for w in ("wave","waving","हाथ हिला","नमस्ते","hello","greet"))
    is_point=any(w in action_text for w in ("point","pointing","इशारा","दिखा"))
    is_sit=any(w in action_text for w in ("sit","sitting","बैठ"))
    base_z=0.28 if is_jump else 0.12
    stride=0.34 if (is_run or is_walk) else 0.0
    left_leg_end=(hero_x-.31-stride,.9,base_z+(0.12 if is_jump else 0.0))
    right_leg_end=(hero_x+.31+stride,.9,base_z+(0.12 if is_jump else 0.0))
    if is_sit:
        left_leg_end=(hero_x-.58,.9,.18)
        right_leg_end=(hero_x+.58,.9,.18)
    limb((hero_x-.31,.9,1.05),left_leg_end,.17,trousers)
    limb((hero_x+.31,.9,1.05),right_leg_end,.17,trousers)
    left_hand=(hero_x-.69,.85,2.0)
    right_hand=(hero_x+.69,.85,2.0)
    if is_wave:
        right_hand=(hero_x+1.05,.85,2.75)
    elif is_point:
        right_hand=(hero_x+1.18,.85,2.2)
    elif is_run or is_walk or is_jump:
        left_hand=(hero_x-1.02,.85,1.75 if is_run else 1.9)
        right_hand=(hero_x+1.02,.85,1.55 if is_run else 2.05)
    limb((hero_x-.69,.85,1.95),left_hand,.13,skin)
    limb((hero_x+.69,.85,1.95),right_hand,.13,skin)
    # A consistent small companion prop anchors the protagonist visually.
    sphere(hero_x+2.25,1.2,.55,.42,.42,.42,(225,164,78),14,9)

    # Additional foreground props and a visible ground plane.
    for j in range(7):
        x=-6+j*2
        sphere(x,-1.8,.18,.38,.32,.2,(66,105,83),10,6)

    # Vary the virtual camera between storyboard shots while keeping the
    # same world coordinates, so consecutive scenes feel like edited coverage.
    shot = (max(1, int(index)) - 1) % 6
    orbit = (-0.12, -0.075, -0.025, 0.035, 0.085, 0.13)[shot]
    cam=(math.sin(orbit)*1.8, -12.0, 6.0 + math.cos(orbit)*0.25)
    target=((shot - 2.5) * 0.12, 1.0, 1.4 + (0.12 if shot in (1, 4) else 0.0))
    def norm(v):
        q=math.sqrt(sum(t*t for t in v)) or 1
        return tuple(t/q for t in v)
    def sub(a,b): return tuple(x-y for x,y in zip(a,b))
    def dot(a,b): return sum(x*y for x,y in zip(a,b))
    forward=norm(sub(target,cam))
    right=norm((forward[1],-forward[0],0))
    up=norm((right[1]*forward[2]-right[2]*forward[1],
             right[2]*forward[0]-right[0]*forward[2],
             right[0]*forward[1]-right[1]*forward[0]))
    focal=height*0.92
    projected=[]
    for v in vertices:
        rel=sub(v,cam); z=dot(rel,forward)
        if z<=.1: projected.append(None); continue
        px=width/2+focal*dot(rel,right)/z
        py=height*.58-focal*dot(rel,up)/z
        projected.append((px,py,z))

    light=norm((-0.45,-0.65,0.9))
    rendered=[]
    for ids,color,material in faces:
        pts=[projected[k] for k in ids]
        if any(p is None for p in pts): continue
        depth=sum(p[2] for p in pts)/3
        a,b,c=[vertices[k] for k in ids]
        ab=sub(b,a); ac=sub(c,a)
        normal=norm((ab[1]*ac[2]-ab[2]*ac[1],
                     ab[2]*ac[0]-ab[0]*ac[2],
                     ab[0]*ac[1]-ab[1]*ac[0]))
        intensity=max(.22,min(1.0,.38+.68*abs(dot(normal,light))))
        shade=1.12 if material=="matte" else 1.0
        rgb=tuple(max(0,min(255,int(ch*intensity*shade))) for ch in color)
        rendered.append((depth,[(p[0],p[1]) for p in pts],rgb))
    for _,points,color in sorted(rendered,key=lambda item:item[0],reverse=True):
        draw.polygon(points,fill=color)

    # Atmospheric bloom and a subtle vignette retain the cinematic look.
    glow=Image.new("RGBA",(width,height),(0,0,0,0))
    gd=ImageDraw.Draw(glow)
    gd.ellipse((width*.62,-height*.12,width*1.02,height*.34),fill=(255,194,128,42))
    glow=glow.filter(ImageFilter.GaussianBlur(max(8,width//45)))
    image=Image.alpha_composite(image.convert("RGBA"),glow).convert("RGB")
    image.save(path,format="PNG",optimize=True)


def make_local_clip(scene, path: Path, seconds: float, width: int, height: int, index: int, force_local_mesh: bool = False):
    image_path = path.with_suffix(".png")
    make_3d_scene_image(scene, image_path, width, height, index, use_image_providers=not force_local_mesh)
    try:
        frames = max(1, int(round(seconds * 24)))
        # Alternate gentle pan direction by shot to avoid repeating the
        # exact same centred zoom on every still image.
        pan = -1 if index % 2 else 1
        vf = (f"zoompan=z='min(zoom+0.0008,1.08)':"
              f"x='iw/2-(iw/zoom/2)+{pan}*on*0.12':"
              f"y='ih/2-(ih/zoom/2)+on*0.035':d=1:s={width}x{height}:fps=24,"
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
    payload={"prompt":scene["prompt"],"action":scene.get("action",""),"narration":scene.get("narration",""),"duration":seconds,"aspect_ratio":ratio,"style":style,"mode":mode}
    req=Request(endpoint,data=json.dumps(payload).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"},method="POST")
    with urlopen(req,timeout=int(os.getenv("VIDEO_API_TIMEOUT","1800"))) as response: data=json.loads(response.read().decode())
    url=data.get("video_url") or data.get("url")
    if url:
        with urlopen(url,timeout=int(os.getenv("VIDEO_API_TIMEOUT","1800"))) as response: path.write_bytes(response.read())
    elif data.get("video_base64"): path.write_bytes(base64.b64decode(data["video_base64"]))
    else: raise RuntimeError("Video provider response did not include video data.")
    return path.exists() and path.stat().st_size>0


def _make_srt(scenes,total_seconds,path):
    lines=[]
    def stamp(value):
        ms=round(value*1000); h,ms=divmod(ms,3600000); m,ms=divmod(ms,60000); s,ms=divmod(ms,1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    for i,scene in enumerate(scenes):
        speech=[]
        narration=str(scene.get("narration","")).strip()
        if narration: speech.append("कथावाचक: "+narration)
        for item in scene.get("dialogue",[]) if isinstance(scene.get("dialogue",[]),list) else []:
            if isinstance(item,dict) and str(item.get("text","")).strip():
                speech.append(str(item.get("speaker",item.get("speaker_id","पात्र")))+": "+str(item.get("text","")).strip())
        caption="\n".join(speech)
        if not caption: continue
        start=total_seconds*i/len(scenes); end=total_seconds*(i+1)/len(scenes)
        lines.extend([str(sum(1 for x in lines if x=="")+1),f"{stamp(start)} --> {stamp(end)}",
                      textwrap.fill(caption.replace("-->","—"),52),""])
    path.write_text("\n".join(lines),encoding="utf-8")


async def _edge_tts(text,output,voice=None):
    import edge_tts
    selected = voice or os.getenv("EDGE_TTS_NARRATOR_VOICE", "hi-IN-MadhurNeural")
    rate=os.getenv("EDGE_TTS_RATE","-5%")
    await edge_tts.Communicate(text,selected,rate=rate).save(str(output))


def make_narration(scenes,folder,total_seconds):
    """Create Hindi narrator + consistent per-character dialogue voices; no music."""
    audio=folder/"voice.wav"
    male_voice=os.getenv("EDGE_TTS_CHARACTER_VOICE_MALE","hi-IN-MadhurNeural")
    female_voice=os.getenv("EDGE_TTS_CHARACTER_VOICE_FEMALE","hi-IN-SwaraNeural")
    narrator_voice=os.getenv("EDGE_TTS_NARRATOR_VOICE","hi-IN-MadhurNeural")
    speaker_voice={}
    pieces=[]
    line_number=0

    def synthesize(text,voice):
        nonlocal line_number
        if not text.strip():
            return
        line_number += 1
        source=folder/f"speech-{line_number:03d}.mp3"
        wav=folder/f"speech-{line_number:03d}.wav"
        try:
            asyncio.run(_edge_tts(text,source,voice))
            run(["ffmpeg","-y","-i",str(source),"-ar","24000","-ac","1","-c:a","pcm_s16le",str(wav)])
        except Exception:
            source.unlink(missing_ok=True)
            fallback=folder/f"speech-{line_number:03d}-fallback.wav"
            if shutil.which("espeak-ng"):
                run(["espeak-ng","-v","hi","-s","145","-a","170","-w",str(fallback),text[:900]])
            elif shutil.which("espeak"):
                run(["espeak","-v","hi","-s","145","-a","170","-w",str(fallback),text[:900]])
            else:
                raise RuntimeError("Hindi voice generation failed: Edge-TTS and eSpeak are unavailable.")
            run(["ffmpeg","-y","-i",str(fallback),"-ar","24000","-ac","1","-c:a","pcm_s16le",str(wav)])
            fallback.unlink(missing_ok=True)
        source.unlink(missing_ok=True)
        if wav.is_file() and wav.stat().st_size:
            pieces.append(wav)

    for scene in scenes:
        narrator=str(scene.get("narration","")).strip()
        if narrator:
            synthesize(narrator,narrator_voice)
        for line in scene.get("dialogue",[]) if isinstance(scene.get("dialogue",[]),list) else []:
            if not isinstance(line,dict):
                continue
            speaker_id=str(line.get("speaker_id",line.get("speaker","Character"))).strip() or "Character"
            requested=str(line.get("voice","")).lower()
            if speaker_id not in speaker_voice:
                if requested=="female":
                    speaker_voice[speaker_id]=female_voice
                elif requested=="male":
                    speaker_voice[speaker_id]=male_voice
                else:
                    speaker_voice[speaker_id]=female_voice if len(speaker_voice)%2==0 else male_voice
            synthesize(str(line.get("text","")).strip(),speaker_voice[speaker_id])

    subtitles=folder/"captions.srt"
    _make_srt(scenes,total_seconds,subtitles)
    if not pieces:
        return None,subtitles
    concat=folder/"speech-concat.txt"
    concat.write_text("".join("file '"+piece.name+"'\n" for piece in pieces),encoding="utf-8")
    run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-ar","24000","-ac","1","-c:a","pcm_s16le",str(audio)])
    return audio,subtitles


def video_engine_status():
    engine = os.getenv("VIDEO_ENGINE", "local").strip().lower()
    if engine in {"remote", "colab", "remote-cogvideo"}:
        if os.getenv("VIDEO_API_URL", "").strip() and os.getenv("VIDEO_API_KEY", "").strip():
            return "🟦 **COLAB GPU WORKER · CONFIGURED** — connectivity is verified during scene generation; remote GPU output is required."
        return "🟠 **COLAB GPU WORKER · NOT CONNECTED** — VIDEO_API_URL / VIDEO_API_KEY missing; generation stops instead of silently using CPU."
    if engine in {"cogvideox", "cogvideo-x"}:
        return "🟦 **LOCAL CUDA VIDEO MODEL SELECTED** — GPU/model availability is checked during generation."
    if engine == "matrix3d":
        return "🟦 **MATRIX-3D REMOTE WORKER SELECTED** — remote output required; no CPU substitution."
    return "🟡 **CPU MESH + CAMERA MODE** — Colab GPU is not selected; this is not diffusion-generated character animation."


def generate_video(job_id,story,style,ratio,duration,update):
    duration = min(40.0, max(1.0, float(duration)))
    effective_engine_mode = video_engine_status()
    final_dir=WORK/job_id
    final_dir.mkdir(parents=True,exist_ok=True)
    try:
        update(status="running",stage="Storyboarding",progress=3,message="Creating 6–8 connected scenes…",engine_mode=effective_engine_mode)
        scenes=split_story(story,style)
        count=len(scenes); seconds=float(duration)/count
        update(total_scenes=count,scenes=[{"index":i+1,"status":"pending","prompt":s["prompt"]} for i,s in enumerate(scenes)],
               stage="Generating scenes",progress=8,engine_mode=effective_engine_mode)
        both_formats = str(ratio).lower().startswith("both")
        width,height=(1280,720) if ratio=="16:9" or both_formats else (720,1280)
        with tempfile.TemporaryDirectory(prefix=f".{job_id}-",dir=str(WORK)) as temp_name:
            folder=Path(temp_name); clips=[]
            for i,scene in enumerate(scenes):
                engine = os.getenv("VIDEO_ENGINE", "local").strip().lower()
                ai_video_selected = engine in {"cogvideox", "cogvideo-x", "remote", "colab", "remote-cogvideo", "matrix3d"}
                update(stage=f"Generating Scene {i+1}",current_scene=i+1,progress=8+int(67*i/count),
                       message=f"{'Generating Matrix-3D world environment' if engine == 'matrix3d' else ('Generating Colab GPU AI video' if engine in {'remote','colab','remote-cogvideo'} else ('Generating local CUDA AI video' if ai_video_selected else ('Rendering CPU 3D mesh + camera motion' if style=='3D' else 'Rendering CPU scene')))} {i+1}/{count}…",
                       engine_mode=effective_engine_mode,scene_status={"index":i+1,"status":"generating"})
                raw=folder/f"raw-{i+1:02d}.mp4"; normalized=folder/f"scene-{i+1:02d}.mp4"
                generated_by_ai = False
                if engine in {"cogvideox", "cogvideo-x"}:
                    try:
                        from app.video_backend import generate_scene_video
                        generated_by_ai = generate_scene_video(
                            scene, raw, seconds, width, height, i + 1
                        )
                    except Exception as model_error:
                        if os.getenv("COGVIDEOX_FALLBACK", "0").strip().lower() not in {"1", "true", "yes"}:
                            raise
                        effective_engine_mode = "🟠 **CPU FALLBACK ACTIVE** — CogVideoX failed and COGVIDEOX_FALLBACK=1 explicitly permits CPU mesh/camera rendering."
                        update(message=f"EXPLICIT CPU FALLBACK ACTIVE — AI video engine unavailable ({str(model_error)[:180]}).",
                               engine_mode=effective_engine_mode)
                elif engine in {"remote", "colab", "remote-cogvideo"}:
                    generated_by_ai = provider_clip(scene, raw, seconds, ratio, style)
                    if not generated_by_ai:
                        raise RuntimeError(
                            "Remote GPU video generation returned no video. Check VIDEO_API_URL, "
                            "VIDEO_API_KEY, and that your Colab GPU session is still running."
                        )
                elif engine == "matrix3d":
                    from app.matrix3d_backend import generate_scene_video
                    generated_by_ai = generate_scene_video(scene, raw, seconds, ratio, style)
                    if not generated_by_ai:
                        raise RuntimeError("Matrix-3D worker returned no environment video.")
                if generated_by_ai and engine in {"remote","colab","remote-cogvideo"}:
                    effective_engine_mode = "🟢 **COLAB GPU WORKER · ACTIVE** — remote scene video received."
                    update(engine_mode=effective_engine_mode)
                elif generated_by_ai and engine in {"cogvideox","cogvideo-x"}:
                    effective_engine_mode = "🟢 **LOCAL CUDA VIDEO MODEL · ACTIVE** — AI scene video received."
                    update(engine_mode=effective_engine_mode)
                if not generated_by_ai:
                    # Free CPU fallback; this is a rendered 3D scene with camera motion,
                    # not a diffusion-generated video.
                    make_local_clip(
                        scene, raw, seconds, width, height, i + 1,
                        force_local_mesh=(style == "3D")
                    )
                normalize_cmd = ["ffmpeg", "-y"]
                if engine == "matrix3d":
                    # Matrix-3D panorama clips can be shorter than a storyboard beat.
                    normalize_cmd += ["-stream_loop", "-1"]
                normalize_cmd += ["-i", str(raw), "-t", str(seconds), "-vf",
                     f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p",
                     "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", str(normalized)]
                run(normalize_cmd)
                clips.append(normalized)
                update(progress=8+int(67*(i+1)/count),scene_status={"index":i+1,"status":"done"},engine_mode=effective_engine_mode)
            update(stage="Narration and subtitles",progress=78,message="Creating Hindi-only narration, speaker-locked character voices and timed subtitles…",engine_mode=effective_engine_mode)
            audio,subtitles=make_narration(scenes,folder,int(duration))
            concat=folder/"concat.txt"
            concat.write_text("".join(f"file '{p.name}'\n" for p in clips),encoding="utf-8")
            silent=folder/"joined.mp4"
            run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-t",str(duration),
                 "-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p",str(silent)])
            update(stage="Final render",progress=88,message="Burning subtitles and mixing narration…",engine_mode=effective_engine_mode)
            output=final_dir/"final.mp4"
            cmd=["ffmpeg","-y","-i",str(silent)]
            if audio: cmd+=["-i",str(audio)]
            cmd+=["-vf",f"subtitles='{_escape_filter_path(subtitles)}'","-t",str(duration),
                  "-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p"]
            if audio: cmd+=["-map","0:v:0","-map","1:a:0","-af","apad","-c:a","aac","-b:a","128k","-shortest"]
            else: cmd+=["-an"]
            cmd+=["-movflags","+faststart",str(output)]
            run(cmd)
            if both_formats:
                vertical_output=final_dir/"final-9x16.mp4"
                run(["ffmpeg","-y","-i",str(output),"-vf",
                     "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=24,format=yuv420p",
                     "-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p",
                     "-c:a","aac","-b:a","128k","-movflags","+faststart",str(vertical_output)])
        quality_result = None
        quality_url = os.getenv("QUALITY_CHECKER_URL", "").strip()
        quality_key = os.getenv("QUALITY_CHECKER_KEY", "").strip()
        if quality_url and quality_key:
            try:
                update(stage="AI quality check",progress=97,message="Checking how well the final video matches your story…",engine_mode=effective_engine_mode)
                from app.quality_backend import evaluate_video
                quality_result = evaluate_video(output, story, quality_url, quality_key)
                (final_dir / "quality.json").write_text(
                    json.dumps(quality_result, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as quality_error:
                quality_result = {"status": "unavailable", "message": str(quality_error)[:240]}
                (final_dir / "quality.json").write_text(
                    json.dumps(quality_result, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        done_message = "Both 16:9 and 9:16 MP4 videos are ready." if both_formats else "Your video is ready."
        if quality_result and quality_result.get("status") == "ok":
            done_message += f" AI story-match score: {quality_result['score_percent']:.1f}/100."
        elif quality_result:
            done_message += " AI quality check was unavailable; the video is ready."
        output_paths = {"16:9": str(output), "9:16": str(final_dir/"final-9x16.mp4") if both_formats else None}
        output_status = {"16:9": "ready" if output.is_file() else "missing",
                         "9:16": "ready" if both_formats and (final_dir/"final-9x16.mp4").is_file() else ("not_requested" if not both_formats else "missing")}
        update(status="done",stage="Done",progress=100,message=done_message,
               video_url=f"/videos/{job_id}/final.mp4",vertical_video_url=(f"/videos/{job_id}/final-9x16.mp4" if both_formats else None),
               output_paths=output_paths,output_status=output_status,duration=duration,narration=bool(audio),
               engine_mode=effective_engine_mode,
               quality_score=quality_result.get("score_percent") if quality_result and quality_result.get("status") == "ok" else None)
        return {"status":"completed","duration_seconds":duration,"outputs":{
            "16:9":{"path":str(output),"status":output_status["16:9"]},
            "9:16":{"path":output_paths["9:16"],"status":output_status["9:16"]}},
            "engine_mode":effective_engine_mode}
    except Exception as exc:
        update(status="error",stage="Error",message=str(exc)[:500],engine_mode=effective_engine_mode)
        return {"status":"failed","error":str(exc)[:500],"duration_seconds":duration,
                "outputs":{"16:9":{"path":None,"status":"failed"},"9:16":{"path":None,"status":"failed"}},
                "engine_mode":effective_engine_mode}
