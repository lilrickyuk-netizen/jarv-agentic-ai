"""
1 December 2026, Richard: "jai is my personal software. and i dont mind paying by the hour"; he chose the RTX PRO 6000
(96 GB) for premium clips and saved his RunPod key in the root .env. A clip then runs on a GPU rented for it and given
back when it is collected, within the daily cap he sets.

Real: the mission records in the test database, Redis, the watcher (render_jobs.check_once), the idle check, the spending
arithmetic, the request JAI sends RunPod. Stood in: RunPod's API and the rented pod's proxy (an httpx MockTransport that
answers as RunPod's v2 API documents; any other host fails the test). No real RunPod call is made, so no credit is spent.
"""
import asyncio
import base64
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import settings
from app.core.creative import render_jobs, runpod_gpu, video_clips
from app.core.runtime import lifecycle
from app.core.runtime.missions import set_session_factory
from tests.conftest import _SQLITE, AsyncTestingSessionLocal
from tests.repo_paths import repo_path
from tests.test_repair12_mission_runtime import _get, _mission, _seed_owner

pytestmark = pytest.mark.skipif(_SQLITE, reason="the watcher and the tool write from their own sessions")

KEY = "rp-test-key-never-real"
RTX, H100, A100 = runpod_gpu.DEFAULT_GPUS
PRICES = {RTX: 2.69, H100: 2.89, A100: 2.19}
CLIP = b"\x00\x00\x00\x18ftypmp42" + b"clip" * 500
FACTS = {"output_exists": True, "size_bytes": len(CLIP), "width": 1920, "height": 1088, "duration_seconds": 6.6,
         "streams": ["audio", "video"]}


