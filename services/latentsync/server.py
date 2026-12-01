"""
JAI's lip-sync service: ByteDance's LatentSync 1.6 (code Apache-2.0, weights CreativeML OpenRAIL++) behind a small HTTP
API, run on a GPU rented for each clip (1 December 2026, Richard: talking clips made from one photo "really bad
quality", "still unusable"; so real footage of him, with only the mouth made again to match a new voice).

LatentSync keeps every frame of the footage and regenerates the lower face at 512x512, then puts it back into the
full-resolution frame; a voice longer than the footage plays the footage forwards and backwards.

Face finding: LatentSync's own detector is InsightFace's buffalo_l, whose pretrained models are "for non-commercial
research only", and Richard's clips are for his businesses. This service uses Google's MediaPipe Face Mesh
(Apache-2.0) instead: LatentSync aligns each face from three points (the centre of each eyebrow and of the nose), and
MEDIAPIPE_POINTS are the Face Mesh points whose mean lands on InsightFace's points, fitted on 66 frames of Richard's own
videos (median error 3 to 5% of the eyebrow distance). Each frame's face is found afresh; LatentSync smooths the
alignment from frame to frame itself.

  GET  /health                 {"status": "ok"|"loading"|"error", "busy", "queued", "error"}
  POST /jobs                   {"job_id", "video", "video_name", "audio", "audio_name", "steps", "guidance", "seed"}:
                               video (footage of the speaker) and audio (the new voice) as base64
  GET  /jobs/{job_id}          {"status": queued|running|finished|failed|cancelled, "phase", "progress", "seconds",
                                "file", "facts", "error", "log_tail"}
  GET  /jobs/{job_id}/file     the finished video
  DELETE /jobs/{job_id}        cancel a queued job (a running one finishes: LatentSync has no stop)

With LATENTSYNC_TOKEN set (the rented GPU, whose port RunPod's proxy makes public) every request needs
"Authorization: Bearer <token>". Run from LatentSync's own folder (its configs and checkpoints are relative paths).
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
from typing import Any, Deque, Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("jai-latentsync")
logging.basicConfig(level=logging.INFO)

DATA = Path(os.environ.get("LATENTSYNC_DATA", "/data"))
TOKEN = os.environ.get("LATENTSYNC_TOKEN", "")
CONFIG = os.environ.get("LATENTSYNC_CONFIG", "configs/unet/stage2_512.yaml")
CHECKPOINT = os.environ.get("LATENTSYNC_CHECKPOINT", "checkpoints/latentsync_unet.pt")
JOBS_KEPT = 20
LOG_LINES = 60
# MediaPipe Face Mesh points standing in for InsightFace's (the mean of each list): the eyebrow on the image's left,
# the eyebrow on its right, the nose centre.
MEDIAPIPE_POINTS = ([52, 66, 223, 105, 65], [282, 295, 443], [4])
# Where LatentSync reads them in InsightFace's 106-point layout (latentsync/utils/image_processor.py).
INSIGHTFACE_SLOTS = ([43, 48, 49, 50, 51], [101, 102, 103, 104, 105], [74, 77, 83, 86])

_state: Dict[str, Any] = {"status": "loading", "error": None, "pipeline": None, "config": None}
_jobs: Dict[str, Dict[str, Any]] = {}
_order: Deque[str] = collections.deque(maxlen=JOBS_KEPT)
_queue: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_current: Dict[str, Optional[str]] = {"job": None}


class FaceMeshDetector:
    """LatentSync's FaceDetector interface, (box, 106 landmarks) for an RGB frame, from MediaPipe Face Mesh."""

    def __init__(self, device: str = "cuda", mesh=None):
        if mesh is None:
            import mediapipe as mp

            # every frame found afresh: Face Mesh's tracking mode kept a stale face across a cut in Richard's footage
            mesh = mp.solutions.face_mesh.FaceMesh(static_image_mode=True, max_num_faces=1, refine_landmarks=False,
                                                   min_detection_confidence=0.5)
        self.mesh = mesh

    def __call__(self, frame, threshold: float = 0.5):
        import numpy as np

        h, w = frame.shape[:2]
        found = self.mesh.process(np.ascontiguousarray(frame))
        if not getattr(found, "multi_face_landmarks", None):
            return None, None
        pts = np.array([[p.x * w, p.y * h] for p in found.multi_face_landmarks[0].landmark], dtype=np.float32)
        lmk = np.zeros((106, 2), dtype=np.float32)
        for points, slots in zip(MEDIAPIPE_POINTS, INSIGHTFACE_SLOTS):
            lmk[list(slots)] = pts[list(points)].mean(axis=0)
        x1, y1 = np.maximum(pts.min(axis=0), 0)
        x2, y2 = np.minimum(pts.max(axis=0), [w, h])
        if x2 - x1 < 50 or y2 - y1 < 50:  # as LatentSync's own detector, too small a face is no face
            return None, None
        return (int(x1), int(y1), int(x2), int(y2)), np.round(lmk).astype(np.int_)


