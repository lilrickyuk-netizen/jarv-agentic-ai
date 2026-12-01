"""
JAI's video-clip service: WanGP (deepbeepmeep/Wan2GP, WanGP Community License 2.0, free for private and internal use,
outputs usable for any lawful purpose) behind a small HTTP API, on Richard's NVIDIA GPU (30 November 2026: "we are
upgrading, giving JAI different capabilities, not replacing").

It wraps WanGP's own in-process Python API (shared/api.py, docs/API.md): one session, kept for the service's life, one
job at a time in submission order; the backend starts this service when a mission asks for a clip and stops it when
the clip is collected, so the GPU goes back to the image generator and the natural voice.

  GET  /health                 {"status": "ok"|"loading"|"error", "busy", "queued", "error"}
  GET  /models?query=&inputs=  WanGP's model metadata (session.list_model_metadata)
  GET  /models/{model_type}    the model's schema and default settings
  POST /jobs                   {"job_id", "model_type", "prompt", "resolution", "seconds", "seed", "image", "audio",
                                "upscale", "scale", "settings"}: image and audio as base64 (a start image, a voice
                                or song that drives a talking clip); settings are any further WanGP settings
  GET  /jobs/{job_id}          {"status": queued|running|finished|failed|cancelled, "phase", "progress", "step",
                                "steps", "seconds", "file", "error", "log_tail"}
  GET  /jobs/{job_id}/file     the finished video
  DELETE /jobs/{job_id}        cancel it

With WANGP_TOKEN set (the rented GPU, 1 December 2026: RunPod's proxy makes the port public), every request needs
"Authorization: Bearer <token>"; the backend makes a new token for each rented GPU and nothing else knows it.

WanGP's terms ask any product that integrates it to say so in its interface and documentation: JAI names WanGP on
every clip's record, in the services panel and here.
"""
from __future__ import annotations

import base64
import collections
import hmac
import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("jai-wangp")
logging.basicConfig(level=logging.INFO)

ROOT = Path(os.environ.get("WANGP_ROOT", "/opt/wangp"))
DATA = Path(os.environ.get("WANGP_DATA", "/data"))
PROFILE = os.environ.get("WANGP_PROFILE", "4")          # "4": models larger than VRAM go to the GPU part by part
ATTENTION = os.environ.get("WANGP_ATTENTION", "sdpa")   # PyTorch's own attention: no kernels to compile
TOKEN = os.environ.get("WANGP_TOKEN", "")               # set on a rented GPU, whose port is public
# WanGP's per-generation overrides for every job that sets none: on the rented GPU, the full 16-bit weights instead of
# the 8-bit ones WanGP uses by default to fit smaller cards ("transformer_quantization='bf16', ...").
OVERRIDES = os.environ.get("WANGP_OVERRIDES", "")
JOBS_KEPT = 20
LOG_LINES = 60

_state: Dict[str, Any] = {"status": "loading", "error": None, "session": None}
_jobs: Dict[str, Dict[str, Any]] = {}
_order: Deque[str] = collections.deque(maxlen=JOBS_KEPT)
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()


def session():
    """WanGP's session, made once (it loads WanGP's runtime; models load on a job's first use)."""
    if _state["session"] is None:
        from shared.api import init  # WanGP's in-process API

        (DATA / "config").mkdir(parents=True, exist_ok=True)
        (DATA / "out").mkdir(parents=True, exist_ok=True)
        _state["session"] = init(root=ROOT, config_path=DATA / "config" / "wgp_config.json", output_dir=DATA / "out",
                                 cli_args=["--attention", ATTENTION, "--profile", PROFILE], console_output=True,
                                 console_isatty=False)
    return _state["session"]


def _load() -> None:
    try:
        session()
        _state["status"] = "ok"
        logger.info("WanGP is loaded")
    except Exception as exc:  # noqa: BLE001 - reported by /health, the jobs refuse
        _state["status"], _state["error"] = "error", f"{type(exc).__name__}: {exc}"[:500]
        logger.exception("WanGP could not be loaded")


