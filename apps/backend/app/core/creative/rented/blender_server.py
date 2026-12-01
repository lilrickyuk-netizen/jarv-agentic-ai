"""
JAI's Blender service on a rented GPU (1 December 2026, Richard: "blender etc must use the rented gpu").

Blender 4.5 LTS (GPL) renders a project folder JAI sends: the folder as it is in the mission's workspace (a .blend file
and its textures, or a Python script that builds the scene), run headless with Blender's own command-line arguments,
Cycles on the GPU (OptiX, else CUDA; set before the file loads and again as each render starts, so a scene saved for the
CPU still renders on the card), EEVEE through the card's own OpenGL.

  GET  /health                 {"status": "ok"|"loading"|"error", "version", "busy", "queued", "error"}
  POST /jobs                   {"job_id", "project" (a .tar.gz of the folder, base64), "args" (Blender's arguments
                               after -b, for example ["scene.blend", "-a"] or ["-P", "build.py"]), "output" (the file
                               the render writes, relative to the folder)}
  GET  /jobs/{job_id}          {"status": queued|running|finished|failed|cancelled, "phase", "progress", "seconds",
                                "facts", "error", "log_tail"}
  GET  /jobs/{job_id}/file     the rendered file
  DELETE /jobs/{job_id}        stop it

With BLENDER_TOKEN set (RunPod's proxy makes the port public) every request needs "Authorization: Bearer <token>".
"""
from __future__ import annotations

import base64
import collections
import hmac
import io
import json
import logging
import os
import queue
import re
import subprocess
import tarfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Deque, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("jai-blender")
logging.basicConfig(level=logging.INFO)

BLENDER = os.environ.get("BLENDER_BIN", "blender")
DATA = Path(os.environ.get("BLENDER_DATA", "/data"))
TOKEN = os.environ.get("BLENDER_TOKEN", "")
JOBS_KEPT = 20
LOG_LINES = 60
# Cycles on the card: OptiX first (RTX cards), else CUDA; every scene loaded and every render started is set to the GPU.
GPU_SETUP = """
import bpy
from bpy.app.handlers import persistent
def _jai_gpu():
    try:
        prefs = bpy.context.preferences.addons['cycles'].preferences
    except Exception as exc:
        print('JAI_GPU none', exc)
        return None
    for kind in ('OPTIX', 'CUDA'):
        try:
            prefs.compute_device_type = kind
            prefs.get_devices()
            found = [d for d in prefs.devices if d.type == kind]
        except Exception as exc:
            print('JAI_GPU', kind, 'failed', exc)
            continue
        if found:
            for d in prefs.devices:
                d.use = d.type == kind
            print('JAI_GPU', kind, [d.name for d in found])
            return kind
    print('JAI_GPU none')
    return None
_JAI_KIND = _jai_gpu()
def _jai_scene(scene):
    if _JAI_KIND and hasattr(scene, 'cycles'):
        scene.cycles.device = 'GPU'
@persistent
def _jai_load(*_):
    for scene in bpy.data.scenes:
        _jai_scene(scene)
@persistent
def _jai_render(scene, *_):
    _jai_scene(scene)
bpy.app.handlers.load_post.append(_jai_load)
bpy.app.handlers.render_init.append(_jai_render)
_jai_load()
"""

_state: Dict[str, Any] = {"status": "loading", "error": None, "version": None}
_jobs: Dict[str, Dict[str, Any]] = {}
_order: Deque[str] = collections.deque(maxlen=JOBS_KEPT)
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_current: Dict[str, Any] = {"job": None, "process": None}

app = FastAPI(title="JAI Blender")


class Job(BaseModel):
    job_id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")
    project: str
    args: List[str] = Field(min_length=1, max_length=200)
    output: str = Field(min_length=1, max_length=400)


def _authorised(request: Request) -> None:
    if TOKEN and not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {TOKEN}"):
        raise HTTPException(401, "a token is needed")


def _inside(base: Path, relative: str) -> Path:
    """A path in the job's folder; anything outside it (absolute, .., a drive) is refused."""
    rel = PurePosixPath(relative.replace("\\", "/").lstrip("/"))
    if relative.replace("\\", "/").startswith("/") or ".." in rel.parts or ":" in relative[:3]:
        raise ValueError(f"{relative} is outside the project folder")
    return base / rel


def unpack(data: bytes, into: Path) -> None:
    """The project's .tar.gz into its folder: only plain files and folders, every one inside it."""
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not (member.isfile() or member.isdir()):
                raise ValueError(f"{member.name} is not a plain file or folder")
            target = _inside(into, member.name)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, open(target, "wb") as sink:
                sink.write(source.read())


def command(args: List[str]) -> List[str]:
    """Blender in the background with the GPU set first; the job's own -b or --background is dropped (one is enough)."""
    rest = [a for a in args if a not in ("-b", "--background")]
    if rest and Path(rest[0]).name.lower() == "blender":
        rest = rest[1:]
    return [BLENDER, "-b", "-noaudio", "--python-expr", GPU_SETUP, *rest]


