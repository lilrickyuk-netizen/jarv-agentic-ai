"""
JAI Backend - Video clips with WanGP (30 November 2026, Richard: "we are upgrading, giving JAI different capabilities,
not replacing"; "I don't care how long it takes").

A clip (text-to-video, image-to-video from a start image, or a talking clip from a photo and a voice) is made on
Richard's GPU by JAI's WanGP service (services/wangp: deepbeepmeep/Wan2GP behind a small API) and runs like a render
(creative/render_jobs): no AI while it renders, the mission paused, the watcher (check_renders, every 30 seconds)
collecting it, the mission carrying on with its facts.

The 6 GB card is shared: the clip switches the image generator (ComfyUI) and the natural voice (Chatterbox) off, starts
WanGP, and when the clip is collected (or fails, or the mission is cancelled) stops WanGP and switches the voice back
on. An image asked for while a clip renders is refused with the reason; the image generator starts again for the next
image as it always does.

WanGP's licence (WanGP Community License 2.0): free for private and internal use, including client work; its videos may
be used, published and sold; a video sold as a product on its own needs a "Made with WanGP" credit. WanGP may not be
sold or offered as a paid service: it stays inside JAI, never in a product JAI builds for sale. Every clip's line in
ASSET_LICENCES.md names WanGP and its model, as WanGP's terms ask.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

import httpx

logger = logging.getLogger(__name__)

SERVICE = "wangp"
BUSY_KEY = "wangp:busy"                 # the mission whose clip has the GPU
WAKE_SECONDS = 600.0                    # WanGP loads its runtime when it starts (models load on a job's first use)
INPUT_LIMIT = 200_000_000               # a start image or a voice handed to a clip
ENGINE = "WanGP (deepbeepmeep/Wan2GP, WanGP Community License 2.0)"
# The models to start with on a 6 GB card (WanGP model ids; any other WanGP model may be named, the service checks it).
SUGGESTED = {
    "ti2v_2_2": "Wan 2.2 TI2V 5B: text or a start image to video, up to 720p",
    "t2v_1.3B": "Wan 2.1 1.3B: text to video, 480p, the lightest",
    "vace_1.3B": "Wan 2.1 VACE 1.3B: video guided by references and controls",
    "infinitetalk": "InfiniteTalk: a talking person from a photo and a voice",
    "longcat_avatar_v1_6": "LongCat Avatar 1.6: one or two people speaking from a photo and a voice",
}


class ClipUnavailable(RuntimeError):
    """The clip could not be started (the service is not installed, the GPU is busy, a refusal)."""


def wangp_url() -> str:
    from app.core.config import settings

    return str(getattr(settings, "WANGP_URL", "") or "").rstrip("/")


async def _redis():
    from app.core.redis import get_redis

    return await get_redis()


async def busy_with() -> Optional[str]:
    """The mission whose clip has the GPU, or None."""
    try:
        value = await (await _redis()).get(BUSY_KEY)
    except Exception:  # noqa: BLE001 - no record: nothing holds the GPU
        return None
    return value.decode() if isinstance(value, bytes) else value


async def _answers(client: httpx.AsyncClient, base: str) -> Optional[Dict[str, Any]]:
    try:
        answer = await client.get(f"{base}/health", timeout=5.0)
        return answer.json() if answer.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def take_gpu(client: httpx.AsyncClient, base: str, wait_seconds: float = WAKE_SECONDS) -> Dict[str, Any]:
    """Free the card for WanGP and start it: the image generator off (refused while it is making an image), the
    natural voice off, WanGP on and answering. Returns {"voice_paused": bool}."""
    from app.core.creative import images
    from app.core.ops import docker_ops

    ops = docker_ops.get_docker_ops()
    if not ops.available:
        raise ClipUnavailable("JAI cannot switch its services on this computer, so the video-clip engine (WanGP) "
                              "cannot be started.")
    if await (await _redis()).get(images.BUSY_KEY):
        raise ClipUnavailable("JAI's GPU is making an image right now. Start the clip again in a minute or two.")
    try:
        if any(c.service == "comfyui" and c.state == "running" for c in await ops.containers()):
            await ops.switch("comfyui", False)
    except (docker_ops.OpsRefused, docker_ops.OpsUnavailable) as exc:
        logger.warning(f"the image generator could not be switched off for a clip: {exc}")
    voice_paused = await images.pause_voice()
    try:
        await ops.switch(SERVICE, True)
    except (docker_ops.OpsRefused, docker_ops.OpsUnavailable) as exc:
        if voice_paused:
            await images.resume_voice()
        raise ClipUnavailable(f"The video-clip engine (WanGP) could not be started: {exc}") from exc
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        health = await _answers(client, base)
        if health and health.get("status") == "ok":
            return {"voice_paused": voice_paused}
        if health and health.get("status") == "error":
            await give_gpu_back({"voice_paused": voice_paused})
            raise ClipUnavailable(f"WanGP could not load: {health.get('error')}")
        await asyncio.sleep(3.0)
    await give_gpu_back({"voice_paused": voice_paused})
    raise ClipUnavailable(f"WanGP did not answer within {int(wait_seconds)} seconds of starting.")


async def give_gpu_back(job: Dict[str, Any]) -> None:
    """WanGP off and the natural voice back on (if the clip switched it off); the GPU is free again."""
    from app.core.creative import images
    from app.core.ops import docker_ops

    try:
        await docker_ops.get_docker_ops().switch(SERVICE, False)
    except (docker_ops.OpsRefused, docker_ops.OpsUnavailable) as exc:
        logger.warning(f"the video-clip engine could not be switched off: {exc}")
    if job.get("voice_paused"):
        await images.resume_voice()
    try:
        await (await _redis()).delete(BUSY_KEY)
    except Exception as exc:  # noqa: BLE001
        logger.info(f"clip GPU hold not cleared: {exc}")


def _b64(container_path: Optional[str], what: str) -> Optional[str]:
    if not container_path:
        return None
    path = Path(container_path)
    if not path.is_file():
        raise ClipUnavailable(f"The {what} {container_path} is not in the workspace.")
    if path.stat().st_size > INPUT_LIMIT:
        raise ClipUnavailable(f"The {what} is larger than {INPUT_LIMIT // 1_000_000} MB.")
    return base64.b64encode(path.read_bytes()).decode()


async def start(*, task_id: Optional[UUID], host_root: str, output_host: str, request: Dict[str, Any],
                image_container: Optional[str] = None, audio_container: Optional[str] = None,
                client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """Start one clip and keep it on the mission as its render (render_jobs): {"success", "job_id", "next"} or
    {"success": False, "error"}."""
    from app.core.creative import render_jobs

    if task_id is None:
        return {"success": False, "error": "make_video_clip needs a mission to pause and resume."}
    base = wangp_url()
    if not base:
        return {"success": False, "error": "JAI's video-clip engine (WanGP) is turned off on this computer."}
    current = render_jobs.rendering(await render_jobs._meta(task_id) or {})
    if current is not None:
        return render_jobs._already(current["job_id"], str(current.get("status")))
    holder = await busy_with()
    if holder and holder != str(task_id):
        return {"success": False, "error": f"JAI's GPU is making a clip for another mission ({holder[:8]}); one clip "
                                           "at a time on the 6 GB card. Start this one when that clip has finished."}
    job_id = f"clip-{str(task_id)[:8]}-{uuid4().hex[:8]}"
    try:
        body = {"job_id": job_id, **{k: v for k, v in request.items() if v not in (None, "", {})},
                "image": _b64(image_container, "start image"), "audio": _b64(audio_container, "voice"),
                "image_name": Path(image_container).name if image_container else None,
                "audio_name": Path(audio_container).name if audio_container else None}
    except ClipUnavailable as exc:
        return {"success": False, "error": str(exc)}
    owned = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0))
    await (await _redis()).set(BUSY_KEY, str(task_id))
    held: Dict[str, Any] = {}
    try:
        held = await take_gpu(client, base)
        answer = await client.post(f"{base}/jobs", json={k: v for k, v in body.items() if v is not None})
        if answer.status_code != 200:
            raise ClipUnavailable(f"WanGP refused the clip: {answer.status_code} {answer.text[:400]}")
        view = answer.json()
    except (ClipUnavailable, httpx.HTTPError) as exc:
        await give_gpu_back(held)
        return {"success": False, "error": str(exc) if isinstance(exc, ClipUnavailable) else
                f"The video-clip engine could not be reached ({type(exc).__name__})."}
    finally:
        if owned:
            await client.aclose()
    job = {"job_id": job_id, "kind": "clip", "service": SERVICE, "model_type": request.get("model_type"),
           "prompt": str(request.get("prompt") or "")[:500], "command": f"WanGP {request.get('model_type')}",
           "output": output_host, "outputs": [output_host], "renders": 1, "status": view.get("status"),
           "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "host_root": host_root,
           "voice_paused": bool(held.get("voice_paused"))}
    await render_jobs._mark(task_id, job)
    return {"success": True, "job_id": job_id, "status": view.get("status"), "engine": ENGINE,
            "next": ("The clip is rendering on JAI's GPU with no AI (WanGP; it can take many minutes). Stop now: end "
                     "your turn with your report and the clip's requirement open (`R<n>: open — rendering, job "
                     f"{job_id}`). The mission pauses and comes back to you with the clip's facts when it ends.")}


async def view(job: Dict[str, Any], client: httpx.AsyncClient) -> Optional[Dict[str, Any]]:
    """The clip as the render watcher reads a render (render_jobs.check_once): None when the service did not answer
    this time; otherwise its status, and when it has ended its facts, the file saved in the workspace and the GPU
    given back."""
    from app.core.workspaces import fs_inspector

    base = wangp_url()
    try:
        answer = await client.get(f"{base}/jobs/{job['job_id']}")
    except httpx.HTTPError:
        return None
    if answer.status_code == 404:
        await give_gpu_back(job)
        return {"status": "failed", "facts": {"kind": "clip", "output": job.get("output"), "error": (
            "The video-clip engine no longer knows this clip (it was restarted while it rendered).")}}
    if answer.status_code != 200:
        return None
    state = answer.json()
    if state.get("status") in ("queued", "running"):
        progress = state.get("progress")
        return {"status": state["status"], "step": f"{state.get('phase') or 'working'}"
                + (f" {progress}%" if progress is not None else "")}
    facts: Dict[str, Any] = {"kind": "clip", "engine": ENGINE, "model_type": job.get("model_type"),
                             "output": job.get("output"), "error": state.get("error"),
                             "log_tail": list(state.get("log_tail") or []), "seconds": state.get("seconds")}
    status = state.get("status")
    if status == "finished":
        try:
            got = await client.get(f"{base}/jobs/{job['job_id']}/file", timeout=httpx.Timeout(300.0, connect=5.0))
            saved = fs_inspector.write_bytes(str(job.get("output") or ""), got.content, overwrite=True) \
                if got.status_code == 200 else None
        except httpx.HTTPError:
            return None  # collected again in 30 seconds; the clip waits on the service
        if saved is None or not (saved.accessible and saved.exists):
            status = "failed"
            facts["error"] = ("The clip was made but could not be saved in the workspace: "
                              + (saved.reason if saved is not None else f"HTTP {got.status_code}"))
        else:
            facts.update({k: v for k, v in (state.get("facts") or {}).items()
                          if k in ("output_exists", "size_bytes", "width", "height", "duration_seconds", "streams")})
            facts["exit_code"] = 0
    await give_gpu_back(job)
    return {"status": "finished" if status == "finished" else status or "failed", "facts": facts,
            "exit_code": 0 if status == "finished" else 1, "seconds": state.get("seconds"),
            "ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


async def cancel(job: Dict[str, Any], client: Optional[httpx.AsyncClient] = None) -> bool:
    """Stop a cancelled mission's clip and give the GPU back."""
    owned = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    try:
        answer = await client.delete(f"{wangp_url()}/jobs/{job['job_id']}")
        stopped = answer.status_code == 200
    except httpx.HTTPError:
        stopped = False
    finally:
        if owned:
            await client.aclose()
    await give_gpu_back(job)
    return stopped


