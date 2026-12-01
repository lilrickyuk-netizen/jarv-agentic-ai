"""
30 November, Richard: JAI gets video clips from WanGP on his own GPU ("we are upgrading, giving JAI different
capabilities, not replacing"; "I don't care how long it takes"). A clip runs as a render: the mission pauses with no AI,
the watcher collects it, the mission carries on with its facts; the 6 GB card is handed from the image generator and the
natural voice to WanGP and back.

Real: the mission records in the test database, Redis, the watcher (render_jobs.check_once), the tool's checks. Stood
in: the WanGP service (an httpx MockTransport; the service itself is tested in services/wangp/tests) and Docker (a
recorder of which services were switched on and off). Any model call fails the test.
"""
import asyncio
import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import settings
from app.core.creative import images, render_jobs, video_clips
from app.core.runtime import lifecycle
from app.core.runtime.missions import set_session_factory
from tests.conftest import _SQLITE, AsyncTestingSessionLocal
from tests.test_repair12_mission_runtime import _get, _mission, _seed_owner

pytestmark = pytest.mark.skipif(_SQLITE, reason="the watcher and the tool write from their own sessions")

CLIP = b"\x00\x00\x00\x18ftypmp42" + b"clip" * 500
FACTS = {"output_exists": True, "size_bytes": len(CLIP), "width": 1280, "height": 704, "duration_seconds": 5.0,
         "streams": ["video"]}


@pytest.fixture(autouse=True)
def runner_db():
    set_session_factory(AsyncTestingSessionLocal)
    yield
    set_session_factory(None)


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a model was called while the clip rendered")

    from app.core import providers

    monkeypatch.setattr(providers, "get_router", refuse)


class Docker:
    """Docker as JAI's ops see it: which services run, and every switch made."""

    available = True

    def __init__(self, running):
        self.running = set(running)
        self.switched = []

    async def containers(self):
        return [SimpleNamespace(service=s, state="running") for s in sorted(self.running)]

    async def switch(self, service, on):
        self.switched.append((service, on))
        (self.running.add if on else self.running.discard)(service)
        return {"service": service, "on": on}


@pytest.fixture()
def docker(monkeypatch):
    found = Docker({"comfyui", "chatterbox"})
    monkeypatch.setattr("app.core.ops.docker_ops.get_docker_ops", lambda: found)
    monkeypatch.setattr(settings, "WANGP_URL", "http://wangp:8790")
    monkeypatch.setattr(settings, "CLIPS_RUNNER", "local")  # these clips are on Richard's own card

    async def no_wait(*a, **k):
        return None

    monkeypatch.setattr(video_clips.asyncio, "sleep", no_wait)
    return found


def _wangp(views, posted):
    """The WanGP service: /health ok, /jobs takes the job, then the views one after another, then the file."""
    def answer(request):
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.method == "POST" and path == "/jobs":
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={"job_id": posted[-1]["job_id"], "status": "queued"})
        if path.endswith("/file"):
            return httpx.Response(200, content=CLIP)
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "cancelled"})
        return httpx.Response(200, json=views.pop(0) if len(views) > 1 else views[0])
    return answer


async def _mission_in(tmp_path):
    async with AsyncTestingSessionLocal() as db:
        _, ws = await _seed_owner(db)
        return await _mission(db, ws, lifecycle.NEEDS_CONTINUATION)


def test_a_clip_takes_the_gpu_starts_on_wangp_and_is_kept_on_the_mission_as_its_render(docker, tmp_path):
    photo = tmp_path / "me.png"
    photo.write_bytes(b"\x89PNG\r\n" + b"x" * 100)
    posted = []

    async def run():
        from app.core.redis import get_redis

        task_id = await _mission_in(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_wangp([{"status": "running"}], posted))) as c:
            out = await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\clip.mp4",
                                          request={"model_type": "ti2v_2_2", "prompt": "a lamp flickers on",
                                                   "seconds": 5, "resolution": "1280x704"},
                                          image_container=str(photo), client=c)
        holder = await (await get_redis()).get(video_clips.BUSY_KEY)
        return task_id, out, await _get(task_id), holder

    task_id, out, task, holder = asyncio.run(run())
    assert out["success"] and out["job_id"].startswith(f"clip-{str(task_id)[:8]}-") and "Stop now" in out["next"]
    assert docker.switched == [("comfyui", False), ("chatterbox", False), ("wangp", True)]
    sent = posted[0]
    assert sent["model_type"] == "ti2v_2_2" and sent["seconds"] == 5 and sent["resolution"] == "1280x704"
    assert base64.b64decode(sent["image"]).startswith(b"\x89PNG") and sent["image_name"] == "me.png"
    job = task.meta_data["render_job"]
    assert job["kind"] == "clip" and job["service"] == "wangp" and job["voice_paused"] is True
    assert render_jobs.rendering(task.meta_data) is not None
    assert (holder.decode() if isinstance(holder, bytes) else holder) == str(task_id)