def _probe(path: Path) -> Dict[str, Any]:
    facts: Dict[str, Any] = {"output_exists": path.is_file(), "size_bytes": path.stat().st_size if path.is_file() else 0}
    if not facts["output_exists"]:
        return facts
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
        found = json.loads(out.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return facts
    streams = found.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    facts.update(width=video.get("width"), height=video.get("height"),
                 streams=sorted({s.get("codec_type") for s in streams if s.get("codec_type")}))
    try:
        facts["duration_seconds"] = round(float((found.get("format") or {}).get("duration")), 2)
    except (TypeError, ValueError):
        pass
    return facts


def _run(job_id: str) -> None:
    job = _jobs[job_id]
    if job["status"] == "cancelled":
        return
    folder = DATA / "jobs" / job_id / "project"
    job.update(status="running", phase="unpacking the project", started=time.time())
    try:
        unpack(base64.b64decode(job.pop("project")), folder)
        output = _inside(folder, job["output"])
        output.parent.mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError, tarfile.TarError) as exc:
        job.update(status="failed", error=f"the project could not be unpacked: {exc}", seconds=0)
        return
    log: Deque[str] = collections.deque(maxlen=LOG_LINES)
    job["log_tail"] = log
    job["phase"] = "rendering"
    try:
        # Blender takes its working folder from $PWD, not from the process: relative paths (-P build.py) need both.
        process = subprocess.Popen(command(job["args"]), cwd=folder, env={**os.environ, "PWD": str(folder)},
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    except OSError as exc:
        job.update(status="failed", error=f"Blender did not start: {exc}")
        return
    _current["process"] = process
    for line in process.stdout:
        line = line.rstrip()
        log.append(line[:400])
        frame = re.search(r"\bFra:(\d+)", line)
        if frame:
            job["phase"] = f"rendering frame {frame.group(1)}"
        if line.startswith("JAI_GPU"):
            job["gpu"] = line[8:].strip()
    code = process.wait()
    _current["process"] = None
    job["seconds"] = round(time.time() - job["started"], 1)
    job["log_tail"] = list(log)
    if job["status"] == "cancelled":
        return
    job["facts"] = _probe(output)
    if code == 0 and job["facts"]["output_exists"] and job["facts"]["size_bytes"] > 0:
        job.update(status="finished", phase="done", file=str(output))
    else:
        job.update(status="failed", error=(f"Blender exited with {code}" if code else
                                           f"Blender finished but wrote no {job['output']} in the project folder"))


def _worker() -> None:
    while True:
        job_id = _queue.get()
        _current["job"] = job_id
        try:
            _run(job_id)
        except Exception as exc:  # noqa: BLE001 - the job fails with the reason; the service keeps going
            logger.exception("job %s failed", job_id)
            _jobs[job_id].update(status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
        finally:
            _current["job"] = None


def _start() -> None:
    try:
        out = subprocess.run([BLENDER, "-b", "--version"], capture_output=True, text=True, timeout=120)
        version = (out.stdout or "").splitlines()[0].strip() if out.stdout else ""
        if out.returncode != 0 or not version.startswith("Blender"):
            raise RuntimeError((out.stderr or out.stdout or "no output")[-300:])
        _state.update(status="ok", version=version)
    except Exception as exc:  # noqa: BLE001
        _state.update(status="error", error=f"Blender did not run: {exc}"[:500])
    threading.Thread(target=_worker, daemon=True).start()


@app.on_event("startup")
def _on_start() -> None:
    threading.Thread(target=_start, daemon=True).start()


@app.get("/health")
def health(request: Request) -> Dict[str, Any]:
    _authorised(request)
    return {"status": _state["status"], "version": _state["version"], "error": _state["error"],
            "busy": _current["job"], "queued": _queue.qsize()}


@app.post("/jobs")
def submit(job: Job, request: Request) -> Dict[str, Any]:
    _authorised(request)
    if _state["status"] != "ok":
        raise HTTPException(503, f"Blender is {_state['status']}: {_state['error'] or ''}")
    try:
        _inside(Path("/x"), job.output)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    with _lock:
        if job.job_id in _jobs:
            return {"job_id": job.job_id, "status": _jobs[job.job_id]["status"]}
        _jobs[job.job_id] = {"status": "queued", "phase": "queued", "args": list(job.args), "output": job.output,
                             "project": job.project, "queued_at": time.time()}
        _order.append(job.job_id)
        for old in list(_jobs):
            if old not in _order:
                _jobs.pop(old, None)
    _queue.put(job.job_id)
    return {"job_id": job.job_id, "status": "queued"}


@app.get("/jobs/{job_id}")
def view(job_id: str, request: Request) -> JSONResponse:
    _authorised(request)
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    shown = {k: v for k, v in job.items() if k in ("status", "phase", "seconds", "facts", "error", "gpu")}
    shown["log_tail"] = list(job.get("log_tail") or [])
    return JSONResponse(shown)


@app.get("/jobs/{job_id}/file")
def file(job_id: str, request: Request) -> FileResponse:
    _authorised(request)
    job = _jobs.get(job_id)
    if job is None or job.get("status") != "finished":
        raise HTTPException(404, f"no finished file for {job_id}")
    return FileResponse(job["file"])


@app.delete("/jobs/{job_id}")
def cancel(job_id: str, request: Request) -> Dict[str, Any]:
    _authorised(request)
    job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(404, f"no job {job_id}")
    job["status"] = "cancelled"
    process = _current.get("process")
    if _current.get("job") == job_id and process is not None:
        process.terminate()
    return {"job_id": job_id, "status": "cancelled"}
