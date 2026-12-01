"""
JAI Backend - Video clips on a rented GPU (1 December 2026). Richard: "jai is my personal software. and i dont mind
paying by the hour"; he opened a RunPod account, put credit on it and saved its key in the root .env himself, and chose
the RTX PRO 6000 (96 GB) for premium clips.

A clip asked for while CLIPS_RUNNER allows it (creative/video_clips) rents one GPU on RunPod for that clip only:

1. The network volume "jai-wangp" keeps the video engine and its models between clips. It is made once, the first time
   a clip is rented, in the data centre that has the most of Richard's chosen GPUs, and is billed by RunPod monthly
   (RUNPOD_VOLUME_GB at $0.07 per GB). Every rented GPU is placed in that data centre so it can mount the volume.
2. A pod is created with the first GPU of RUNPOD_GPUS that RunPod can place (the next one when it cannot). It runs a
   plain Python image; its start command installs WanGP (pinned, as services/wangp) into the volume the first time
   and starts JAI's own server.py (rented/wangp_server.py, the same file as services/wangp/server.py) on port 8790.
3. The port is reached through RunPod's proxy (https://<pod>-8790.proxy.runpod.net), which is public: the server
   refuses any request without the token made for this pod, which only Redis on Richard's computer holds.
4. The render watcher (render_jobs.check_once, every 30 seconds, no AI) posts the clip once the server answers,
   follows it, saves the file in the workspace and terminates the pod. The idle check (every 2 minutes) terminates
   any pod of JAI's that no clip holds, so nothing is left billing.

Money: before a pod is rented, the day's spending (every pod of the day, its price times the time since it was
created) plus the most this clip could cost (its price for RUNPOD_MAX_CLIP_MINUTES) must stay within
RUNPOD_DAILY_CAP_USD; a pod is terminated when it reaches RUNPOD_MAX_CLIP_MINUTES or the day reaches the cap. Only pods
whose name starts with "jai-wangp-" are ever touched: anything Richard runs on his account himself is left alone.
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import logging
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

API = "https://api.runpod.io"
PREFIX = "jai-wangp-"
VOLUME_NAME = "jai-wangp"
PORT = 8790
POD_KEY = "wangp:rented"                # the rented pod a clip holds: id, token, price, when it was created
SPEND_KEY = "runpod:pods"               # every pod JAI rented: price and times, for the daily spending
WANGP_REF = "4f8d5edd93eca2d4f0474d9c21fa913c8ced3fa4"
IMAGE = "python:3.11-slim"
PROFILE = "4"                           # WanGP's recommended profile: models larger than the free VRAM still run
# The full 16-bit weights (WanGP uses 8-bit by default to fit smaller cards): the premium quality Richard is paying for.
OVERRIDES = "transformer_quantization='bf16', text_encoder_quantization='bf16'"
DEFAULT_GPUS = ("NVIDIA RTX PRO 6000 Blackwell Server Edition", "NVIDIA H100 PCIe", "NVIDIA A100-SXM4-80GB")
GRACE_SECONDS = 180                     # a pod this new may not be recorded by its clip yet: the idle check waits
LEVELS = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
SERVER_FILE = Path(__file__).resolve().parent / "rented" / "wangp_server.py"

# The pod's start command. Everything slow (WanGP, PyTorch, the requirements) goes into the volume once, marked done
# by ready-<commit>; the models download into /workspace/jai/ckpts the first time each is used.
BOOT = r"""set -eu
export DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1
V=/workspace/jai
mkdir -p "$V/ckpts" "$V/data" "$V/hf" /opt/jai
apt-get update -qq
apt-get install -y -qq --no-install-recommends git curl ffmpeg libgl1 libglib2.0-0 libportaudio2 libsndfile1 \
  build-essential >/dev/null
printf %s "$JAI_SERVER_GZ" | base64 -d | gunzip > /opt/jai/server.py
echo "$JAI_SERVER_SHA256  /opt/jai/server.py" | sha256sum -c -
if [ ! -f "$V/ready-$WANGP_REF" ]; then
  rm -rf "$V/wangp" "$V/venv" "$V"/ready-*
  git clone -q https://github.com/deepbeepmeep/Wan2GP.git "$V/wangp"
  git -C "$V/wangp" checkout -q "$WANGP_REF"
  python -m venv "$V/venv"
  "$V/venv/bin/pip" install -q --retries 10 --timeout 120 "torch==2.10.0+cu128" "torchvision==0.25.0+cu128" \
    "torchaudio==2.10.0+cu128" --index-url https://download.pytorch.org/whl/cu128
  "$V/venv/bin/pip" install -q --retries 10 --timeout 120 -r "$V/wangp/requirements.txt" "fastapi>=0.115,<1" \
    "uvicorn[standard]>=0.30,<1"
  touch "$V/ready-$WANGP_REF"
