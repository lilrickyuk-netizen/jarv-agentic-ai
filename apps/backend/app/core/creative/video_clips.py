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

With Richard's RunPod key set (1 December 2026), a clip runs instead on a GPU rented for that clip
(creative/runpod_gpu): nothing is switched on his computer, the image generator and the voice keep working, and the
rented GPU is given back when the clip is collected, fails or is cancelled.

WanGP's licence (WanGP Community License 2.0): free for private and internal use, including client work; its videos may
be used, published and sold; a video sold as a product on its own needs a "Made with WanGP" credit. WanGP may not be
sold or offered as a paid service: it stays inside JAI, never in a product JAI builds for sale. Every clip's line in
ASSET_LICENCES.md names WanGP and its model, as WanGP's terms ask.
"""
from __future__ import annotations

import asyncio
import base64
import json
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
RENTING_KEY = "wangp:renting"           # a GPU being rented for a clip, so two are never rented at once
WAKE_SECONDS = 600.0                    # WanGP loads its runtime when it starts (models load on a job's first use)
INPUT_LIMIT = 200_000_000               # a start image or a voice handed to a clip
# Footage for lip sync goes to the rented GPU through RunPod's proxy, which ends a request after 100 seconds: trimmed
# to the voice's length and re-encoded at 1080p it is a few tens of MB.
FOOTAGE_LIMIT = 60_000_000
LIPSYNC = "latentsync_1_6"
ENGINE = "WanGP (deepbeepmeep/Wan2GP, WanGP Community License 2.0)"
# The models to start with (WanGP model ids; any other WanGP model may be named, the service checks it). The first are
# for the rented 80-96 GB GPU, the rest for Richard's 6 GB card. Talking clips made from one photo (Magi Human,
# InfiniteTalk, LongCat Avatar) are not suggested: Richard found them "really bad quality" on 1 December; his talking
# clips are his own footage lip-synced by LatentSync.
SUGGESTED = {
    "t2v_2_2": "Wan 2.2 14B: text to video, 1280x720 (rented GPU)",
    "i2v_2_2": "Wan 2.2 14B: a start image to video, 1280x720 (rented GPU)",
    "latentsync_1_6": "LatentSync 1.6: real footage of a speaker (video) lip-synced to a new voice (audio), the face "
                      "and everything else kept as filmed (rented GPU)",
    "ti2v_2_2": "Wan 2.2 TI2V 5B: text or a start image to video, up to 720p",
    "t2v_1.3B": "Wan 2.1 1.3B: text to video, 480p, the lightest",
    "vace_1.3B": "Wan 2.1 VACE 1.3B: video guided by references and controls",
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


def _b64(container_path: Optional[str], what: str, limit: int = INPUT_LIMIT) -> Optional[str]:
    if not container_path:
        return None
    path = Path(container_path)
    if not path.is_file():
        raise ClipUnavailable(f"The {what} {container_path} is not in the workspace.")
    if path.stat().st_size > limit:
        if what == "footage":
            raise ClipUnavailable(f"The footage is larger than {limit // 1_000_000} MB, too large to send to the "
                                  "rented GPU in time. Trim it to the voice's length and re-encode it first, in the "
                                  "sandbox: ffmpeg -i <footage> -t <voice seconds + 1> -vf "
                                  "\"scale='if(gt(iw,ih),-2,1080)':'if(gt(iw,ih),1080,-2)'\" -r 25 -c:v libx264 "
                                  "-crf 20 -an <trimmed>.mp4 (the shorter side 1080)")
        raise ClipUnavailable(f"The {what} is larger than {limit // 1_000_000} MB.")
    return base64.b64encode(path.read_bytes()).decode()


def _body(job_id: str, request: Dict[str, Any], image_container: Optional[str],
          audio_container: Optional[str], video_container: Optional[str] = None) -> Dict[str, Any]:
    body = {"job_id": job_id, **{k: v for k, v in request.items() if v not in (None, "", {})},
            "image": _b64(image_container, "start image"), "audio": _b64(audio_container, "voice"),
            "video": _b64(video_container, "footage", FOOTAGE_LIMIT),
            "image_name": Path(image_container).name if image_container else None,
            "audio_name": Path(audio_container).name if audio_container else None,
            "video_name": Path(video_container).name if video_container else None}
    return {k: v for k, v in body.items() if v is not None}


# what each rented engine is called on the card and in the render's facts
ENGINES = {"wangp": ENGINE, "latentsync": "LatentSync 1.6 (ByteDance, Apache-2.0; weights OpenRAIL++)",
           "blender": "Blender 4.5 LTS (GPL), Cycles on the GPU"}
NAMES = {"wangp": "WanGP", "latentsync": "LatentSync", "blender": "Blender"}


def _ended(job: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    return {"kind": "clip", "engine": ENGINES.get(str(job.get("engine") or "wangp"), ENGINE), "model_type": job.get("model_type"), "output": job.get("output"),
            "error": state.get("error"), "log_tail": list(state.get("log_tail") or []), "seconds": state.get("seconds")}


async def _save(job: Dict[str, Any], state: Dict[str, Any], facts: Dict[str, Any], fetch) -> Optional[str]:
    """Save a finished clip in the workspace: its facts on success, the status ("finished" or "failed"), or None when
    the file could not be fetched this time (collected again in 30 seconds)."""
    from app.core.workspaces import fs_inspector

    try:
        got = await fetch()
        saved = fs_inspector.write_bytes(str(job.get("output") or ""), got.content, overwrite=True) \
            if got.status_code == 200 else None
    except httpx.HTTPError:
        return None
    if saved is None or not (saved.accessible and saved.exists):
        facts["error"] = ("The clip was made but could not be saved in the workspace: "
                          + (saved.reason if saved is not None else f"HTTP {got.status_code}"))
        return "failed"
    facts.update({k: v for k, v in (state.get("facts") or {}).items()
                  if k in ("output_exists", "size_bytes", "width", "height", "duration_seconds", "streams")})
    facts["exit_code"] = 0
    return "finished"


def _result(status: str, facts: Dict[str, Any], seconds: Any = None) -> Dict[str, Any]:
    return {"status": status, "facts": facts, "exit_code": 0 if status == "finished" else 1, "seconds": seconds,
            "ended_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


async def _start_rented(task_id: UUID, host_root: str, output_host: str, request: Dict[str, Any],
                        image_container: Optional[str], audio_container: Optional[str],
                        client: Optional[httpx.AsyncClient], video_container: Optional[str] = None,
                        engine: str = "wangp") -> Dict[str, Any]:
    """A clip on a GPU rented for it (creative/runpod_gpu): rented now, the clip posted by the watcher once the rented
    GPU's engine answers."""
    from app.core.creative import render_jobs, runpod_gpu

    current = await runpod_gpu.held()
    if current and current.get("task_id") not in (None, str(task_id)):
        return {"success": False, "error": f"JAI's rented GPU is making a clip for another mission "
                                           f"({str(current.get('task_id'))[:8]}); one rented clip at a time. Start "
                                           "this one when that clip has finished."}
    job_id = f"clip-{str(task_id)[:8]}-{uuid4().hex[:8]}"
    try:
        # checked now, sent when it answers
        _b64(image_container, "start image"), _b64(audio_container, "voice")
        _b64(video_container, "footage", FOOTAGE_LIMIT)
    except ClipUnavailable as exc:
        return {"success": False, "error": str(exc)}
    redis = await _redis()
    if not await redis.set(RENTING_KEY, str(task_id), nx=True, ex=300):
        return {"success": False, "error": "JAI is renting a GPU for another clip right now. Start this one in a "
                                           "minute or two."}
    owned = client is None
    client = client or httpx.AsyncClient()
    try:
        rented = await runpod_gpu.rent(client, job_id, engine=engine)
        current = await runpod_gpu.held() or {}
        await redis.set(runpod_gpu.POD_KEY, json.dumps({**current, "task_id": str(task_id)}))
    except runpod_gpu.RentRefused as exc:
        return {"success": False, "error": str(exc)}
    except httpx.HTTPError as exc:
        return {"success": False, "error": f"RunPod could not be reached ({type(exc).__name__}); no GPU was rented."}
    finally:
        await redis.delete(RENTING_KEY)
        if owned:
            await client.aclose()
    job = {"job_id": job_id, "kind": "clip", "service": SERVICE, "runner": "runpod", "pod_id": rented["pod_id"],
           "gpu": rented["gpu"], "cost_per_hour": rented["cost_per_hour"], "data_centre": rented["data_centre"],
           "model_type": request.get("model_type"), "prompt": str(request.get("prompt") or "")[:500],
           "request": {k: v for k, v in request.items() if v not in (None, "", {})},
           "image_container": image_container, "audio_container": audio_container, "engine": engine,
           "video_container": video_container,
           "command": (str(request.get("command_label") or "") or f"WanGP {request.get('model_type')}")
           + f" on a rented {rented['gpu']}", "output": output_host,
           "outputs": [output_host], "renders": 1, "status": "queued", "step": "starting the rented GPU",
           "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "host_root": host_root}
    await render_jobs._mark(task_id, job)
    return {"success": True, "job_id": job_id, "status": "queued", "engine": ENGINES.get(engine, ENGINE),
            "gpu": rented["gpu"],
            "cost_per_hour": rented["cost_per_hour"],
            "next": ("The clip is on a GPU rented for it (" + rented["gpu"] + f", ${rented['cost_per_hour']}/hr), with "
                     "no AI while it renders; the first rented clip also installs the video engine and downloads its "
                     "model, so it can take half an hour. Stop now: end your turn with your report and the clip's "
                     f"requirement open (`R<n>: open — rendering, job {job_id}`). The mission pauses and comes back "
                     "to you with the clip's facts when it ends; the GPU is given back then.")}


async def _view_rented(job: Dict[str, Any], client: httpx.AsyncClient) -> Optional[Dict[str, Any]]:
    """The watcher's read of a rented clip: the GPU starting, the engine installing or loading, the clip posted once it
    answers, followed, saved, and the GPU given back."""
    from app.core.creative import runpod_gpu

    pod_id = str(job.get("pod_id") or "")
    name = NAMES.get(str(job.get("engine") or "wangp"), "WanGP")
    facts = _ended(job, {})
    facts.update(gpu=job.get("gpu"), cost_per_hour=job.get("cost_per_hour"))

    async def fail(why: str, reason: Optional[str] = None) -> Dict[str, Any]:
        await runpod_gpu.give_back(client, pod_id, reason)
        facts["error"] = why
        return _result("failed", facts)

    rented = await runpod_gpu.held()
    if not rented or rented.get("pod_id") != pod_id:
        return await fail(await runpod_gpu.stopped_reason(pod_id) or (
            "JAI lost track of the rented GPU while the clip rendered; it was given back."))
    why = await runpod_gpu.over_limits(rented)
    if why:
        return await fail(why, why)
    state = await runpod_gpu.pod(client, pod_id)
    if state is None:
        return None
    if state.get("status") in ("EXITED", "ERROR", "TERMINATED"):
        return await fail(f"The rented GPU stopped ({state.get('status')}) before the clip was made.")
    if state.get("status") != "RUNNING":
        return {"status": "queued", "step": "starting the rented GPU"}
    base, headers = rented["base"], {"Authorization": f"Bearer {rented['token']}"}
    installing = {"status": "queued", "step": ("installing Blender on the rented GPU (the first time only)"
                                               if job.get("engine") == "blender" else
                                               "installing the video engine on the rented GPU (the first time only)")}
    try:
        answer = await client.get(f"{base}/jobs/{job['job_id']}", headers=headers, timeout=30.0)
    except httpx.HTTPError:
        return installing
    if answer.status_code == 401:
        return await fail("The rented GPU's engine refused JAI's token; it was given back.")
    unknown = answer.status_code == 404 and str(_json(answer).get("detail") or "").startswith("no job")
    if unknown:
        try:
            health = await client.get(f"{base}/health", headers=headers, timeout=30.0)
            ready = health.status_code == 200 and _json(health).get("status")
            if ready == "error":
                return await fail(f"{name} could not load on the rented GPU: {_json(health).get('error')}")
            if ready != "ok":
                return {"status": "queued", "step": f"loading {name} on the rented GPU"}
            if job.get("engine") == "blender":
                from app.core.creative import blender_render

                body = blender_render.body(job)
            else:
                body = _body(job["job_id"], dict(job.get("request") or {}), job.get("image_container"),
                             job.get("audio_container"), job.get("video_container"))
            sent = await client.post(f"{base}/jobs", headers=headers, json=body, timeout=90.0)
        except ClipUnavailable as exc:
            return await fail(str(exc))
        except httpx.HTTPError:
            return None
        if sent.status_code != 200:
            return await fail(f"{name} on the rented GPU refused the job: {sent.status_code} {sent.text[:400]}")
        return {"status": "running", "step": "sent to the rented GPU"}
    if answer.status_code != 200:
        return installing
    state = answer.json()
    if state.get("status") in ("queued", "running"):
        progress = state.get("progress")
        return {"status": "running", "step": f"{state.get('phase') or 'working'}"
                + (f" {progress}%" if progress is not None else "") + f" on a rented {job.get('gpu')}"}
    facts.update(_ended(job, state), gpu=job.get("gpu"), cost_per_hour=job.get("cost_per_hour"))
    status = state.get("status") or "failed"
    if status == "finished":
        saved = await _save(job, state, facts, lambda: client.get(
            f"{base}/jobs/{job['job_id']}/file", headers=headers, timeout=httpx.Timeout(300.0, connect=10.0)))
        if saved is None:
            return None
        status = saved
    await runpod_gpu.give_back(client, pod_id)
    minutes = (time.time() - float(rented.get("created") or time.time())) / 60
    facts["rented_minutes"] = round(minutes, 1)
    facts["rented_cost_usd"] = round(float(job.get("cost_per_hour") or 0) * minutes / 60, 2)
    return _result(status, facts, state.get("seconds"))


def _json(answer: httpx.Response) -> Dict[str, Any]:
    try:
        body = answer.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


async def start(*, task_id: Optional[UUID], host_root: str, output_host: str, request: Dict[str, Any],
                image_container: Optional[str] = None, audio_container: Optional[str] = None,
                client: Optional[httpx.AsyncClient] = None, video_container: Optional[str] = None) -> Dict[str, Any]:
    """Start one clip and keep it on the mission as its render (render_jobs): {"success", "job_id", "next"} or
    {"success": False, "error"}."""
    from app.core.creative import render_jobs, runpod_gpu

    if task_id is None:
        return {"success": False, "error": "make_video_clip needs a mission to pause and resume."}
    current = render_jobs.rendering(await render_jobs._meta(task_id) or {})
    if current is not None:
        return render_jobs._already(current["job_id"], str(current.get("status")))
    if str(request.get("model_type") or "").lower().startswith("latentsync"):
        if not (video_container and audio_container):
            return {"success": False, "error": "Lip sync (latentsync_1_6) needs video, footage of the speaker in this "
                                               "workspace, and audio, the voice to sync to it."}
        if not runpod_gpu.wanted():
            return {"success": False, "error": "Lip sync runs on a rented GPU only (LatentSync needs about 18 GB): "
                                               "Richard's RunPod key is not set, or CLIPS_RUNNER is local."}
        return await _start_rented(task_id, host_root, output_host, {**request, "model_type": LIPSYNC},
                                   image_container, audio_container, client, video_container, "latentsync")
    if video_container:
        return {"success": False, "error": "video (footage) is for lip sync only: model latentsync_1_6."}
    if runpod_gpu.wanted():
        return await _start_rented(task_id, host_root, output_host, request, image_container, audio_container, client)
    base = wangp_url()
    if not base:
        return {"success": False, "error": "JAI's video-clip engine (WanGP) is turned off on this computer."}
    holder = await busy_with()
    if holder and holder != str(task_id):
        return {"success": False, "error": f"JAI's GPU is making a clip for another mission ({holder[:8]}); one clip "
                                           "at a time on the 6 GB card. Start this one when that clip has finished."}
    job_id = f"clip-{str(task_id)[:8]}-{uuid4().hex[:8]}"
    try:
        body = _body(job_id, request, image_container, audio_container)
    except ClipUnavailable as exc:
        return {"success": False, "error": str(exc)}
    owned = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0))
    await (await _redis()).set(BUSY_KEY, str(task_id))
    held: Dict[str, Any] = {}
    try:
        held = await take_gpu(client, base)
        answer = await client.post(f"{base}/jobs", json=body)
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
    if job.get("runner") == "runpod":
        return await _view_rented(job, client)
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
    facts = _ended(job, state)
    status = state.get("status") or "failed"
    if status == "finished":
        saved = await _save(job, state, facts, lambda: client.get(
            f"{base}/jobs/{job['job_id']}/file", timeout=httpx.Timeout(300.0, connect=5.0)))
        if saved is None:
            return None  # collected again in 30 seconds; the clip waits on the service
        status = saved
    await give_gpu_back(job)
    return _result(status, facts, state.get("seconds"))