def build_settings(sess, req: "JobRequest", folder: Path) -> Dict[str, Any]:
    """WanGP settings for one job: the model's own defaults (session.get_default_settings), then the request's."""
    settings = dict(sess.get_default_settings(req.model_type) or {})
    settings["model_type"] = req.model_type
    settings["prompt"] = req.prompt
    if req.resolution:
        settings["resolution"] = req.resolution
    if req.seconds:
        settings["video_length"] = f"{req.seconds:g}s"  # WanGP turns seconds into the model's allowed frame count
    if req.seed is not None:
        settings["seed"] = int(req.seed)
    for name, value, key in (("image", req.image, "image_start"), ("audio", req.audio, "audio_guide")):
        if value:
            suffix = Path(req.image_name if name == "image" else req.audio_name or "").suffix or (
                ".png" if name == "image" else ".wav")
            path = folder / f"{name}{suffix}"
            path.write_bytes(base64.b64decode(value))
            settings[key] = str(path)
    if settings.get("image_start") and "I" in str(settings.get("video_prompt_type") or ""):
        # the model is driven by a reference image (LongCat Avatar's anchor), not a start frame: the photo goes there
        settings["image_refs"] = [settings.pop("image_start")]
    if req.upscale:
        from postprocessing.spatial_upsamplers import build_upsampling_value

        value = build_upsampling_value(req.upscale, req.scale or 2)
        if not value:
            raise ValueError(f"WanGP has no upscaler {req.upscale!r} at x{req.scale or 2}")
        settings["spatial_upsampling"] = value
    if req.audio and "A" not in str(settings.get("audio_prompt_type") or ""):
        # the voice drives the clip: some talking models (Magi Human) default to making their own soundtrack
        settings["audio_prompt_type"] = str(settings.get("audio_prompt_type") or "") + "A"
    if OVERRIDES and not settings.get("overrides"):
        settings["overrides"] = OVERRIDES
    settings.update(req.settings or {})
    return settings


def probe(path: Path) -> Dict[str, Any]:
    """The finished clip as ffprobe reads it: size, width, height, length and its streams."""
    facts: Dict[str, Any] = {"output_exists": path.is_file(), "size_bytes": path.stat().st_size if path.is_file() else 0}
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=120, check=True)
        data = json.loads(out.stdout or "{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        facts.update(width=video.get("width"), height=video.get("height"),
                     duration_seconds=round(float((data.get("format") or {}).get("duration") or 0), 3),
                     streams=sorted({str(s.get("codec_type")) for s in streams}))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        facts["probe_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return facts


def _run(job_id: str) -> None:
    job = _jobs[job_id]
    if job["status"] == "cancelled":
        return
    req: JobRequest = job.pop("request")
    folder = DATA / "jobs" / job_id
    folder.mkdir(parents=True, exist_ok=True)
    job.update(status="running", started=time.time())
    try:
        sess = session()
        running = sess.submit_task(build_settings(sess, req, folder))
        job["handle"] = running
        for event in running.events.iter(timeout=0.5):
            if event.kind == "progress":
                p = event.data
                job.update(phase=str(getattr(p, "phase", "") or ""), progress=getattr(p, "progress", None),
                           step=getattr(p, "current_step", None), steps=getattr(p, "total_steps", None))
            elif event.kind == "stream":
                text = str(getattr(event.data, "text", "") or "").rstrip()
                if text:
                    job["log"].append(text[:400])
        result = running.result()
        if result.success and result.generated_files:
            made = Path(result.generated_files[-1])
            final = folder / ("clip" + (made.suffix or ".mp4"))
            shutil.move(str(made), final)
            job.update(status="finished", file=str(final), facts=probe(final))
        elif result.cancelled:
            job.update(status="cancelled")
        else:
            job.update(status="failed", error="; ".join(str(e.message) for e in result.errors)[:1500] or
                       "WanGP made no file")
    except Exception as exc:  # noqa: BLE001 - the job fails with the reason; the service goes on
        logger.exception("job %s failed", job_id)
        job.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:1500])
    finally:
        job.pop("handle", None)
        job["seconds"] = round(time.time() - job.get("started", time.time()), 1)


def _worker() -> None:
    # WanGP makes its CUDA context current in the thread that loads it (shared/cuda_memory.py): it is loaded here, in
    # the thread that runs every job.
    _load()
    while True:
        job_id = _queue.get()
        try:
            _run(job_id)
        finally:
            _queue.task_done()