fi
rm -rf "$V/wangp/ckpts"
ln -sfn "$V/ckpts" "$V/wangp/ckpts"
cd "$V/wangp"
export PYTHONPATH="$V/wangp" WANGP_ROOT="$V/wangp" WANGP_DATA="$V/data" HF_HOME="$V/hf"
exec "$V/venv/bin/python" -m uvicorn --app-dir /opt/jai server:app --host 0.0.0.0 --port 8790
"""


# LatentSync (1 December 2026: Richard's talking clips, real footage with the mouth made again). Pinned like WanGP;
# Python 3.10 as its own setup; PyTorch 2.7.1 for CUDA 12.8 instead of its 2.5.1 for 12.1, which has no kernels for
# the RTX PRO 6000 (Blackwell); InsightFace and its ONNX runtime left out (their pretrained face models are for
# non-commercial research only: JAI's server finds faces with MediaPipe, already in LatentSync's requirements); Gradio
# left out (LatentSync's own web page, not used). Its weights: ByteDance/LatentSync-1.6 on Hugging Face (OpenRAIL++).
LATENTSYNC_REF = "a229c3948406bc2cf6eaf4873e662e70c6a04746"
LATENTSYNC_FILE = Path(__file__).resolve().parent / "rented" / "latentsync_server.py"
BOOT_LATENTSYNC = r"""set -eu
export DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1
V=/workspace/jai/latentsync
mkdir -p "$V/data" "$V/hf" /opt/jai
apt-get update -qq
apt-get install -y -qq --no-install-recommends git curl ffmpeg libgl1 libglib2.0-0 build-essential >/dev/null
printf %s "$JAI_SERVER_GZ" | base64 -d | gunzip > /opt/jai/server.py
echo "$JAI_SERVER_SHA256  /opt/jai/server.py" | sha256sum -c -
export HF_HOME="$V/hf"
if [ ! -f "$V/ready-$LATENTSYNC_REF" ]; then
  rm -rf "$V/code" "$V/venv" "$V"/ready-*
  git clone -q https://github.com/bytedance/LatentSync.git "$V/code"
  git -C "$V/code" checkout -q "$LATENTSYNC_REF"
  python -m venv "$V/venv"
  "$V/venv/bin/pip" install -q --retries 10 --timeout 120 "torch==2.7.1+cu128" "torchvision==0.22.1+cu128" \
    --index-url https://download.pytorch.org/whl/cu128
  grep -v -E '^(torch==|torchvision==|--extra-index-url|insightface==|onnxruntime-gpu==|gradio==)' \
    "$V/code/requirements.txt" > /tmp/requirements.txt
  "$V/venv/bin/pip" install -q --retries 10 --timeout 120 -r /tmp/requirements.txt "fastapi>=0.115,<1" \
    "uvicorn[standard]>=0.30,<1"
  "$V/venv/bin/huggingface-cli" download ByteDance/LatentSync-1.6 latentsync_unet.pt whisper/tiny.pt \
    --local-dir "$V/code/checkpoints"
  touch "$V/ready-$LATENTSYNC_REF"
fi
cd "$V/code"
export LATENTSYNC_DATA="$V/data"
exec "$V/venv/bin/python" -m uvicorn --app-dir /opt/jai server:app --host 0.0.0.0 --port 8790
"""
# Blender (1 December 2026, Richard: "blender etc must use the rented gpu"): the same 4.5 LTS build as the sandbox
# (services/openhands/Dockerfile), at its checksum, kept in the volume; JAI's server renders a project folder with it.
BLENDER_VERSION = "4.5.17"
BLENDER_SHA256 = "b7d09d1aa7c346fed1e56390e815dbf1589d47324734fbad9e2007fe75ca0b8d"
BLENDER_FILE = Path(__file__).resolve().parent / "rented" / "blender_server.py"
BOOT_BLENDER = r"""set -eu
export DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1
V=/workspace/jai/blender
mkdir -p "$V/data" /opt/jai
apt-get update -qq
apt-get install -y -qq --no-install-recommends curl xz-utils ffmpeg libx11-6 libxi6 libxrender1 libxfixes3 \
  libxxf86vm1 libxkbcommon0 libsm6 libice6 libvulkan1 libegl1 libgl1 libgl1-mesa-dri libegl-mesa0 >/dev/null