class RunPod:
    """RunPod's v2 API and the rented pods' proxy, as JAI sees them."""

    def __init__(self, free=(RTX,), volumes=(), credit=True):
        self.free, self.credit = set(free), credit
        self.volumes = list(volumes)
        self.pods = {}
        self.created = []           # every pod request JAI sent
        self.deleted = []
        self.calls = []
        self.engine = "down"        # the pod's server: down (proxy 502), loading, ok
        self.views = []             # the clip's views on the pod's server, one per read
        self.posted = []
        self.unauthorised = []

    def __call__(self, request):
        host, path, method = request.url.host, request.url.path, request.method
        self.calls.append((method, host, path))
        if host == "api.runpod.io":
            assert request.headers["authorization"] == f"Bearer {KEY}"
            return self.api(method, path, request)
        if host.endswith(".proxy.runpod.net"):
            return self.proxy(host.split("-8790.")[0], method, path, request)
        if path == "/renders/cancel":  # the sandbox, asked by every cancelled mission to stop its renders
            return httpx.Response(200, json={"cancelled": []})
        raise AssertionError(f"JAI called {host}: only RunPod is stood in")

    def api(self, method, path, request):
        if path == "/v2/network-volumes" and method == "GET":
            return httpx.Response(200, json={"networkVolumes": self.volumes, "pagination": {}})
        if path == "/v2/network-volumes" and method == "POST":
            body = json.loads(request.content)
            made = {"id": "vol-1", "type": "STANDARD", **body}
            self.volumes.append(made)
            return httpx.Response(201, json=made)
        if path == "/v2/catalog/datacenters":
            return httpx.Response(200, json={"dataCenters": [
                {"id": "US-KS-2", "region": "NORTH_AMERICA", "networkVolumeTypes": [],
                 "gpuAvailability": [{"id": RTX, "name": "RTX PRO 6000", "availability": "HIGH"}]},
                {"id": "EU-RO-1", "region": "EUROPE", "networkVolumeTypes": ["STANDARD"],
                 "gpuAvailability": [{"id": RTX, "name": "RTX PRO 6000", "availability": "LOW"}]},
                {"id": "EU-SE-1", "region": "EUROPE", "networkVolumeTypes": ["STANDARD"],
                 "gpuAvailability": [{"id": RTX, "name": "RTX PRO 6000", "availability": "MEDIUM"},
                                     {"id": A100, "name": "A100 SXM", "availability": "HIGH"}]}]})
        if path.startswith("/v2/catalog/gpus/"):
            gpu = request.url.path.split("/v2/catalog/gpus/")[1]
            from urllib.parse import unquote

            gpu = unquote(gpu)
            return httpx.Response(200, json={"id": gpu, "price": {"secure": PRICES[gpu], "community": 1.0}})
        if path == "/v2/pods" and method == "POST":
            body = json.loads(request.content)
            self.created.append(body)
            if not self.credit:
                return httpx.Response(402, json={"title": "Payment Required", "status": 402,
                                                 "detail": "insufficient balance"})
            if body["gpu"]["id"] not in self.free:
                return httpx.Response(400, json={"title": "Bad Request", "status": 400,
                                                 "detail": "no capacity for this GPU in EU-SE-1"})
            pod_id = f"pod{len(self.pods) + 1}"
            self.pods[pod_id] = {"id": pod_id, "name": body["name"], "status": "PROVISIONING",
                                 "cost": PRICES[body["gpu"]["id"]], "env": body["env"],
                                 "createdAt": datetime.now(timezone.utc).isoformat()}
            return httpx.Response(201, json={k: v for k, v in self.pods[pod_id].items() if k != "env"})
        if path == "/v2/pods" and method == "GET":
            return httpx.Response(200, json={"pods": [{k: v for k, v in p.items() if k != "env"}
                                                      for p in self.pods.values()], "pagination": {}})
        if path.startswith("/v2/pods/"):
            pod_id = path.split("/")[3]
            if method == "DELETE":
                self.deleted.append(pod_id)
                self.pods.pop(pod_id, None)
                return httpx.Response(204)
            if pod_id not in self.pods:
                return httpx.Response(404, json={"title": "Not Found", "status": 404, "detail": "pod not found"})
            return httpx.Response(200, json={k: v for k, v in self.pods[pod_id].items() if k != "env"})
        raise AssertionError(f"unexpected RunPod call {method} {path}")

    def proxy(self, pod_id, method, path, request):
        pod = self.pods.get(pod_id)
        if pod is None or self.engine == "down":
            return httpx.Response(502, text="Bad Gateway")
        token = pod["env"].get("WANGP_TOKEN") or pod["env"].get("LATENTSYNC_TOKEN") or pod["env"].get("BLENDER_TOKEN")
        if request.headers.get("authorization") != f"Bearer {token}":
            self.unauthorised.append(path)
            return httpx.Response(401, json={"detail": "a token is needed"})
        if path == "/health":
            return httpx.Response(200, json={"status": self.engine})
        if method == "POST" and path == "/jobs":
            self.posted.append(json.loads(request.content))
            return httpx.Response(200, json={"job_id": self.posted[-1]["job_id"], "status": "queued"})
        if method == "DELETE":
            return httpx.Response(200, json={"status": "cancelled"})
        if path.endswith("/file"):
            return httpx.Response(200, content=CLIP)
        if not self.posted:
            return httpx.Response(404, json={"detail": f"no job {path.split('/')[-1]}"})
        return httpx.Response(200, json=self.views.pop(0) if len(self.views) > 1 else self.views[0])


@pytest.fixture(autouse=True)
def runner_db():
    set_session_factory(AsyncTestingSessionLocal)
    yield
    set_session_factory(None)


@pytest.fixture(autouse=True)
def rented(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a model was called while the clip rendered")

    from app.core import providers

    monkeypatch.setattr(providers, "get_router", refuse)
    monkeypatch.setattr(settings, "RUNPOD_API_KEY", KEY)
    monkeypatch.setattr(settings, "CLIPS_RUNNER", "auto")
    monkeypatch.setattr(settings, "RUNPOD_GPUS", "")
    monkeypatch.setattr(settings, "RUNPOD_DAILY_CAP_USD", 10.0)
    monkeypatch.setattr(settings, "RUNPOD_MAX_CLIP_MINUTES", 60)
    monkeypatch.setattr(settings, "RUNPOD_VOLUME_GB", 200)

    def no_docker():
        raise AssertionError("a rented clip switched something on Richard's computer")

    monkeypatch.setattr("app.core.ops.docker_ops.get_docker_ops", no_docker)

    async def no_wait(*a, **k):
        return None

    monkeypatch.setattr(runpod_gpu.asyncio, "sleep", no_wait)


async def _mission_in():
    async with AsyncTestingSessionLocal() as db:
        _, ws = await _seed_owner(db)
        return await _mission(db, ws, lifecycle.NEEDS_CONTINUATION)


def _inputs(tmp_path):
    photo, voice = tmp_path / "me.png", tmp_path / "voice.wav"
    photo.write_bytes(b"\x89PNG\r\n" + b"p" * 100)
    voice.write_bytes(b"RIFF" + b"v" * 100)
    return str(photo), str(voice)


async def _start(c, task_id, photo=None, voice=None, model="magi_human_sr1080"):
    return await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\assets\\videos\\me.mp4",
                                   request={"model_type": model, "prompt": "Richard speaks to camera",
                                            "seconds": 6.6}, image_container=photo, audio_container=voice, client=c)