def _use_face_mesh() -> None:
    """LatentSync's image processor builds its FaceDetector per clip: it gets this one, never InsightFace's."""
    import latentsync.utils.face_detector as detector
    import latentsync.utils.image_processor as processor

    detector.FaceDetector = FaceMeshDetector
    processor.FaceDetector = FaceMeshDetector


class _Progress:
    """LatentSync's tqdm bars (faces aligned, inference batches, faces restored) read as the job's progress."""

    SPANS = {"align": ("finding the face", 0, 20), "infer": ("lip-syncing", 20, 90),
             "restore": ("putting the face back", 90, 100)}

    def __init__(self, iterable=None, desc: str = "", total: Optional[int] = None, **_):
        self.iterable = iterable
        self.total = total if total is not None else (len(iterable) if hasattr(iterable, "__len__") else None)
        self.kind = "infer" if "inference" in (desc or "") else (
            "restore" if _current.get("phase") in ("align", "infer") else "align")
        _current["phase"] = self.kind

    def __iter__(self):
        phase, low, high = self.SPANS[self.kind]
        job = _jobs.get(_current.get("job") or "")
        for n, item in enumerate(self.iterable):
            if job is not None and self.total:
                job.update(phase=phase, progress=int(low + (high - low) * n / self.total))
            yield item


def pipeline():
    """LatentSync's pipeline, loaded once (UNet, VAE, Whisper tiny), with the face finder replaced."""
    if _state["pipeline"] is None:
        import torch
        from diffusers import AutoencoderKL, DDIMScheduler
        from omegaconf import OmegaConf

        _use_face_mesh()
        import latentsync.pipelines.lipsync_pipeline as lipsync
        from latentsync.models.unet import UNet3DConditionModel
        from latentsync.whisper.audio2feature import Audio2Feature

        lipsync.tqdm = type("tqdm_module", (), {"tqdm": _Progress})
        config = OmegaConf.load(CONFIG)
        dtype = torch.float16 if torch.cuda.get_device_capability()[0] > 7 else torch.float32
        whisper = "checkpoints/whisper/tiny.pt" if config.model.cross_attention_dim == 384 else \
            "checkpoints/whisper/small.pt"
        audio = Audio2Feature(model_path=whisper, device="cuda", num_frames=config.data.num_frames,
                              audio_feat_length=config.data.audio_feat_length)
        vae = AutoencoderKL.from_pretrained("stabilityai/sd-vae-ft-mse", torch_dtype=dtype)
        vae.config.scaling_factor, vae.config.shift_factor = 0.18215, 0
        unet, _ = UNet3DConditionModel.from_pretrained(OmegaConf.to_container(config.model), CHECKPOINT, device="cpu")
        pipe = lipsync.LipsyncPipeline(vae=vae, audio_encoder=audio, unet=unet.to(dtype=dtype),
                                       scheduler=DDIMScheduler.from_pretrained("configs")).to("cuda")
        _state.update(pipeline=pipe, config=config, dtype=dtype)
    return _state["pipeline"]


def probe(path: Path) -> Dict[str, Any]:
    """The finished clip as ffprobe reads it: size, width, height, length and its streams."""
    facts: Dict[str, Any] = {"output_exists": path.is_file(),
                             "size_bytes": path.stat().st_size if path.is_file() else 0}
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
                             capture_output=True, text=True, timeout=120, check=True)
        data = json.loads(out.stdout or "{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        facts.update(width=video.get("width"), height=video.get("height"),
                     duration_seconds=round(float((data.get("format") or {}).get("duration") or 0), 3),
                     streams=sorted({str(s.get("codec_type")) for s in streams}))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        facts["probe_error"] = f"{type(exc).__name__}: {exc}"[:300]
    return facts