printf %s "$JAI_SERVER_GZ" | base64 -d | gunzip > /opt/jai/server.py
echo "$JAI_SERVER_SHA256  /opt/jai/server.py" | sha256sum -c -
if [ ! -f "$V/ready-$BLENDER_VERSION" ]; then
  rm -rf "$V/app" "$V/venv" "$V"/ready-*
  curl -fsSL --retry 5 --retry-all-errors -o /tmp/blender.tar.xz \
    "https://download.blender.org/release/Blender${BLENDER_VERSION%.*}/blender-${BLENDER_VERSION}-linux-x64.tar.xz"
  echo "$BLENDER_SHA256  /tmp/blender.tar.xz" | sha256sum -c -
  mkdir -p "$V/app"
  tar -xJf /tmp/blender.tar.xz -C "$V/app" --strip-components=1
  rm /tmp/blender.tar.xz
  python -m venv "$V/venv"
  "$V/venv/bin/pip" install -q --retries 10 --timeout 120 "fastapi>=0.115,<1" "uvicorn[standard]>=0.30,<1"
  touch "$V/ready-$BLENDER_VERSION"
fi
export BLENDER_BIN="$V/app/blender" BLENDER_DATA="$V/data"
exec "$V/venv/bin/python" -m uvicorn --app-dir /opt/jai server:app --host 0.0.0.0 --port 8790
"""
ENGINES = ("wangp", "latentsync", "blender")


class RentRefused(RuntimeError):
    """No GPU was rented: no key, the cap, no credit, none of the chosen GPUs free; the reason is for the mission."""


def _settings():
    from app.core.config import settings

    return settings


def api_key() -> str:
    return str(getattr(_settings(), "RUNPOD_API_KEY", "") or "").strip()


def wanted() -> bool:
    """Clips go to a rented GPU: CLIPS_RUNNER "runpod", or "auto" with Richard's key set."""
    runner = str(getattr(_settings(), "CLIPS_RUNNER", "auto") or "auto").strip().lower()
    return runner == "runpod" or (runner == "auto" and bool(api_key()))


def gpus() -> List[str]:
    chosen = [g.strip() for g in str(getattr(_settings(), "RUNPOD_GPUS", "") or "").split(",") if g.strip()]
    return chosen or list(DEFAULT_GPUS)


def cap() -> float:
    return float(getattr(_settings(), "RUNPOD_DAILY_CAP_USD", 10.0))


def max_minutes() -> int:
    return int(getattr(_settings(), "RUNPOD_MAX_CLIP_MINUTES", 90))


def proxy_url(pod_id: str) -> str:
    return f"https://{pod_id}-{PORT}.proxy.runpod.net"


def server_env(engine: str = "wangp") -> Dict[str, str]:
    code = {"latentsync": LATENTSYNC_FILE, "blender": BLENDER_FILE}.get(engine, SERVER_FILE).read_bytes()
    return {"JAI_SERVER_GZ": base64.b64encode(gzip.compress(code, mtime=0)).decode(),
            "JAI_SERVER_SHA256": hashlib.sha256(code).hexdigest()}


async def _redis():
    from app.core.redis import get_redis

    return await get_redis()


def _text(value: Any) -> Optional[str]:
    return value.decode() if isinstance(value, bytes) else value


async def _api(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> httpx.Response:
    return await client.request(method, f"{API}{path}", headers={"Authorization": f"Bearer {api_key()}"},
                                timeout=httpx.Timeout(60.0, connect=10.0), **kwargs)


def _why(answer: httpx.Response) -> str:
    try:
        body = answer.json()
        return str(body.get("detail") or body.get("title") or body)[:300]
    except ValueError:
        return answer.text[:300]


# --- the daily spending ------------------------------------------------------------------------------------------

def _day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).date().isoformat()


async def spent_today(now: Optional[float] = None) -> float:
    """What JAI's rented pods have cost today (UTC): each pod's price per hour times the time from its creation to its
    end, or to now while it runs. RunPod bills by the second from creation, so this is never below the bill."""
    now = now or time.time()
    total = 0.0
    for raw in (await (await _redis()).hgetall(SPEND_KEY) or {}).values():
        try:
            pod = json.loads(_text(raw))
        except (TypeError, ValueError):
            continue
        began, ended = float(pod.get("created", now)), float(pod.get("ended") or now)
        start = max(began, datetime.fromisoformat(_day(now)).replace(tzinfo=timezone.utc).timestamp())
        if ended > start:
            total += float(pod.get("cost_per_hour") or 0) * (ended - start) / 3600
    return round(total, 4)