def test_a_finished_clip_is_saved_in_the_workspace_and_the_gpu_given_back(docker, monkeypatch, tmp_path):
    dispatched, saved = [], {}

    async def dispatch(task_id, reason=""):
        dispatched.append(reason)
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)

    def write_bytes(host_path, data, overwrite=False):
        saved[host_path] = data
        return SimpleNamespace(accessible=True, exists=True, reason=None)

    monkeypatch.setattr("app.core.workspaces.fs_inspector.write_bytes", write_bytes)
    posted = []
    views = [{"status": "running", "phase": "denoising", "progress": 40},
             {"status": "finished", "seconds": 1260, "facts": FACTS, "log_tail": ["done"]}]

    async def run():
        task_id = await _mission_in(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_wangp(views, posted))) as c:
            await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\assets\\videos\\a.mp4",
                                    request={"model_type": "t2v_1.3B", "prompt": "rain on a window"}, client=c)
            first = await render_jobs.check_once(c)
            second = await render_jobs.check_once(c)
        return task_id, first, second, await _get(task_id), await video_clips.busy_with()

    task_id, first, second, task, holder = asyncio.run(run())
    assert str(task_id) in first["running"] and str(task_id) in second["resumed"] and dispatched == ["render ended"]
    assert saved == {"C:\\x\\assets\\videos\\a.mp4": CLIP}
    facts = task.meta_data["render_result"]
    assert facts["kind"] == "clip" and facts["status"] == "finished" and facts["duration_seconds"] == 5.0
    assert facts["engine"].startswith("WanGP") and facts["model_type"] == "t2v_1.3B"
    assert docker.switched[-2:] == [("wangp", False), ("chatterbox", True)] and holder is None
    assert task.status == lifecycle.QUEUED
    assert not render_jobs.passes(facts)  # a clip is material for the video, never the finished video
    brief = render_jobs.facts_brief(facts)
    assert "THE VIDEO CLIP YOU STARTED HAS FINISHED" in brief and "not the finished video" in brief
    assert "1280x704" in brief and "start_render" in brief


def test_a_failed_clip_comes_back_with_its_reason_and_frees_the_gpu(docker, monkeypatch, tmp_path):
    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    views = [{"status": "failed", "error": "CUDA out of memory", "log_tail": ["step 3/30", "OOM"], "seconds": 90}]

    async def run():
        task_id = await _mission_in(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_wangp(views, []))) as c:
            await video_clips.start(task_id=task_id, host_root="C:\\x", output_host="C:\\x\\b.mp4",
                                    request={"model_type": "infinitetalk", "prompt": "he speaks"}, client=c)
            await render_jobs.check_once(c)
        return await _get(task_id), await video_clips.busy_with()

    task, holder = asyncio.run(run())
    facts = task.meta_data["render_result"]
    assert facts["status"] == "failed" and "CUDA out of memory" in facts["error"]
    brief = render_jobs.facts_brief(facts)
    assert "DID NOT FINISH" in brief and "OOM" in brief and "lighter model" in brief
    assert ("wangp", False) in docker.switched and holder is None


def test_one_clip_at_a_time_and_never_beside_an_image(docker, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "COMFYUI_URL", "http://comfyui:8188")

    async def run():
        from app.core.redis import get_redis

        redis = await get_redis()
        first, second = await _mission_in(tmp_path), await _mission_in(tmp_path)
        await redis.set(video_clips.BUSY_KEY, str(first))
        async with httpx.AsyncClient(transport=httpx.MockTransport(_wangp([{"status": "running"}], []))) as c:
            refused = await video_clips.start(task_id=second, host_root="", output_host="C:\\x\\c.mp4",
                                              request={"model_type": "t2v_1.3B", "prompt": "x"}, client=c)
        try:
            await images.generate("a red apple on a table")
            image = None
        except images.ImageUnavailable as exc:
            image = str(exc)
        await redis.delete(video_clips.BUSY_KEY)
        await redis.set(images.BUSY_KEY, "1")
        async with httpx.AsyncClient(transport=httpx.MockTransport(_wangp([{"status": "running"}], []))) as c:
            busy_card = await video_clips.start(task_id=second, host_root="", output_host="C:\\x\\c.mp4",
                                                request={"model_type": "t2v_1.3B", "prompt": "x"}, client=c)
        await redis.delete(images.BUSY_KEY)
        return refused, image, busy_card

    refused, image, busy_card = asyncio.run(run())
    assert not refused["success"] and "another mission" in refused["error"]
    assert image and "making a video clip" in image
    assert not busy_card["success"] and "making an image" in busy_card["error"]