async def stop_if_idle() -> Dict[str, Any]:
    """WanGP running with no clip holding the GPU (a restart, a crash between steps) is stopped (Celery beat), so the
    card goes back to the image generator and the voice."""
    from app.core.ops import docker_ops

    ops = docker_ops.get_docker_ops()
    if not ops.available:
        return {"stopped": False, "reason": "container operations are not configured"}
    try:
        if not any(c.service == SERVICE and c.state == "running" for c in await ops.containers()):
            return {"stopped": False, "reason": "not running"}
        if await busy_with():
            return {"stopped": False, "reason": "making a clip"}
        await ops.switch(SERVICE, False)
    except (docker_ops.OpsRefused, docker_ops.OpsUnavailable) as exc:
        return {"stopped": False, "reason": str(exc)}
    logger.warning("Stopped the video-clip engine: running with no clip")
    return {"stopped": True, "reason": "running with no clip"}


def licence_entry(path: str, model_type: str, prompt: str) -> str:
    return (f"\n- `{path}`: video clip made with WanGP ({model_type}) on JAI's own GPU, "
            f"{datetime.now(timezone.utc).date().isoformat()}. WanGP Community License 2.0: free for this use; the "
            f"clip may be published and sold, with \"Made with WanGP\" when sold on its own. Prompt: "
            f"{' '.join((prompt or '').split())[:300]}\n")