class JobRequest(BaseModel):
    job_id: str = Field(..., min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    model_type: str = Field(..., min_length=2, max_length=120)
    prompt: str = Field("", max_length=6000)
    resolution: Optional[str] = Field(None, pattern=r"^\d{3,4}x\d{3,4}$")
    seconds: Optional[float] = Field(None, gt=0, le=120)
    seed: Optional[int] = None
    image: Optional[str] = None          # base64
    image_name: Optional[str] = None
    audio: Optional[str] = None          # base64
    audio_name: Optional[str] = None
    upscale: Optional[str] = Field(None, max_length=60)
    scale: Optional[float] = None
    settings: Dict[str, Any] = Field(default_factory=dict)


app = FastAPI(title="JAI video clips (WanGP)", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def _token(request: Request, call_next):
    if TOKEN:
        given = request.headers.get("authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {TOKEN}".encode()):
            return JSONResponse({"detail": "a token is needed"}, status_code=401)
    return await call_next(request)


@app.on_event("startup")
async def _start() -> None:
    threading.Thread(target=_worker, daemon=True).start()


@app.get("/health")
async def health() -> Dict[str, Any]:
    busy = any(j["status"] == "running" for j in _jobs.values())
    return {"status": _state["status"], "error": _state["error"], "busy": busy, "queued": _queue.qsize(),
            "engine": "WanGP (deepbeepmeep/Wan2GP)", "profile": PROFILE, "attention": ATTENTION}


def _ready():
    if _state["status"] != "ok":
        raise HTTPException(503, f"WanGP is {_state['status']}" + (f": {_state['error']}" if _state["error"] else ""))
    return session()


@app.get("/models")
async def models(query: str = "", inputs: str = "", main_output: str = "video", limit: int = 60) -> List[Dict]:
    kwargs: Dict[str, Any] = {"main_output": main_output, "limit": max(1, min(limit, 200))}
    if query:
        kwargs["query"] = query
    if inputs:
        kwargs["inputs"] = inputs
    return list(_ready().list_model_metadata(**kwargs))


@app.get("/models/{model_type}")
async def model(model_type: str) -> Dict[str, Any]:
    sess = _ready()
    schema = sess.get_model_schema(model_type)
    if schema is None:
        raise HTTPException(404, f"WanGP has no model {model_type!r}")
    return {"schema": schema, "defaults": sess.get_default_settings(model_type)}


@app.post("/jobs")
async def submit(req: JobRequest) -> Dict[str, Any]:
    _ready()
    with _lock:
        if req.job_id in _jobs:
            return _view(req.job_id)
        while len(_order) == _order.maxlen:  # forget the oldest finished job and its folder
            old = _order.popleft()
            gone = _jobs.pop(old, None)
            if gone and gone.get("status") in ("queued", "running"):
                _order.appendleft(old)
                _jobs[old] = gone
                break
            shutil.rmtree(DATA / "jobs" / old, ignore_errors=True)
        _jobs[req.job_id] = {"status": "queued", "queued_at": time.time(), "request": req,
                             "log": collections.deque(maxlen=LOG_LINES), "model_type": req.model_type}
        _order.append(req.job_id)
    _queue.put(req.job_id)
    return _view(req.job_id)


def _view(job_id: str) -> Dict[str, Any]:
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    return {"job_id": job_id, "status": job["status"], "model_type": job.get("model_type"),
            "phase": job.get("phase"), "progress": job.get("progress"), "step": job.get("step"),
            "steps": job.get("steps"), "seconds": job.get("seconds"), "error": job.get("error"),
            "file": Path(job["file"]).name if job.get("file") else None, "facts": job.get("facts") or {},
            "log_tail": list(job["log"])[-30:]}


@app.get("/jobs/{job_id}")
async def status(job_id: str) -> Dict[str, Any]:
    return _view(job_id)


@app.get("/jobs/{job_id}/file")
async def file(job_id: str):
    job = _jobs.get(job_id)
    if job is None or job.get("status") != "finished" or not job.get("file"):
        raise HTTPException(404, f"job {job_id} has no finished file")
    return FileResponse(job["file"], media_type="video/mp4", filename=Path(job["file"]).name)


@app.delete("/jobs/{job_id}")
async def cancel(job_id: str) -> Dict[str, Any]:
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    if job["status"] == "queued":
        job["status"] = "cancelled"
    elif job["status"] == "running" and job.get("handle") is not None:
        job["handle"].cancel()
    return _view(job_id)