def _save(folder: Path, name: str, value: str, given: Optional[str], default: str) -> Path:
    path = folder / (name + (Path(given or "").suffix or default))
    path.write_bytes(base64.b64decode(value))
    return path


def _run(job_id: str) -> None:
    job = _jobs[job_id]
    if job["status"] == "cancelled":
        return
    req: JobRequest = job.pop("request")
    folder = DATA / "jobs" / job_id
    folder.mkdir(parents=True, exist_ok=True)
    job.update(status="running", started=time.time(), phase="loading LatentSync", progress=0)
    try:
        import torch

        video = _save(folder, "footage", req.video, req.video_name, ".mp4")
        audio = _save(folder, "voice", req.audio, req.audio_name, ".wav")
        pipe = pipeline()
        config = _state["config"]
        if req.seed is not None:
            torch.manual_seed(int(req.seed))
        out = folder / "clip.mp4"
        _current.update(job=job_id, phase=None)
        pipe(video_path=str(video), audio_path=str(audio), video_out_path=str(out),
             num_frames=config.data.num_frames, num_inference_steps=req.steps, guidance_scale=req.guidance,
             weight_dtype=_state["dtype"], width=config.data.resolution, height=config.data.resolution,
             mask_image_path=config.data.mask_image_path, temp_dir=str(folder / "temp"))
        if not out.is_file():
            raise RuntimeError("LatentSync made no file")
        shutil.rmtree(folder / "temp", ignore_errors=True)
        job.update(status="finished", file=str(out), facts=probe(out), progress=100, phase="done")
    except Exception as exc:  # noqa: BLE001 - the job fails with the reason; the service goes on
        logger.exception("job %s failed", job_id)
        reason = f"{type(exc).__name__}: {exc}"[:1500]
        if "Face not detected" in reason:
            reason = ("No face was found in some frames of the footage: LatentSync needs the speaker's face in "
                      "every frame (" + reason + ")")
        job.update(status="failed", error=reason)
    finally:
        _current.update(job=None, phase=None)
        job["seconds"] = round(time.time() - job.get("started", time.time()), 1)


def _worker() -> None:
    try:
        pipeline()
        _state["status"] = "ok"
        logger.info("LatentSync is loaded")
    except Exception as exc:  # noqa: BLE001 - reported by /health, the jobs refuse
        logger.exception("LatentSync could not be loaded")
        _state["status"], _state["error"] = "error", f"{type(exc).__name__}: {exc}"[:500]
    while True:
        job_id = _queue.get()
        try:
            _run(job_id)
        finally:
            _queue.task_done()


class JobRequest(BaseModel):
    job_id: str = Field(..., min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    model_type: str = Field("latentsync_1_6", max_length=60)
    video: str = Field(..., min_length=8)        # base64: footage of the speaker
    video_name: Optional[str] = None
    audio: str = Field(..., min_length=8)        # base64: the new voice
    audio_name: Optional[str] = None
    steps: int = Field(20, ge=5, le=50)
    guidance: float = Field(1.5, ge=1.0, le=3.0)
    seed: Optional[int] = 1247


app = FastAPI(title="JAI lip sync (LatentSync)", docs_url=None, redoc_url=None, openapi_url=None)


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
            "engine": "LatentSync 1.6 (bytedance/LatentSync), faces found by MediaPipe Face Mesh"}


@app.post("/jobs")
async def submit(req: JobRequest) -> Dict[str, Any]:
    if _state["status"] != "ok":
        why = f": {_state['error']}" if _state["error"] else ""
        raise HTTPException(503, f"LatentSync is {_state['status']}{why}")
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
            "phase": job.get("phase"), "progress": job.get("progress"), "seconds": job.get("seconds"),
            "error": job.get("error"), "file": Path(job["file"]).name if job.get("file") else None,
            "facts": job.get("facts") or {}, "log_tail": list(job["log"])[-30:]}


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
    return _view(job_id)