async def _record(pod_id: str, **fields: Any) -> None:
    redis = await _redis()
    old = _text(await redis.hget(SPEND_KEY, pod_id))
    pod = {**(json.loads(old) if old else {}), **fields}
    await redis.hset(SPEND_KEY, pod_id, json.dumps(pod))
    week_ago = time.time() - 7 * 86400
    for key, raw in (await redis.hgetall(SPEND_KEY) or {}).items():
        try:
            if float(json.loads(_text(raw)).get("ended") or time.time()) < week_ago:
                await redis.hdel(SPEND_KEY, _text(key))
        except (TypeError, ValueError):
            await redis.hdel(SPEND_KEY, _text(key))


# --- the volume ------------------------------------------------------------------------------------------------

async def volume(client: httpx.AsyncClient) -> Dict[str, Any]:
    """The network volume "jai-wangp" ({"id", "dataCenter", ...}), made the first time in the data centre with the most
    of the chosen GPUs free that offers network volumes (European ones first when as good: Richard is in the UK)."""
    answer = await _api(client, "GET", "/v2/network-volumes")
    if answer.status_code != 200:
        raise RentRefused(f"RunPod did not list the network volumes: {answer.status_code} {_why(answer)}")
    body = answer.json()
    found = body.get("networkVolumes") if isinstance(body, dict) else body
    for vol in found or []:
        if vol.get("name") == VOLUME_NAME:
            return vol
    answer = await _api(client, "GET", "/v2/catalog/datacenters", params={"include": "GPU_AVAILABILITY"})
    if answer.status_code != 200:
        raise RentRefused(f"RunPod did not list its data centres: {answer.status_code} {_why(answer)}")
    order = gpus()
    best, best_score = None, 0
    for centre in answer.json().get("dataCenters") or []:
        if not centre.get("networkVolumeTypes"):
            continue
        stock: Dict[str, int] = {}
        for g in centre.get("gpuAvailability") or []:
            for key in (g.get("id"), g.get("name")):
                stock[str(key)] = LEVELS.get(str(g.get("availability")), 0)
        score = sum(stock.get(g, 0) * (len(order) - i) for i, g in enumerate(order)) * 2 + (
            centre.get("region") == "EUROPE")
        if score > best_score:
            best, best_score = centre, score
    if best is None or best_score < 2:
        raise RentRefused("None of the chosen GPUs (" + ", ".join(order) + ") is free in any RunPod data centre that "
                          "keeps network volumes right now. Try the clip again later.")
    size = int(getattr(_settings(), "RUNPOD_VOLUME_GB", 200))
    answer = await _api(client, "POST", "/v2/network-volumes",
                        json={"name": VOLUME_NAME, "size": size, "dataCenter": best["id"]})
    if answer.status_code not in (200, 201):
        raise RentRefused(f"RunPod did not make the network volume: {answer.status_code} {_why(answer)}")
    made = answer.json()
    logger.warning(f"Made RunPod network volume {made.get('id')} ({size} GB) in {best['id']} for video clips")
    return made


# --- renting and giving back -----------------------------------------------------------------------------------