def test_a_clip_rents_the_first_free_chosen_gpu_where_the_models_are_kept_and_touches_nothing_local(tmp_path):
    photo, voice = _inputs(tmp_path)
    rp = RunPod(free={A100})

    async def run():
        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            out = await _start(c, task_id, photo, voice)
        return task_id, out, await _get(task_id), await runpod_gpu.held(), await runpod_gpu.spent_today()

    task_id, out, task, held, spent = asyncio.run(run())
    assert out["success"] and out["gpu"] == A100 and out["cost_per_hour"] == 2.19 and "Stop now" in out["next"]
    # the volume: made once, 200 GB, in the centre with the most of the chosen GPUs that keeps volumes
    assert rp.volumes == [{"id": "vol-1", "type": "STANDARD", "name": "jai-wangp", "size": 200,
                           "dataCenter": "EU-SE-1"}]
    # the chosen GPUs tried in Richard's order, each placed beside the volume
    assert [b["gpu"]["id"] for b in rp.created] == [RTX, H100, A100]
    body = rp.created[-1]
    assert body["dataCenterIds"] == ["EU-SE-1"] and body["gpu"] == {"id": A100, "count": 1, "minCudaVersion": "12.8"}
    assert body["mounts"] == {"network": [{"volumeId": "vol-1", "path": "/workspace"}]}
    assert body["ports"] == ["8790/http"] and body["image"] == "python:3.11-slim" and body["cloud"] == "SECURE"
    assert body["name"].startswith("jai-wangp-clip-") and body["entrypoint"] == ["bash", "-c"]
    env = body["env"]
    assert len(env["WANGP_TOKEN"]) >= 40 and env["WANGP_PROFILE"] == "4"
    assert env["WANGP_OVERRIDES"] == "transformer_quantization='bf16', text_encoder_quantization='bf16'"
    server = runpod_gpu.SERVER_FILE.read_bytes()  # the same file as services/wangp/server.py (tested below)
    assert env["JAI_SERVER_SHA256"] == hashlib.sha256(server).hexdigest()
    import gzip

    assert gzip.decompress(base64.b64decode(env["JAI_SERVER_GZ"])) == server
    assert len(json.dumps(body)) < 102_400  # RunPod refuses larger requests
    # the mission holds the clip as its render; the token is nowhere in its record
    job = task.meta_data["render_job"]
    assert job["runner"] == "runpod" and job["pod_id"] == "pod1" and job["gpu"] == A100 and job["status"] == "queued"
    assert job["request"]["model_type"] == "magi_human_sr1080" and job["audio_container"] == voice
    assert env["WANGP_TOKEN"] not in json.dumps(task.meta_data, default=str)
    assert held["token"] == env["WANGP_TOKEN"] and held["task_id"] == str(task_id)
    assert held["base"] == "https://pod1-8790.proxy.runpod.net"
    assert spent < 0.01  # just created