async def cancel(job: Dict[str, Any], client: Optional[httpx.AsyncClient] = None) -> bool:
    """Stop a cancelled mission's clip and give the GPU back (a rented one terminated)."""
    if job.get("runner") == "runpod":
        from app.core.creative import runpod_gpu

        owned = client is None
        client = client or httpx.AsyncClient()
        try:
            rented = await runpod_gpu.held()
            if rented and rented.get("pod_id") == job.get("pod_id"):
                try:
                    await client.delete(f"{rented['base']}/jobs/{job['job_id']}", timeout=20.0,
                                        headers={"Authorization": f"Bearer {rented['token']}"})
                except httpx.HTTPError:
                    pass
            return await runpod_gpu.give_back(client, job.get("pod_id"), "The mission was cancelled.")
        finally:
            if owned:
                await client.aclose()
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
    card goes back to the image generator and the voice; and every GPU JAI rented that no clip holds, or that is past
    its time or the day's cap, is terminated so nothing is left billing."""
    from app.core.creative import runpod_gpu

    try:
        rented = await runpod_gpu.sweep()
    except Exception as exc:  # noqa: BLE001 - tried again in 2 minutes
        rented = {"terminated": [], "reason": f"{type(exc).__name__}: {exc}"[:200]}
    return {**await _stop_local_if_idle(), "rented": rented}


async def _stop_local_if_idle() -> Dict[str, Any]:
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
    if str(model_type).lower().startswith("latentsync"):
        return (f"\n- `{path}`: Richard's own footage lip-synced to a voice by JAI with LatentSync 1.6 (ByteDance), "
                f"{datetime.now(timezone.utc).date().isoformat()}. Code Apache-2.0, weights CreativeML OpenRAIL++ "
                "(use allowed, commercial included, within its use restrictions); faces found with MediaPipe "
                "(Apache-2.0). Only Richard's own likeness and voices he may use.\n")
    return (f"\n- `{path}`: video clip made with WanGP ({model_type}) by JAI, "
            f"{datetime.now(timezone.utc).date().isoformat()}. WanGP Community License 2.0: free for this use; the "
            f"clip may be published and sold, with \"Made with WanGP\" when sold on its own. Prompt: "
            f"{' '.join((prompt or '').split())[:300]}\n")