def pod_body(name: str, gpu_id: str, vol: Dict[str, Any], token: str, engine: str = "wangp") -> Dict[str, Any]:
    if engine == "blender":
        # NVIDIA_DRIVER_CAPABILITIES=all: the card's OptiX and OpenGL libraries too, for Cycles' OptiX and EEVEE
        return {"name": name, "cloud": "SECURE", "dataCenterIds": [vol["dataCenter"]],
                "gpu": {"id": gpu_id, "count": 1, "minCudaVersion": "12.8"},
                "mounts": {"network": [{"volumeId": vol["id"], "path": "/workspace"}]},
                "image": IMAGE, "entrypoint": ["bash", "-c"], "cmd": [BOOT_BLENDER], "ports": [f"{PORT}/http"],
                "disk": 40, "env": {"BLENDER_TOKEN": token, "BLENDER_VERSION": BLENDER_VERSION,
                                    "BLENDER_SHA256": BLENDER_SHA256, "NVIDIA_DRIVER_CAPABILITIES": "all",
                                    **server_env("blender")}}
    if engine == "latentsync":
        return {"name": name, "cloud": "SECURE", "dataCenterIds": [vol["dataCenter"]],
                "gpu": {"id": gpu_id, "count": 1, "minCudaVersion": "12.8"},
                "mounts": {"network": [{"volumeId": vol["id"], "path": "/workspace"}]},
                "image": "python:3.10-slim", "entrypoint": ["bash", "-c"], "cmd": [BOOT_LATENTSYNC],
                "ports": [f"{PORT}/http"], "disk": 40,
                "env": {"LATENTSYNC_TOKEN": token, "LATENTSYNC_REF": LATENTSYNC_REF, **server_env("latentsync")}}
    return {"name": name, "cloud": "SECURE", "dataCenterIds": [vol["dataCenter"]],
            "gpu": {"id": gpu_id, "count": 1, "minCudaVersion": "12.8"},
            "mounts": {"network": [{"volumeId": vol["id"], "path": "/workspace"}]},
            "image": IMAGE, "entrypoint": ["bash", "-c"], "cmd": [BOOT], "ports": [f"{PORT}/http"], "disk": 40,
            "env": {"WANGP_TOKEN": token, "WANGP_REF": WANGP_REF, "WANGP_PROFILE": PROFILE,
                    "WANGP_OVERRIDES": OVERRIDES, "WANGP_ATTENTION": "sdpa", **server_env()}}


async def rent(client: httpx.AsyncClient, job_id: str, *, engine: str = "wangp",
               sleep=asyncio.sleep) -> Dict[str, Any]:
    """Rent one GPU for a clip with one engine (WanGP, or LatentSync for lip sync): {"pod_id", "gpu", "cost_per_hour",
    "created", "base", "engine"}, the token kept in Redis only.
    Refused (RentRefused, with the reason) without a key, past the cap, without credit, or with none of the chosen GPUs
    free in the volume's data centre."""
    if not api_key():
        raise RentRefused("Richard's RunPod key is not set (RUNPOD_API_KEY in the root .env), so no GPU can be rented.")
    spent, limit = await spent_today(), cap()
    vol = await volume(client)
    token = secrets.token_urlsafe(32)
    name = f"{PREFIX}{job_id}"[:60]
    tried: List[str] = []
    for gpu_id in gpus():
        answer = await _api(client, "GET", f"/v2/catalog/gpus/{quote(gpu_id, safe='')}")
        price = None
        if answer.status_code == 200:
            price = ((answer.json().get("price") or {}).get("secure"))
        if price is None:
            tried.append(f"{gpu_id}: no price from RunPod")
            continue
        worst = float(price) * max_minutes() / 60
        if spent + worst > limit:
            tried.append(f"{gpu_id}: ${spent:.2f} spent today + up to ${worst:.2f} for this clip would pass the "
                         f"${limit:.2f} daily cap")
            continue
        for attempt in (1, 2):
            answer = await _api(client, "POST", "/v2/pods", json=pod_body(name, gpu_id, vol, token, engine))
            if answer.status_code in (429,) or answer.status_code >= 500:
                await sleep(5.0 * attempt)
                continue
            break
        if answer.status_code in (200, 201):
            pod = answer.json()
            rented = {"pod_id": pod["id"], "gpu": gpu_id, "cost_per_hour": float(pod.get("cost") or price),
                      "created": time.time(), "base": proxy_url(pod["id"]), "data_centre": vol["dataCenter"],
                      "engine": engine}
            await _record(pod["id"], cost_per_hour=rented["cost_per_hour"], created=rented["created"], ended=None,
                          gpu=gpu_id, job_id=job_id)
            await (await _redis()).set(POD_KEY, json.dumps({**rented, "token": token, "job_id": job_id}))
            logger.warning(f"Rented {gpu_id} as pod {pod['id']} at ${rented['cost_per_hour']}/hr for clip {job_id}")
            return rented
        if answer.status_code == 402:
            raise RentRefused("RunPod says the account's credit is too low to rent a GPU. Top up in RunPod's console "
                              "(Billing), then start the clip again.")
        if answer.status_code == 422:
            raise RentRefused(f"RunPod refused JAI's request for a pod: {_why(answer)}")
        tried.append(f"{gpu_id}: {answer.status_code} {_why(answer)}")
    raise RentRefused("No GPU was rented: " + "; ".join(tried))


async def held() -> Optional[Dict[str, Any]]:
    """The rented pod a clip holds, with its token, or None."""
    try:
        raw = _text(await (await _redis()).get(POD_KEY))
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - no record: no rented pod held
        return None