def test_cancelling_the_mission_stops_its_clip_and_gives_the_gpu_back(docker, tmp_path):
    from app.core.runtime.missions import cancel_mission

    asked = []

    def answer(request):
        asked.append((request.method, request.url.path))
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.method == "POST" and request.url.path == "/jobs":
            return httpx.Response(200, json={"status": "queued"})
        return httpx.Response(200, json={"status": "cancelled", "cancelled": []})

    real = httpx.AsyncClient

    async def run():
        task_id = await _mission_in(tmp_path)
        async with real(transport=httpx.MockTransport(answer)) as c:
            await video_clips.start(task_id=task_id, host_root="", output_host="C:\\x\\d.mp4",
                                    request={"model_type": "t2v_1.3B", "prompt": "x"}, client=c)
        from sqlalchemy import select

        from app.models.task import Task

        import app.core.creative.render_jobs as rj
        import app.core.creative.video_clips as vc

        rj.httpx.AsyncClient = vc.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(answer), **kw)
        try:
            async with AsyncTestingSessionLocal() as db:
                task = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
                await cancel_mission(db, task, actor="richard", reason="cancelled by Richard")
                await db.commit()
        finally:
            rj.httpx.AsyncClient = vc.httpx.AsyncClient = real
        return await _get(task_id), await video_clips.busy_with()

    task, holder = asyncio.run(run())
    assert task.status == lifecycle.CANCELLED and render_jobs.rendering(task.meta_data) is None
    assert any(m == "DELETE" and p.startswith("/jobs/clip-") for m, p in asked)
    assert docker.switched[-2:] == [("wangp", False), ("chatterbox", True)] and holder is None


def test_the_engine_left_running_with_no_clip_is_stopped(docker):
    docker.running.add("wangp")

    async def run():
        return await video_clips.stop_if_idle()

    assert asyncio.run(run())["stopped"] and ("wangp", False) in docker.switched


def test_the_tool_checks_its_inputs_and_is_offered_like_start_render(monkeypatch):
    from app.api.v1.agent_tools import ADDS, JAI_TOOLS
    from app.core.agents.toolbox import WORKSPACE_TOOLS
    from app.core.command.tool_runtime import _TOOL_AUTHORITY, ToolRuntime

    assert "make_video_clip" in JAI_TOOLS and "make_video_clip" in ADDS and _TOOL_AUTHORITY["make_video_clip"] == 3
    spec = WORKSPACE_TOOLS["make_video_clip"]
    for model in video_clips.SUGGESTED:
        assert model in spec.description
    assert "Richard's own" in spec.description and "start_render" in spec.description
    assert "video" in spec.input_schema["properties"] and "lip-synced" in spec.description  # 1 December: lip sync

    runtime = SimpleNamespace(task_id=None, authority_level=3)

    async def no_gate(*a, **k):
        return None

    async def record(*a, **k):
        return None

    runtime._enforce, runtime._record = no_gate, record

    async def call(**kw):
        return await ToolRuntime.make_video_clip(runtime, kw.pop("path", "C:\\x\\a.mp4"), kw.pop("model", "t2v_1.3B"),
                                                 "a prompt", **kw)

    assert "model id" in asyncio.run(call(model="rm -rf /"))["error"]
    assert ".mp4" in asyncio.run(call(path="C:\\x\\a.gif"))["error"]
    assert "width x height" in asyncio.run(call(resolution="huge"))["error"]
    assert "needs a mission" in asyncio.run(call())["error"]


def test_the_studio_is_told_about_clips_and_the_switch_is_listed():
    from app.core.command.mission_org import VIDEO_TOOLS_READY
    from app.core.ops.docker_ops import OPTIONAL_SERVICES, SWITCHABLE

    assert "make_video_clip" in VIDEO_TOOLS_READY and "WanGP" in VIDEO_TOOLS_READY
    assert "wangp" in SWITCHABLE and "WanGP" in SWITCHABLE["wangp"][1] and "wangp" in OPTIONAL_SERVICES