def test_the_watcher_waits_for_the_rented_gpu_sends_the_clip_saves_it_and_gives_the_gpu_back(monkeypatch, tmp_path):
    photo, voice = _inputs(tmp_path)
    rp = RunPod()
    dispatched, saved = [], {}

    async def dispatch(task_id, reason=""):
        dispatched.append(reason)
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)

    def write_bytes(host_path, data, overwrite=False):
        saved[host_path] = data
        return SimpleNamespace(accessible=True, exists=True, reason=None)

    monkeypatch.setattr("app.core.workspaces.fs_inspector.write_bytes", write_bytes)
    steps = []

    async def run():
        from app.core.command import progress

        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            await _start(c, task_id, photo, voice)

            async def watch():
                summary = await render_jobs.check_once(c)
                job = (await _get(task_id)).meta_data["render_job"]
                steps.append((job.get("status"), job.get("step")))
                return summary

            await watch()                                   # the pod is still being placed
            rp.pods["pod1"]["status"] = "RUNNING"
            await watch()                                   # the engine is installing: the proxy has nothing yet
            rp.engine = "loading"
            await watch()
            rp.engine = "ok"
            await watch()                                   # the engine answers: the clip is sent
            rp.views = [{"status": "running", "phase": "denoising", "progress": 55},
                        {"status": "finished", "seconds": 640, "facts": FACTS, "log_tail": ["done"]}]
            await watch()
            last = await watch()
            card = await progress.load(task_id)
        return task_id, last, await _get(task_id), await runpod_gpu.held(), card

    task_id, last, task, held, card = asyncio.run(run())
    assert steps[:5] == [("queued", "starting the rented GPU"),
                         ("queued", "installing the video engine on the rented GPU (the first time only)"),
                         ("queued", "loading WanGP on the rented GPU"),
                         ("running", "sent to the rented GPU"),
                         ("running", f"denoising 55% on a rented {RTX}")]
    sent = rp.posted[0]
    assert sent["model_type"] == "magi_human_sr1080" and sent["seconds"] == 6.6
    assert base64.b64decode(sent["image"]).startswith(b"\x89PNG") and base64.b64decode(sent["audio"])[:4] == b"RIFF"
    assert len(rp.posted) == 1 and rp.unauthorised == []
    assert str(task_id) in last["resumed"] and dispatched == ["render ended"]
    assert saved == {"C:\\x\\assets\\videos\\me.mp4": CLIP}
    facts = task.meta_data["render_result"]
    assert facts["status"] == "finished" and facts["width"] == 1920 and facts["gpu"] == RTX
    assert facts["cost_per_hour"] == 2.69 and facts["rented_cost_usd"] >= 0 and "rented_minutes" in facts
    assert rp.deleted == ["pod1"] and rp.pods == {} and held is None
    assert task.status == lifecycle.QUEUED


def test_no_gpu_is_rented_past_the_daily_cap_or_without_credit(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "RUNPOD_DAILY_CAP_USD", 3.0)
    rp = RunPod(free={RTX, H100, A100})

    async def run():
        task_id = await _mission_in()
        hour_ago = time.time() - 3600
        await runpod_gpu._record("earlier", cost_per_hour=2.5, created=hour_ago, ended=time.time())
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            capped = await _start(c, task_id)
            await (await __import__("app.core.redis", fromlist=["get_redis"]).get_redis()).delete(runpod_gpu.SPEND_KEY)
            rp.credit = False
            broke = await _start(c, task_id)
        return capped, broke, await _get(task_id)

    capped, broke, task = asyncio.run(run())
    assert not capped["success"] and "$3.00 daily cap" in capped["error"] and "$2.50 spent today" in capped["error"]
    assert not broke["success"] and "credit is too low" in broke["error"]
    assert len(rp.created) == 1  # only the request RunPod refused for credit; none past the cap
    assert render_jobs.rendering(task.meta_data) is None


def test_the_day_counts_every_rented_minute_from_midnight():
    async def run():
        now = time.time()
        midnight = datetime.fromisoformat(datetime.now(timezone.utc).date().isoformat()).replace(
            tzinfo=timezone.utc).timestamp()
        await runpod_gpu._record("a", cost_per_hour=2.0, created=now - 1800, ended=now)         # $1.00
        await runpod_gpu._record("b", cost_per_hour=3.0, created=now - 1200, ended=None)        # $1.00 so far
        await runpod_gpu._record("c", cost_per_hour=2.0, created=midnight - 3600, ended=midnight - 1800)  # yesterday
        return await runpod_gpu.spent_today(now)

    assert asyncio.run(run()) == pytest.approx(2.0, abs=0.01)


def test_a_rented_gpu_past_its_time_is_given_back_and_the_clip_says_why(monkeypatch, tmp_path):
    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    rp = RunPod()

    async def run():
        from app.core.redis import get_redis

        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            await _start(c, task_id)
            held = await runpod_gpu.held()
            held["created"] = time.time() - 61 * 60
            await (await get_redis()).set(runpod_gpu.POD_KEY, json.dumps(held))
            await render_jobs.check_once(c)
        return await _get(task_id), await runpod_gpu.held()

    task, held = asyncio.run(run())
    facts = task.meta_data["render_result"]
    assert facts["status"] == "failed" and "after 60 minutes" in facts["error"]
    assert rp.deleted == ["pod1"] and held is None


