import os, threading, uuid
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from .pipeline import generate_video, WORK
load_dotenv()
app=FastAPI(title="Prince Story Video AI",version="1.0.0")
ROOT=Path(__file__).resolve().parent
JOBS:dict[str,dict[str,Any]]={}
LOCK=threading.Lock()
class GenerateRequest(BaseModel):
    story:str=Field(min_length=10,max_length=12000)
    style:str=Field(default="Cinematic",pattern="^(Cinematic|Realistic|Anime|3D)$")
    aspect_ratio:str=Field(default="16:9",pattern="^(16:9|9:16)$")
    duration:int=Field(default=40,ge=30,le=50)
def update_job(job_id,**values):
    with LOCK:
        JOBS[job_id].update(values)
        if "scene_status" in values:
            i=values["scene_status"]["index"]-1
            if i<len(JOBS[job_id].get("scenes",[])): JOBS[job_id]["scenes"][i]["status"]=values["scene_status"]["status"]
@app.get("/api/health")
def health(): return {"ok":True,"app":"Prince Story Video AI"}
@app.post("/api/generate",status_code=202)
def create_video(req:GenerateRequest):
    job=uuid.uuid4().hex
    JOBS[job]={"id":job,"status":"queued","stage":"Queued","progress":0,"message":"Waiting…","scenes":[],"total_scenes":0}
    threading.Thread(target=generate_video,args=(job,req.story,req.style,req.aspect_ratio,req.duration,lambda **kw:update_job(job,**kw)),daemon=True).start()
    return {"job_id":job}
@app.get("/api/jobs/{job_id}")
def get_job(job_id):
    if job_id not in JOBS: raise HTTPException(404,"Job not found")
    return JOBS[job_id]
@app.get("/videos/{job_id}/final.mp4")
def get_video(job_id):
    p=WORK/job_id/"final.mp4"
    if not p.exists(): raise HTTPException(404,"Video is not ready")
    return FileResponse(p,media_type="video/mp4",filename="prince-story-video.mp4")
app.mount("/",StaticFiles(directory=ROOT/"static",html=True),name="static")