async def give_back(client: httpx.AsyncClient, pod_id: Optional[str], reason: Optional[str] = None) -> bool:
    """Terminate the pod (the volume stays) and close its spending, with why when it was stopped early; True when
    RunPod confirmed it is gone."""
    gone = False
    if pod_id:
        for _ in (1, 2, 3):
            try:
                answer = await _api(client, "DELETE", f"/v2/pods/{pod_id}")
                gone = answer.status_code in (200, 202, 204, 404)
                if gone:
                    break
            except httpx.HTTPError as exc:
                logger.warning(f"RunPod did not answer when terminating pod {pod_id}: {exc}")
            await asyncio.sleep(2.0)
        await _record(pod_id, ended=time.time(), **({"stopped": reason} if reason else {}))
        if not gone:
            logger.error(f"Pod {pod_id} could not be terminated; the idle check tries again in 2 minutes")
    current = await held()
    if current is None or current.get("pod_id") == pod_id:
        await (await _redis()).delete(POD_KEY)
    return gone


async def pod(client: httpx.AsyncClient, pod_id: str) -> Optional[Dict[str, Any]]:
    """The pod as RunPod reports it ({"status": PROVISIONING|STARTING|RUNNING|EXITED|ERROR|TERMINATED, ...}), a
    {"status": "TERMINATED"} when RunPod no longer knows it, or None when RunPod did not answer."""
    try:
        answer = await _api(client, "GET", f"/v2/pods/{pod_id}")
    except httpx.HTTPError:
        return None
    if answer.status_code == 404:
        return {"status": "TERMINATED"}
    return answer.json() if answer.status_code == 200 else None


async def ours(client: httpx.AsyncClient) -> Optional[List[Dict[str, Any]]]:
    """Every pod on Richard's account that JAI rented (name "jai-wangp-..."), or None when RunPod did not answer."""
    try:
        answer = await _api(client, "GET", "/v2/pods")
    except httpx.HTTPError:
        return None
    if answer.status_code != 200:
        return None
    body = answer.json()
    found = body.get("pods") if isinstance(body, dict) else body
    return [p for p in found or [] if str(p.get("name") or "").startswith(PREFIX)]


def _age_seconds(found: Dict[str, Any]) -> float:
    try:
        made = datetime.fromisoformat(str(found.get("createdAt")).replace("Z", "+00:00"))
    except ValueError:
        return float("inf")
    if made.tzinfo is None:
        made = made.replace(tzinfo=timezone.utc)
    return time.time() - made.timestamp()


async def over_limits(rented: Dict[str, Any], now: Optional[float] = None) -> Optional[str]:
    """Why a rented pod must be given back now (its time is up, or the day reached the cap), or None."""
    now = now or time.time()
    minutes = (now - float(rented.get("created") or now)) / 60
    if minutes >= max_minutes():
        return (f"The rented GPU was given back after {max_minutes()} minutes (RUNPOD_MAX_CLIP_MINUTES), so it does "
                "not keep billing.")
    spent = await spent_today(now)
    if spent >= cap():
        return f"The rented GPU was given back: today's spending reached the ${cap():.2f} daily cap (${spent:.2f})."
    return None


async def sweep(client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """The idle check (every 2 minutes): terminate every JAI pod no clip holds, and the held one past its limits."""
    if not api_key():
        return {"terminated": [], "reason": "no RunPod key"}
    owned = client is None
    client = client or httpx.AsyncClient()
    try:
        found = await ours(client)
        if found is None:
            return {"terminated": [], "reason": "RunPod did not answer"}
        current = await held()
        keep = current.get("pod_id") if current else None
        why = await over_limits(current) if current else None
        done = []
        for p in found:
            if p.get("id") != keep and _age_seconds(p) < GRACE_SECONDS:
                continue  # just rented: its clip may not have recorded it yet
            if (p.get("id") != keep or why) and str(p.get("status")) != "TERMINATED":
                await give_back(client, p.get("id"), why if p.get("id") == keep else None)
                done.append(p.get("id"))
        if done:
            logger.warning(f"Terminated rented pods no clip holds: {done}")
        return {"terminated": done, "reason": "no clip holds them" if done else "nothing to stop"}
    finally:
        if owned:
            await client.aclose()


async def stopped_reason(pod_id: str) -> Optional[str]:
    """Why JAI gave a pod back early (its time, the cap), when it did."""
    raw = _text(await (await _redis()).hget(SPEND_KEY, pod_id))
    try:
        return json.loads(raw).get("stopped") if raw else None
    except ValueError:
        return None