def test_the_idle_check_terminates_every_jai_pod_no_clip_holds_and_leaves_richards_own():
    rp = RunPod()
    old = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    rp.pods = {
        "left": {"id": "left", "name": "jai-wangp-clip-aaaa", "status": "RUNNING", "cost": 2.69, "createdAt": old},
        "fresh": {"id": "fresh", "name": "jai-wangp-clip-bbbb", "status": "RUNNING", "cost": 2.69,
                  "createdAt": datetime.now(timezone.utc).isoformat()},
        "mine": {"id": "mine", "name": "richards-comfyui", "status": "RUNNING", "cost": 0.59, "createdAt": old},
    }

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            return await runpod_gpu.sweep(c)

    out = asyncio.run(run())
    assert out["terminated"] == ["left"] and rp.deleted == ["left"] and set(rp.pods) == {"fresh", "mine"}


def test_cancelling_the_mission_terminates_its_rented_gpu(tmp_path):
    from sqlalchemy import select

    from app.core.runtime.missions import cancel_mission
    from app.models.task import Task

    rp = RunPod()
    real = httpx.AsyncClient

    async def run():
        task_id = await _mission_in()
        async with real(transport=httpx.MockTransport(rp)) as c:
            await _start(c, task_id)
        import app.core.creative.render_jobs as rj
        import app.core.creative.video_clips as vc

        rj.httpx.AsyncClient = vc.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(rp), **kw)
        try:
            async with AsyncTestingSessionLocal() as db:
                task = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
                await cancel_mission(db, task, actor="richard", reason="cancelled by Richard")
                await db.commit()
        finally:
            rj.httpx.AsyncClient = vc.httpx.AsyncClient = real
        return await _get(task_id), await runpod_gpu.held()

    task, held = asyncio.run(run())
    assert task.status == lifecycle.CANCELLED and rp.deleted == ["pod1"] and held is None


def test_clips_stay_on_richards_own_gpu_without_the_key_or_when_he_says_local(monkeypatch):
    assert runpod_gpu.wanted()
    monkeypatch.setattr(settings, "CLIPS_RUNNER", "local")
    assert not runpod_gpu.wanted()
    monkeypatch.setattr(settings, "CLIPS_RUNNER", "auto")
    monkeypatch.setattr(settings, "RUNPOD_API_KEY", "")
    assert not runpod_gpu.wanted()
    monkeypatch.setattr(settings, "RUNPOD_GPUS", f"{A100}, {RTX}")
    assert runpod_gpu.gpus() == [A100, RTX]


def test_the_rented_gpu_runs_the_same_engine_as_richards_own():
    service = repo_path("services", "wangp")
    assert (service / "server.py").read_bytes() == runpod_gpu.SERVER_FILE.read_bytes()
    dockerfile = (service / "Dockerfile").read_text()
    assert f"ARG WANGP_REF={runpod_gpu.WANGP_REF}" in dockerfile
    for pin in ("torch==2.10.0+cu128", "torchvision==0.25.0+cu128", "torchaudio==2.10.0+cu128"):
        assert pin in dockerfile and pin in runpod_gpu.BOOT
    assert 'sha256sum -c -' in runpod_gpu.BOOT and "--port 8790" in runpod_gpu.BOOT


# 1 December 2026, 11:50: talking clips from one photo were "still unusable"; Richard's own footage lip-synced by
# LatentSync 1.6 instead, on its own rented GPU.

def _footage(tmp_path, size=2000):
    footage = tmp_path / "richard.mp4"
    footage.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"f" * size)
    return str(footage)


