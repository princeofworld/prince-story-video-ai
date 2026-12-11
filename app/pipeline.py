import json, os, re, subprocess, textwrap, uuid
from pathlib import Path
from urllib.request import Request, urlopen

WORK=Path(os.getenv("OUTPUT_DIR","outputs")); WORK.mkdir(parents=True,exist_ok=True)

def run(cmd):
    subprocess.run(cmd,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)

def split_story(story,style):
    count=max(6,min(8,round(len(story.split())/28) or 6))
    endpoint=os.getenv("LLM_API_URL",""); key=os.getenv("LLM_API_KEY","")
    if endpoint and key:
        body={"model":os.getenv("LLM_MODEL","gpt-4o-mini"),"messages":[{"role":"system","content":"Return only JSON with a scenes array. Each scene has prompt and narration. Keep chronological continuity."},{"role":"user","content":f"Split this story into {count} sequential {style} video scenes: {story}"}],"response_format":{"type":"json_object"}}
        req=Request(endpoint,data=json.dumps(body).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
        with urlopen(req,timeout=90) as r: data=json.loads(r.read())
        scenes=json.loads(data["choices"][0]["message"]["content"]).get("scenes",[])
    else: scenes=[]
    if not scenes:
        sentences=[s for s in re.split(r"(?<=[.!?])\\s+",story.strip()) if s] or [story]
        scenes=[{"prompt":f"{style} visual scene, consistent characters and setting: {sentences[min(len(sentences)-1,int(i*len(sentences)/count))]}","narration":sentences[min(len(sentences)-1,int(i*len(sentences)/count))]} for i in range(count)]
    scenes=scenes[:8]
    while len(scenes)<6: scenes.append({"prompt":f"Continue the story in {style} style, maintain visual continuity.","narration":""})
    return scenes

def make_mock(scene,path,seconds,width,height,index):
    txt=path.with_suffix(".txt"); txt.write_text(textwrap.fill(scene.get("prompt","Scene "+str(index)),38)[:300],encoding="utf-8")
    vf="drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf:textfile="+str(txt)+":fontcolor=white:fontsize="+str(max(22,width//38))+":line_spacing=14:x=(w-text_w)/2:y=(h-text_h)/2:box=1:boxcolor=black@0.4:boxborderw=28,zoompan=z='min(zoom+0.0008,1.08)':d=1:s="+str(width)+"x"+str(height)
    run(["ffmpeg","-y","-f","lavfi","-i",f"color=c=0x14243b:s={width}x{height}:d={seconds}:r=24","-vf",vf,"-t",str(seconds),"-an","-c:v","libx264","-pix_fmt","yuv420p",str(path)])
    txt.unlink(missing_ok=True)

def provider_clip(scene,path,seconds,ratio,style):
    endpoint=os.getenv("VIDEO_API_URL",""); key=os.getenv("VIDEO_API_KEY","")
    if not endpoint or not key: return False
    payload={"prompt":scene["prompt"],"duration":seconds,"aspect_ratio":ratio,"style":style}
    req=Request(endpoint,data=json.dumps(payload).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    with urlopen(req,timeout=240) as r: data=json.loads(r.read())
    url=data.get("video_url") or data.get("url")
    if url:
        with urlopen(url,timeout=240) as r: path.write_bytes(r.read())
    elif data.get("video_base64"):
        import base64; path.write_bytes(base64.b64decode(data["video_base64"]))
    else: raise RuntimeError("Provider must return video_url, url, or video_base64")
    return path.exists() and path.stat().st_size>0

def generate_video(job_id,story,style,ratio,duration,update):
    folder=WORK/job_id; folder.mkdir(parents=True,exist_ok=True)
    try:
        update(status="running",stage="Splitting",progress=3,message="Creating storyboard…")
        scenes=split_story(story,style); n=len(scenes); seconds=duration/n
        update(total_scenes=n,scenes=[{"index":i+1,"status":"pending","prompt":s["prompt"]} for i,s in enumerate(scenes)],stage="Generating scenes",progress=8)
        w,h=(1280,720) if ratio=="16:9" else (720,1280); clips=[]
        for i,scene in enumerate(scenes):
            update(stage=f"Generating Scene {i+1}",current_scene=i+1,progress=8+int(72*i/n),message=f"Generating scene {i+1} of {n}…",scene_status={"index":i+1,"status":"generating"})
            raw=folder/f"raw-{i+1:02d}.mp4"; norm=folder/f"scene-{i+1:02d}.mp4"
            if not provider_clip(scene,raw,seconds,ratio,style): make_mock(scene,raw,seconds,w,h,i+1)
            run(["ffmpeg","-y","-i",str(raw),"-t",str(seconds),"-vf",f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps=24,format=yuv420p","-an","-c:v","libx264","-preset","veryfast","-crf","23",str(norm)])
            clips.append(norm); update(progress=8+int(72*(i+1)/n),scene_status={"index":i+1,"status":"done"})
        update(stage="Merging",progress=84,message="Merging scenes into one MP4…")
        concat=folder/"concat.txt"; concat.write_text("".join("file '"+p.name+"'\\n" for p in clips),encoding="utf-8")
        out=folder/"final.mp4"
        run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-t",str(duration),"-c:v","libx264","-preset","veryfast","-crf","22","-pix_fmt","yuv420p","-movflags","+faststart",str(out)])
        update(status="done",stage="Done",progress=100,message="Your video is ready.",video_url=f"/videos/{job_id}/final.mp4",duration=duration)
    except Exception as e: update(status="error",stage="Error",message=str(e)[:500])