def test_lip_sync_rents_latentsync_and_sends_richards_footage_with_the_voice(monkeypatch, tmp_path):
    photo, voice = _inputs(tmp_path)
    footage = _footage(tmp_path)
    rp = RunPod()
    saved = {}

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)

    def write_bytes(host_path, data, overwrite=False):
        saved[host_path] = data
        return SimpleNamespace(accessible=True, exists=True, reason=None)

    monkeypatch.setattr("app.core.workspaces.fs_inspector.write_bytes", write_bytes)

    async def run():
        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            out = await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\me-talking.mp4",
                                          request={"model_type": "latentsync_1_6", "prompt": "Richard to camera"},
                                          audio_container=voice, video_container=footage, client=c)
            rp.pods["pod1"]["status"], rp.engine = "RUNNING", "ok"
            await render_jobs.check_once(c)                       # the footage and voice are sent
            rp.views = [{"status": "finished", "seconds": 95, "facts": {**FACTS, "width": 1080, "height": 1920}}]
            await render_jobs.check_once(c)
        return out, await _get(task_id)

    out, task = asyncio.run(run())
    assert out["success"]
    body = rp.created[0]
    assert body["image"] == "python:3.10-slim" and body["cmd"] == [runpod_gpu.BOOT_LATENTSYNC]
    assert len(body["env"]["LATENTSYNC_TOKEN"]) >= 40 and "WANGP_TOKEN" not in body["env"]
    import gzip

    assert gzip.decompress(base64.b64decode(body["env"]["JAI_SERVER_GZ"])) == runpod_gpu.LATENTSYNC_FILE.read_bytes()
    sent = rp.posted[0]
    assert sent["model_type"] == "latentsync_1_6" and sent["video_name"] == "richard.mp4"
    assert base64.b64decode(sent["video"])[4:8] == b"ftyp" and base64.b64decode(sent["audio"])[:4] == b"RIFF"
    assert "image" not in sent
    job = task.meta_data["render_job"]
    assert job["engine"] == "latentsync" and job["video_container"] == footage
    assert task.meta_data["render_result"]["status"] == "finished" and saved == {"C:\\x\\me-talking.mp4": CLIP}
    assert rp.deleted == ["pod1"]


def test_lip_sync_is_refused_without_footage_or_a_rented_gpu_or_with_footage_too_large(monkeypatch, tmp_path):
    _, voice = _inputs(tmp_path)
    rp = RunPod()

    async def run(**kw):
        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            return await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\a.mp4",
                                           request={"model_type": kw.pop("model", "latentsync_1_6"), "prompt": "x"},
                                           client=c, **kw)

    assert "needs video" in asyncio.run(run(audio_container=voice))["error"]
    too_big = _footage(tmp_path, size=video_clips.FOOTAGE_LIMIT + 1)
    refused = asyncio.run(run(audio_container=voice, video_container=too_big))["error"]
    assert "larger than 60 MB" in refused and "ffmpeg" in refused and "-t <voice seconds + 1>" in refused
    assert "lip sync only" in asyncio.run(run(model="t2v_2_2", video_container=_footage(tmp_path)))["error"]
    monkeypatch.setattr(settings, "CLIPS_RUNNER", "local")
    assert "rented GPU only" in asyncio.run(run(audio_container=voice, video_container=_footage(tmp_path)))["error"]
    assert rp.created == []  # nothing was rented for any of them


def test_the_lip_sync_gpu_runs_jais_own_server_and_never_insightfaces_models():
    service = repo_path("services", "latentsync")
    assert (service / "server.py").read_bytes() == runpod_gpu.LATENTSYNC_FILE.read_bytes()
    boot = runpod_gpu.BOOT_LATENTSYNC
    assert 'git -C "$V/code" checkout -q "$LATENTSYNC_REF"' in boot and len(runpod_gpu.LATENTSYNC_REF) == 40
    assert "insightface==|onnxruntime-gpu==" in boot  # left out of LatentSync's requirements
    assert "torch==2.7.1+cu128" in boot and "ByteDance/LatentSync-1.6 latentsync_unet.pt whisper/tiny.pt" in boot
    code = runpod_gpu.LATENTSYNC_FILE.read_text()
    assert "processor.FaceDetector = FaceMeshDetector" in code
    assert "import insightface" not in code and "from insightface" not in code



def _blender_project(tmp_path):
    folder = tmp_path / "work" / "scene3d"
    (folder / "textures").mkdir(parents=True)
    (folder / "scene.blend").write_bytes(b"BLENDER-v405" + b"b" * 200)
    (folder / "textures" / "rock.png").write_bytes(b"\x89PNG" + b"t" * 50)
    (folder / "old.mp4").write_bytes(b"old video")                  # outputs and backups are not sent
    (folder / "scene.blend1").write_bytes(b"backup")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "x.js").write_text("x")
    return folder


def test_a_blender_render_goes_to_a_rented_gpu_with_its_folder_and_its_output_comes_back(monkeypatch, tmp_path):
    """1 December, Richard: "blender etc must use the rented gpu". start_render's Blender render is sent, folder and
    arguments, to Blender on a GPU rented for it; what it writes is saved at the output in the workspace."""
    import gzip
    import io
    import tarfile

    folder = _blender_project(tmp_path)
    rp = RunPod()
    saved = {}

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)

    def write_bytes(host_path, data, overwrite=False):
        saved[host_path] = data
        return SimpleNamespace(accessible=True, exists=True, reason=None)

    monkeypatch.setattr("app.core.workspaces.fs_inspector.write_bytes", write_bytes)
    root = str(tmp_path / "work")

    async def run():
        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            out = await render_jobs.start(task_id=task_id, container_root=root, host_root="C:\\Users\\r\\proj",
                                          command="blender -b scene.blend -a", cwd=str(folder),
                                          output="renders/shot.mp4", client=c)
            steps = []
            for state in ("PROVISIONING", "RUNNING"):
                rp.pods["pod1"]["status"] = state
                await render_jobs.check_once(c)
                steps.append((await _get(task_id)).meta_data["render_job"].get("step"))
            rp.engine = "ok"
            await render_jobs.check_once(c)                       # Blender answers: the folder is sent
            rp.views = [{"status": "finished", "seconds": 300, "facts": FACTS, "gpu": "OPTIX"}]
            await render_jobs.check_once(c)
        return out, steps, await _get(task_id)

    out, steps, task = asyncio.run(run())
    assert out["success"] and "Cycles on the card" in out["next"]
    body = rp.created[0]
    assert body["cmd"] == [runpod_gpu.BOOT_BLENDER] and body["env"]["BLENDER_VERSION"] == "4.5.17"
    assert body["env"]["NVIDIA_DRIVER_CAPABILITIES"] == "all" and len(body["env"]["BLENDER_TOKEN"]) >= 40
    assert gzip.decompress(base64.b64decode(body["env"]["JAI_SERVER_GZ"])) == runpod_gpu.BLENDER_FILE.read_bytes()
    assert steps == ["starting the rented GPU", "installing Blender on the rented GPU (the first time only)"]
    sent = rp.posted[0]
    assert sent["args"] == ["-b", "scene.blend", "-a"] and sent["output"] == "renders/shot.mp4"
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(sent["project"])), mode="r:gz") as tar:
        assert sorted(tar.getnames()) == ["scene.blend", "textures/rock.png"]
    job, facts = task.meta_data["render_job"], task.meta_data["render_result"]
    assert job["engine"] == "blender" and job["command"].startswith("Blender -b scene.blend -a on a rented")
    assert facts["status"] == "finished" and facts["engine"].startswith("Blender 4.5") and facts["gpu"] == RTX
    assert saved == {"C:\\Users\\r\\proj\\scene3d\\renders\\shot.mp4": CLIP}
    assert rp.deleted == ["pod1"]


def test_a_blender_render_is_refused_without_the_key_outside_its_folder_or_in_a_list(monkeypatch, tmp_path):
    folder = _blender_project(tmp_path)
    rp = RunPod()
    root = str(tmp_path / "work")

    async def run(command="blender -b scene.blend -a", output="shot.mp4", steps=None):
        task_id = await _mission_in()
        async with httpx.AsyncClient(transport=httpx.MockTransport(rp)) as c:
            return await render_jobs.start(task_id=task_id, container_root=root, host_root="C:\\x", command=command,
                                           cwd=str(folder), output=output, client=c, steps=steps)

    assert "outside" in asyncio.run(run(output=str(tmp_path / "elsewhere.mp4")))["error"] or \
        "inside the render's folder" in asyncio.run(run(output=str(tmp_path / "elsewhere.mp4")))["error"]
    listed = asyncio.run(run(steps=[{"command": "blender -b scene.blend -a", "cwd": str(folder), "output": "a.mp4"},
                                    {"command": "ffmpeg -i a.mp4 b.mp4", "cwd": str(folder), "output": "b.mp4"}]))
    assert "by itself" in listed["error"]
    monkeypatch.setattr(settings, "RUNPOD_API_KEY", "")
    assert "rented GPU only" in asyncio.run(run())["error"]
    assert rp.created == []


def test_the_rented_blender_is_the_sandboxs_blender_at_its_checksum():
    import re

    dockerfile = repo_path("services", "openhands", "Dockerfile").read_text()
    assert re.search(r"ARG BLENDER_VERSION=(\S+)", dockerfile).group(1) == runpod_gpu.BLENDER_VERSION
    assert re.search(r"ARG BLENDER_SHA256=(\S+)", dockerfile).group(1) == runpod_gpu.BLENDER_SHA256
    assert 'echo "$BLENDER_SHA256  /tmp/blender.tar.xz" | sha256sum -c -' in runpod_gpu.BOOT_BLENDER
