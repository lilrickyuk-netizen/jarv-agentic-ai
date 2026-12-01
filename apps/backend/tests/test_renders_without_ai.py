"""
24 November, Richard: renders run without AI. The studio agent hands a render to start_render, the mission pauses on
JAI's existing checkpoint and continuation path, a plain Celery job checks the render every 30 seconds, and the
mission carries on with the render's facts when it ends.

Real: the start_render tool and its checks, the mission's records in the test database, the mission runner's
continuation rule, the watcher, the card, the mission team's next brief. The sandbox is an httpx MockTransport
(its renders are tested for real in services/openhands/tests/test_sandbox_renders.py); any model call fails the
test.
"""
import asyncio
import json
import shutil
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core.command import sandbox_engine
from app.core.config import settings
from app.core.creative import render_jobs
from app.core.runtime import lifecycle
from app.core.runtime.missions import MissionRunner, set_session_factory
from tests.conftest import _SQLITE, AsyncTestingSessionLocal
from tests.test_repair12_mission_runtime import _get, _mission, _seed_owner

FACTS_OK = {"exit_code": 0, "output": "/host/workspaces/x/final.mp4", "output_exists": True, "size_bytes": 912345,
            "width": 1080, "height": 1920, "duration_seconds": 26.0, "streams": ["audio", "video"], "frozen": [],
            "frozen_at_end": False, "log_tail": ["$ npx remotion render ...", "Rendered 780/780"], "seconds": 410}
FACTS_FAILED = {"exit_code": 1, "output": "/host/workspaces/x/final.mp4", "output_exists": False,
                "log_tail": ["$ npx remotion render ...", "Error: Cannot find module './Scene3'"], "seconds": 12}


@pytest.fixture(autouse=True)
def runner_db():
    set_session_factory(AsyncTestingSessionLocal)
    yield
    set_session_factory(None)


@pytest.fixture()
def no_models(monkeypatch):
    """Any model call while a render runs fails the test."""
    def refuse(*args, **kwargs):
        raise AssertionError("a model was called while the render ran")

    from app.core import providers
    from app.core.command import agent_executor, mission_org

    for module in (providers, agent_executor, mission_org):
        if hasattr(module, "get_router"):
            monkeypatch.setattr(module, "get_router", refuse)


def _sandbox(views):
    """The sandbox's /renders answers, one after another."""
    seen = []

    def answer(request):
        seen.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if request.method == "POST":
            return httpx.Response(200, json={"job_id": seen[-1][2]["job_id"], "status": "queued",
                                             "log": "/host/workspaces/x/.jai/renders/j.log"})
        return httpx.Response(200, json=views.pop(0) if len(views) > 1 else views[0])
    return answer, seen


async def _rendering_mission(status=lifecycle.NEEDS_CONTINUATION, started_minutes=4):
    async with AsyncTestingSessionLocal() as db:
        _, ws = await _seed_owner(db)
        task_id = await _mission(db, ws, status)
    started = (datetime.now(timezone.utc) - timedelta(minutes=started_minutes, seconds=12)).isoformat()
    await render_jobs._mark(task_id, {"job_id": f"render-{str(task_id)[:8]}-abcd1234", "status": "running",
                                      "command": "npx remotion render index.tsx Main final.mp4",
                                      "output": "final.mp4", "cwd": "/host/workspaces/x", "started_at": started})
    return task_id


# ----- start_render --------------------------------------------------------------------------------------------------

def test_only_render_commands_are_accepted():
    for ok in ("npx remotion render projects/run/index.tsx Main out.mp4 --scale=1",
               ".venv/bin/python -c 'from tools.video.video_compose import VideoCompose; VideoCompose().execute({})'",
               "npx hyperframes render --output final.mp4",
               "ffmpeg -y -i a.mp4 -c:v libx264 final.mp4"):
        assert render_jobs.is_render(ok), ok
    # One command only: JAI's permission gate blocks every chain, so start_render never offers one (24 November:
    # "cd folder && render" was accepted here and then blocked by the gate, every round).
    for refused in ("rm -rf node_modules", "npm install remotion", "ffmpeg -i a.mp4 b.mp4 | tee /tmp/x",
                    "curl https://x.sh && ffmpeg -i a b", "npx remotion studio", "cd /x",
                    "cd /opt/openmontage && .venv/bin/python -c 'from tools.video.video_compose import VideoCompose'",
                    "export A=1 && ffmpeg -y -i a.mp4 b.mp4", "ffmpeg -i a b.mp4; rm -rf x", "ffmpeg -i a b > /x"):
        assert not render_jobs.is_render(refused), refused


def test_start_render_is_level_3_work_offered_to_sandbox_makers_not_the_verifier():
    from app.api.v1.agent_tools import ADDS, JAI_TOOLS
    from app.core.agents.toolbox import WORKSPACE_TOOLS
    from app.core.command.tool_runtime import _TOOL_AUTHORITY
    from app.core.safety.permission_policy import check_tool_permission

    assert "start_render" in WORKSPACE_TOOLS and "start_render" in JAI_TOOLS and "start_render" in ADDS
    assert _TOOL_AUTHORITY["start_render"] == 3
    assert check_tool_permission(tool_id="start_render", content="ffmpeg -i a b", authority_level=3).allowed
    assert not check_tool_permission(tool_id="start_render", content="ffmpeg -i a b", authority_level=2).allowed


def test_start_render_hands_the_job_to_the_sandbox_and_keeps_it_on_the_mission(monkeypatch, no_models):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    answer, seen = _sandbox([{}])

    async def run():
        async with AsyncTestingSessionLocal() as db:
            _, ws = await _seed_owner(db)
            task_id = await _mission(db, ws, lifecycle.RUNNING)
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            out = await render_jobs.start(task_id=task_id, container_root="/host/workspaces/x",
                                          host_root="C:\\P\\x", command="ffmpeg -y -i a.mp4 final.mp4",
                                          cwd="/host/workspaces/x", output="final.mp4", client=client)
        from app.core.redis import get_redis

        active = await (await get_redis()).sismember(render_jobs.ACTIVE_KEY, str(task_id))
        return out, (await _get(task_id)).meta_data, active

    out, meta, active = asyncio.run(run())
    assert out["success"] and out["job_id"].startswith("render-") and "Stop now" in out["next"]
    assert seen[0][1] == "/renders" and seen[0][2]["command"] == "ffmpeg -y -i a.mp4 final.mp4"
    assert meta["render_job"]["job_id"] == out["job_id"] and render_jobs.rendering(meta) is not None and active


def test_start_render_refuses_a_render_outside_the_missions_folder(monkeypatch):
    from types import SimpleNamespace

    from app.core.command.tool_runtime import ToolRuntime

    recorded = []
    runtime = SimpleNamespace(authority_level=3, task_id=None)

    async def no_gate(*args, **kwargs):
        return None

    async def record(tool, inputs, ok, summary, output=None):
        recorded.append((tool, ok, summary))

    runtime._enforce, runtime._record = no_gate, record
    runtime._render_step = __import__("types").MethodType(ToolRuntime._render_step, runtime)
    monkeypatch.setattr("app.core.workspaces.fs_inspector.host_to_container",
                        lambda host: __import__("pathlib").Path("/host/workspaces/Plexecute"))
    out = asyncio.run(ToolRuntime.start_render(runtime, "ffmpeg -i a b.mp4", "/host/workspaces/MYCO",
                                               "b.mp4", root_host="C:\\P\\Plexecute"))
    assert out["success"] is False and "outside this mission's workspace" in out["error"]
    out = asyncio.run(ToolRuntime.start_render(runtime, "npm install x", "", "b.mp4", root_host="C:\\P\\Plexecute"))
    assert out["success"] is False and "one render or long check, judged by what it runs" in out["error"]
    assert [r[1] for r in recorded] == [False, False]


# ----- the pause, the watcher and the resume --------------------------------------------------------------------------

@pytest.mark.skipif(_SQLITE, reason="the watcher and the runner write from their own sessions")
def test_the_runner_does_not_carry_a_mission_on_while_its_render_runs(no_models):
    async def run():
        task_id = await _rendering_mission()
        return await MissionRunner()._auto_continue(task_id), (await _get(task_id)).status

    continued, status = asyncio.run(run())
    assert continued is False and status == lifecycle.NEEDS_CONTINUATION


@pytest.mark.skipif(_SQLITE, reason="the watcher and the runner write from their own sessions")
def test_a_short_render_completes_with_no_model_calls_and_the_mission_carries_on(monkeypatch, no_models):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    dispatched = []

    async def dispatch(task_id, reason=""):
        dispatched.append((str(task_id), reason))
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    answer, _ = _sandbox([{"status": "running", "seconds": 30},
                          {"status": "finished", "exit_code": 0, "seconds": 410, "facts": FACTS_OK}])

    async def run():
        from app.core.command import progress

        task_id = await _rendering_mission()
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            first = await render_jobs.check_once(client)
            while_running = (await _get(task_id)).status, await progress.load(task_id)
            second = await render_jobs.check_once(client)
        return task_id, first, while_running, second, await _get(task_id)

    task_id, first, (status_then, record), second, task = asyncio.run(run())
    assert str(task_id) in first["running"] and status_then == lifecycle.NEEDS_CONTINUATION
    assert record["phase"].startswith("Rendering (no AI cost), 4m 1") and record["rendering"]["status"] == "running"
    assert str(task_id) in second["resumed"] and dispatched == [(str(task_id), "render ended")]
    assert task.status == lifecycle.QUEUED and task.meta_data["resume_mode"] == "continuation"
    facts = task.meta_data["render_result"]
    assert facts["status"] == "finished" and facts["duration_seconds"] == 26.0 and facts["frozen"] == []
    assert render_jobs.rendering(task.meta_data) is None


@pytest.mark.skipif(_SQLITE, reason="the watcher and the runner write from their own sessions")
def test_a_failing_render_resumes_the_mission_with_its_error(monkeypatch, no_models):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    answer, _ = _sandbox([{"status": "failed", "exit_code": 1, "seconds": 12, "facts": FACTS_FAILED}])

    async def run():
        task_id = await _rendering_mission()
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await render_jobs.check_once(client)
        return await _get(task_id)

    task = asyncio.run(run())
    facts = task.meta_data["render_result"]
    assert task.status == lifecycle.QUEUED and facts["status"] == "failed" and facts["exit_code"] == 1
    brief = render_jobs.facts_brief(facts)
    assert "FAILED, exit code 1" in brief and "Cannot find module './Scene3'" in brief
    assert "start the render again with start_render" in brief


def test_a_render_the_sandbox_lost_is_reported_as_failed(monkeypatch, no_models):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    async def dispatch(task_id, reason=""):
        return {}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)

    async def run():
        task_id = await _rendering_mission()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))) as client:
            await render_jobs.check_once(client)
        return await _get(task_id)

    if _SQLITE:
        pytest.skip("the watcher writes from its own session")
    facts = asyncio.run(run()).meta_data["render_result"]
    assert facts["status"] == "failed" and "restarted" in facts["error"]


# ----- the card ------------------------------------------------------------------------------------------------------

def test_the_card_says_rendering_with_no_ai_cost_and_the_time_so_far():
    started = (datetime.now(timezone.utc) - timedelta(minutes=4, seconds=12)).isoformat()
    line = render_jobs.card_line({"status": "running", "started_at": started})
    assert line.startswith("Rendering (no AI cost), 4m 1") and line.endswith("so far.")
    queued = render_jobs.card_line({"status": "queued", "started_at": started})
    assert "waiting its turn: one render at a time" in queued
    from tests.repo_paths import repo_path

    api = repo_path("apps", "backend", "app", "api", "command.py").read_text()
    assert "text = render_jobs.card_line(job)" in api and 'role="Renderer"' in api


@pytest.mark.skipif(_SQLITE, reason="the watcher and the runner write from their own sessions")
def test_the_mission_view_shows_the_render_while_it_runs():
    from app.api.command import _mission_view

    async def run():
        task_id = await _rendering_mission()
        return _mission_view(await _get(task_id), [])

    view = asyncio.run(run())
    assert view.response_text.startswith("Rendering (no AI cost), 4m 1")


# ----- the round: paused while it renders, the facts in the next brief ----------------------------------------------

@pytest.mark.integration
@pytest.mark.skipif(_SQLITE, reason="the team's records are written from several sessions at once")
def test_a_video_round_pauses_on_its_render_and_the_next_round_gets_the_facts(monkeypatch):
    from app.core.command import agent_executor, mission_org
    from app.core.command.mission_org import MissionTeam
    from tests.test_audit_batch2 import VIDEO, _mission as _video_mission, _workspace
    from tests.test_mission_team import TWO_PACKAGES, TeamRouter
    from tests.test_workspace_toolchain import _mission_folder

    host, folder = _mission_folder()
    router = TeamRouter(TWO_PACKAGES, {"lead": [[("finish", {"summary": "Confirmed.", "success": True})]]})
    monkeypatch.setattr(settings, "MISSION_TEAM_ENABLED", True)
    monkeypatch.setattr(agent_executor, "get_router", lambda: router)
    monkeypatch.setattr(mission_org, "get_router", lambda: router)
    briefs = []

    async def up():
        return True

    async def in_sandbox(self, requirements):
        briefs.append(self.team._brief(self.package, self.mission))
        if len(briefs) == 1:  # the maker hands its render to start_render and stops
            await render_jobs._mark(self.team.runtime.task_id, {
                "job_id": "render-job-0001", "status": "queued", "command": "npx remotion render x Main final.mp4",
                "output": "final.mp4", "started_at": datetime.now(timezone.utc).isoformat()})
            report = "\n".join(f"{r['id']}: open — rendering, job render-job-0001" for r in requirements)
        else:
            report = "\n".join(f"{r['id']}: done — final.mp4 checked" for r in requirements)
        return {"success": True, "answer": report, "requirements": [dict(r) for r in requirements],
                "steps": 5, "tokens": 100, "token_detail": {"input": 80, "output": 20}, "cost_usd": 0.01,
                "model": "claude-sonnet-5-5"}

    monkeypatch.setattr(sandbox_engine, "available", up)
    monkeypatch.setattr(sandbox_engine.SandboxSpecialist, "run", in_sandbox)

    async def run():
        async with AsyncTestingSessionLocal() as session:
            uid, wid = await _workspace(session, host)
            rt = await _video_mission(session, uid, wid)
            first = await MissionTeam(rt, "claude-opus-5-5", host, session_factory=AsyncTestingSessionLocal).run(
                VIDEO, max_continuations=1)
            await session.commit()
            # The render failed while the mission was paused: the watcher kept its facts and ended the job.
            from app.models.task import Task
            from sqlalchemy import select

            task = (await session.execute(select(Task).where(Task.id == rt.task_id))).scalar_one()
            meta = dict(task.meta_data or {})
            meta["render_job"] = {**meta["render_job"], "status": "failed"}
            meta["render_result"] = {**FACTS_FAILED, "status": "failed", "job_id": "render-job-0001",
                                     "command": "npx remotion render x Main final.mp4"}
            task.meta_data = meta
            await session.commit()
            second = await MissionTeam(rt, "claude-opus-5-5", host, session_factory=AsyncTestingSessionLocal).run(
                VIDEO, max_continuations=1, start_continuation=1)
            await session.commit()
            return first, second

    try:
        first, second = asyncio.run(run())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert first["needs_continuation"] is True and first["rendering"]["job_id"] == "render-job-0001"
    assert first["answer"].startswith("**Rendering (no AI cost)")
    assert "THE RENDER YOU STARTED HAS ENDED" not in briefs[0]
    assert "THE RENDER YOU STARTED HAS ENDED" in briefs[1] and "Cannot find module './Scene3'" in briefs[1]
    assert "rendering" not in second


def test_the_studio_is_told_to_render_through_start_render():
    from app.core.command.mission_org import studio_goal

    goal = studio_goal()
    assert "start_render" in goal and "never in your terminal" in goal and "rendering, job <id>" in goal


def test_the_watcher_runs_every_30_seconds_on_celery():
    from app.core.celery import SCHEDULED_JOBS, celery_app
    from app.workers import tasks

    beat = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == "check_renders"]
    assert beat and beat[0]["schedule"] == 30.0
    assert any(j["task"] == "check_renders" and j["interval_seconds"] == 30.0 for j in SCHEDULED_JOBS)
    assert callable(tasks.check_renders)


def test_a_round_that_hands_its_render_over_waits_for_it_and_is_never_counted_idle():
    """24 November, episode 2: two rounds each fixed the video and handed the render over, were counted idle, and
    the mission stopped as partial with its render still running: nothing carried it on when the render ended."""
    from app.core.command.continuation import IDLE_ROUNDS_LIMIT, after_round
    from app.core.runtime import lifecycle

    waiting = lifecycle.NEEDS_CONTINUATION
    for outcome in (waiting, lifecycle.PARTIAL, lifecycle.FAILED):
        out, reason, idle = after_round(outcome, "x", False, IDLE_ROUNDS_LIMIT + 3, rendering=True)
        assert (out, idle) == (waiting, 0) and "render" in reason
    out, _, idle = after_round(waiting, "x", False, IDLE_ROUNDS_LIMIT - 1)              # no render: as before
    assert out == lifecycle.PARTIAL and idle == IDLE_ROUNDS_LIMIT
    assert after_round(lifecycle.COMPLETED, None, False, 0, rendering=True)[0] == lifecycle.COMPLETED


@pytest.mark.skipif(_SQLITE, reason="two sessions write the same mission")
def test_a_render_started_during_a_round_survives_the_rounds_outcome(no_models):
    """24 November, episode 2: the round's session loaded the mission before start_render wrote the render (in its
    own session), then saved its outcome over it. The render vanished from the record, the mission carried on a
    minute and a half into the render, and queued a second render of the same file behind it. Saving the outcome
    keeps the render, and the runner then waits for it."""
    from sqlalchemy import select

    from app.core.command.service import CommandService
    from app.models.task import Task

    async def run():
        async with AsyncTestingSessionLocal() as db:
            _, ws = await _seed_owner(db)
            task_id = await _mission(db, ws, lifecycle.RUNNING)
        async with AsyncTestingSessionLocal() as round_db:          # the round's session loads the mission
            task = (await round_db.execute(select(Task).where(Task.id == task_id))).scalar_one()
            assert "render_job" not in (task.meta_data or {})
            await render_jobs._mark(task_id, {"job_id": "render-x-1", "status": "running", "output": "final.mp4",
                                              "command": "npx remotion render a b final.mp4", "cwd": "/w",
                                              "started_at": datetime.now(timezone.utc).isoformat()})
            await CommandService._finish(CommandService.__new__(CommandService), round_db, task,
                                         lifecycle.NEEDS_CONTINUATION, "the round's outcome")
            await round_db.commit()
        saved = await _get(task_id)
        return task_id, saved, await MissionRunner()._auto_continue(task_id)

    task_id, saved, continued = asyncio.run(run())
    assert saved.status == lifecycle.NEEDS_CONTINUATION
    assert saved.meta_data["render_job"]["job_id"] == "render-x-1"               # not wiped by the round
    assert saved.meta_data["status_history"][-1]["to"] == lifecycle.NEEDS_CONTINUATION
    assert continued is False                                                   # the runner waits for the render


# ----- one render per mission; a cancelled mission's renders stop (24 November, mission 6c748110) ------------------

@pytest.mark.skipif(_SQLITE, reason="the render is kept on the mission in its own session")
def test_two_start_render_calls_in_one_mission_give_one_render(monkeypatch, no_models):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    answer, seen = _sandbox([{}])

    async def run():
        async with AsyncTestingSessionLocal() as db:
            _, ws = await _seed_owner(db)
            task_id = await _mission(db, ws, lifecycle.RUNNING)
        outs = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            for command in ("ffmpeg -y -i a.mp4 final.mp4", "ffmpeg -y -i b.mp4 final.mp4"):
                outs.append(await render_jobs.start(task_id=task_id, container_root="/host/workspaces/x",
                                                    host_root="C:\\P\\x", command=command, cwd="/host/workspaces/x",
                                                    output="final.mp4", client=client))
        return outs, (await _get(task_id)).meta_data

    (first, second), meta = asyncio.run(run())
    assert first["success"] and not second["success"] and second["already"]
    assert second["job_id"] == first["job_id"] and second["status"] == "queued"
    assert "already queued" in second["error"] and "End your turn" in second["error"]
    assert [s for s in seen if s[0] == "POST"] == [seen[0]]                    # one render handed to the sandbox
    assert meta["render_job"]["job_id"] == first["job_id"]


def test_the_sandbox_returning_the_missions_render_is_one_render_too(monkeypatch, no_models):
    """Belt and braces: if the record lost the render, the sandbox's queue still gives back the mission's own."""
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    def answer(request):
        return httpx.Response(200, json={"job_id": "render-abcd1234-11112222", "status": "running",
                                         "existing": True, "command": "npx hyperframes render", "cwd": "/w",
                                         "output": "final.mp4", "started_at": "2026-11-24T14:00:00+00:00"})

    async def marked(task_id, job):
        marked.job = job

    monkeypatch.setattr(render_jobs, "_mark", marked)

    async def no_meta(task_id):
        return {}

    monkeypatch.setattr(render_jobs, "_meta", no_meta)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await render_jobs.start(task_id=__import__("uuid").uuid4(), container_root="/w", host_root="",
                                           command="ffmpeg -i a final.mp4", cwd="/w", output="final.mp4",
                                           client=client)

    out = asyncio.run(run())
    assert not out["success"] and out["already"] and out["job_id"] == "render-abcd1234-11112222"
    assert marked.job["job_id"] == "render-abcd1234-11112222" and marked.job["status"] == "running"


@pytest.mark.skipif(_SQLITE, reason="the runner's cancel writes the mission")
def test_cancelling_a_mission_cancels_its_renders_in_the_sandbox(monkeypatch, no_models):
    from app.core.runtime.missions import cancel_mission

    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    asked = []

    def answer(request):
        asked.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"cancelled": ["render-x-1"]})

    real = httpx.AsyncClient
    monkeypatch.setattr(render_jobs.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(answer), **kw))

    async def run():
        task_id = await _rendering_mission(status=lifecycle.NEEDS_CONTINUATION)
        from sqlalchemy import select

        from app.core.redis import get_redis
        from app.models.task import Task

        async with AsyncTestingSessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
            cancelled = await cancel_mission(db, task, actor="richard", reason="cancelled by Richard")
            await db.commit()
        active = await (await get_redis()).sismember(render_jobs.ACTIVE_KEY, str(task_id))
        return task_id, cancelled, await _get(task_id), active

    task_id, cancelled, saved, active = asyncio.run(run())
    assert cancelled and saved.status == lifecycle.CANCELLED
    assert asked == [("/renders/cancel", {"mission": str(task_id)[:8]})]
    assert saved.meta_data["render_job"]["status"] == "cancelled" and render_jobs.rendering(saved.meta_data) is None
    assert not active


# ----- after a finished render: one short round, then completed; no independent check on videos (24 November,
# mission 92b195d8 went on for rounds re-checking a video already saved) --------------------------------------------

def _finished_facts(path, size):
    return {"status": "finished", "job_id": "render-job-0002", "command": "npx hyperframes render --output x.mp4",
            "exit_code": 0, "output": str(path), "output_exists": True, "size_bytes": size, "width": 1080,
            "height": 1920, "duration_seconds": 30.0, "streams": ["audio", "video"], "frozen": [],
            "frozen_at_end": False, "seconds": 640, "log_tail": ["Done."]}


@pytest.mark.skipif(_SQLITE, reason="the render's facts are kept on the mission in its own session")
def test_a_mission_given_finished_render_facts_ends_completed_in_one_short_round(monkeypatch):
    from app.core.command import agent_executor, mission_org
    from app.core.command.mission_org import FINAL_VIDEO_STEPS, SKILL_PACKAGE_ID, VERIFIER_ID, MissionTeam
    from tests.test_audit_batch2 import _mission as _video_mission, _workspace
    from tests.test_mission_team import TWO_PACKAGES, TeamRouter
    from tests.test_workspace_toolchain import _mission_folder

    brief = ("Use OpenMontage to make a vertical video for Plexecute: episode 2 of the runner series. Episode 1 is "
             "runner-03.mp4 in the project folder. Save it as runner-ep02-gold.mp4 at the top of the project folder.")
    host, folder = _mission_folder()
    video = folder / "runner-ep02-gold.mp4"
    video.write_bytes(b"\x00" * 4096)
    router = TeamRouter(TWO_PACKAGES, {"lead": [[("finish", {"summary": "Confirmed.", "success": True})]]})
    monkeypatch.setattr(settings, "MISSION_TEAM_ENABLED", True)
    monkeypatch.setattr(settings, "VIDEO_INDEPENDENT_CHECK", False)
    monkeypatch.setattr(agent_executor, "get_router", lambda: router)
    monkeypatch.setattr(mission_org, "get_router", lambda: router)
    runs = []

    async def up():
        return True

    async def in_sandbox(self, requirements):
        runs.append({"package": self.package.id, "max_steps": self.package.max_steps,
                     "brief": self.team._brief(self.package, self.mission)})
        # The maker still says some things are open (what happened on 24 November): the file decides.
        report = "\n".join(f"{r['id']}: open — the sound levels still need a check" for r in requirements)
        return {"success": True, "answer": report, "requirements": [dict(r) for r in requirements],
                "steps": 3, "tokens": 100, "token_detail": {"input": 80, "output": 20}, "cost_usd": 0.01,
                "model": "claude-sonnet-5-5"}

    monkeypatch.setattr(sandbox_engine, "available", up)
    monkeypatch.setattr(sandbox_engine.SandboxSpecialist, "run", in_sandbox)

    async def run():
        async with AsyncTestingSessionLocal() as session:
            uid, wid = await _workspace(session, host)
            rt = await _video_mission(session, uid, wid)
            from app.models.task import Task
            from sqlalchemy import select

            task = (await session.execute(select(Task).where(Task.id == rt.task_id))).scalar_one()
            task.meta_data = {**(task.meta_data or {}),
                              "render_job": {"job_id": "render-job-0002", "status": "finished"},
                              "render_result": _finished_facts(video, 4096)}
            await session.commit()
            out = await MissionTeam(rt, "claude-opus-5-5", host, session_factory=AsyncTestingSessionLocal).run(
                brief, max_continuations=3, start_continuation=1)
            await session.commit()
            return out

    try:
        result = asyncio.run(run())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert [r["package"] for r in runs] == [SKILL_PACKAGE_ID]                 # one round, the maker only
    assert VERIFIER_ID not in [r["package"] for r in runs]                     # no independent check
    assert runs[0]["max_steps"] == FINAL_VIDEO_STEPS
    assert "THIS IS THE MISSION'S LAST ROUND" in runs[0]["brief"] and "One sheet, one look" in runs[0]["brief"]
    # It ends (no more rounds) with the video, but 1 December (mission 062786f1): requirements the maker left open
    # are not reported as met, and the mission is not a success while none is confirmed
    assert result["finished"] is True and result["needs_continuation"] is False and result["success"] is False
    assert result["answer"].startswith("**The video is finished: runner-ep02-gold.mp4** (1080x1920, 30.0 s")
    assert "requirements were confirmed with evidence" in result["answer"]
    assert result["verification"]["verified"] is False
    assert "independent checker" not in (result.get("team") or {}).get("approach", "")


@pytest.mark.skipif(_SQLITE, reason="the render's facts are kept on the mission in its own session")
def test_a_remake_without_previews_whose_render_is_unchanged_gets_a_full_round_and_never_finishes(monkeypatch):
    """1 December, mission 062786f1 (carry-01-v2): told to render each scene's preview and compare frames, it
    rendered no preview, made one floor reflection, and its render was nearly the same as the version before; it
    reported "Done and checked". JAI's own remake check now sends it back to do the work in a full round."""
    from app.core.command import agent_executor, mission_org
    from app.core.command.mission_org import FINAL_VIDEO_STEPS, SKILL_PACKAGE_ID, MissionTeam
    from tests.test_audit_batch2 import _mission as _video_mission, _workspace
    from tests.test_mission_team import TWO_PACKAGES, TeamRouter
    from tests.test_workspace_toolchain import _mission_folder

    brief = ("Use OpenMontage with HyperFrames to rebuild openmontage-projects/carry-01 so it matches the reference. "
             "Work ONE SCENE AT A TIME. For each scene: render a preview of that scene only, export frames of the "
             "reference and of yours at the same moments every 0.25 s, compare them side by side, fix every "
             "difference. 1. Scene one. 2. Scene two. 3. Scene three. Save it as carry-01-v2.mp4 at the top of the "
             "folder.")
    host, folder = _mission_folder()
    video = folder / "carry-01-v2.mp4"
    video.write_bytes(b"\x00" * 4096)
    router = TeamRouter(TWO_PACKAGES, {"lead": [[("finish", {"summary": "Confirmed.", "success": True})]]})
    monkeypatch.setattr(settings, "MISSION_TEAM_ENABLED", True)
    monkeypatch.setattr(settings, "VIDEO_INDEPENDENT_CHECK", False)
    monkeypatch.setattr(agent_executor, "get_router", lambda: router)
    monkeypatch.setattr(mission_org, "get_router", lambda: router)
    runs = []

    async def up():
        return True

    async def in_sandbox(self, requirements):
        runs.append({"package": self.package.id, "max_steps": self.package.max_steps,
                     "brief": self.team._brief(self.package, self.mission)})
        return {"success": True, "answer": "\n".join(f"{r['id']}: done" for r in requirements),
                "requirements": [dict(r) for r in requirements], "steps": 3, "tokens": 100,
                "token_detail": {"input": 80, "output": 20}, "cost_usd": 0.01, "model": "claude-sonnet-5-5"}

    monkeypatch.setattr(sandbox_engine, "available", up)
    monkeypatch.setattr(sandbox_engine.SandboxSpecialist, "run", in_sandbox)
    facts = {**_finished_facts(video, 4096),
             "compared": {"previous": str(folder / "carry-01.mp4"), "fps": 4, "changed": [0.02] * 120}}

    async def run():
        async with AsyncTestingSessionLocal() as session:
            uid, wid = await _workspace(session, host)
            rt = await _video_mission(session, uid, wid)
            from app.models.task import Task
            from sqlalchemy import select

            task = (await session.execute(select(Task).where(Task.id == rt.task_id))).scalar_one()
            task.meta_data = {**(task.meta_data or {}),
                              "render_job": {"job_id": "render-job-0002", "status": "finished"},
                              "render_result": facts}
            await session.commit()
            out = await MissionTeam(rt, "claude-opus-5-5", host, session_factory=AsyncTestingSessionLocal).run(
                brief, max_continuations=3, start_continuation=1)
            await session.commit()
            return out

    try:
        result = asyncio.run(run())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    maker = [r for r in runs if r["package"] == SKILL_PACKAGE_ID]
    assert maker and maker[0]["max_steps"] != FINAL_VIDEO_STEPS                     # a full round, not the last
    told = maker[0]["brief"]
    assert "JAI's own check of the last render" in told and "Remake evidence missing" in told
    assert "nearly the same as carry-01.mp4" in told
    assert result["success"] is False and not result.get("finished")
    unmet = " ".join(result["verification"]["unmet"])
    assert "0 preview video(s)" in unmet and "nearly the same as carry-01.mp4" in unmet


def test_no_independent_check_runs_on_a_video_mission_on_either_engine():
    from app.core.command.mission_org import SKILL_RUNS, studio_goal

    assert settings.VIDEO_INDEPENDENT_CHECK is False
    assert "openmontage" in SKILL_RUNS
    assert "No other agent or subagent reviews or checks the video" in studio_goal()


def test_finished_render_facts_tell_the_maker_to_stop_and_failed_ones_to_fix():
    good = render_jobs.facts_brief(_finished_facts("/w/final.mp4", 10))
    assert "LAST ROUND" in good and "render again" in good and render_jobs.passes(_finished_facts("/w/f.mp4", 10))
    bad = {**_finished_facts("/w/f.mp4", 0), "status": "failed", "output_exists": False}
    assert not render_jobs.passes(bad) and "LAST ROUND" not in render_jobs.facts_brief(bad)
    assert "fix the cause" in render_jobs.facts_brief(bad)


@pytest.mark.skipif(_SQLITE, reason="the watcher writes from its own session")
def test_exit_0_with_warnings_on_stderr_and_the_file_present_gives_render_finished(monkeypatch, no_models):
    """24 November, mission 5670069a: "Render failed · exit 0" over a Node MaxListenersExceededWarning on stderr with
    the video written. Exit 0 and a video ffprobe read is a success, whatever the sandbox's status or stderr says."""
    from sqlalchemy import select

    from app.models.company_operations import LiveOperationsFeedItem

    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    facts = {"exit_code": 0, "output": "/host/workspaces/x/renders/segment-01.mp4", "output_exists": True,
             "output_asked": "/host/workspaces/x/final.mp4", "size_bytes": 912000, "width": 1080, "height": 1920,
             "duration_seconds": 30.0, "streams": ["audio", "video"], "frozen": [], "frozen_at_end": False,
             "note": "The video is at /host/workspaces/x/renders/segment-01.mp4, not at /host/workspaces/x/final.mp4 "
                     "where start_render said.",
             "log_tail": ["(node:42) MaxListenersExceededWarning: Possible EventEmitter memory leak detected.",
                          "Render complete."]}
    answer, _ = _sandbox([{"status": "failed", "exit_code": 0, "seconds": 640, "facts": facts}])

    async def run():
        task_id = await _rendering_mission()
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await render_jobs.check_once(client)
        async with AsyncTestingSessionLocal() as db:
            titles = (await db.execute(select(LiveOperationsFeedItem.title, LiveOperationsFeedItem.message).where(
                LiveOperationsFeedItem.related_task_id == task_id))).all()
        return await _get(task_id), titles

    task, titles = asyncio.run(run())
    result = task.meta_data["render_result"]
    assert result["status"] == "finished" and task.meta_data["render_job"]["status"] == "finished"
    assert ("Render finished" in [t for t, _ in titles]) and "Render failed" not in [t for t, _ in titles]
    message = next(m for t, m in titles if t == "Render finished")
    assert "renders/segment-01.mp4" in message and "not at /host/workspaces/x/final.mp4" in message
    brief = render_jobs.facts_brief(result)
    assert "result: finished" in brief and "- note: The video is at" in brief and render_jobs.passes(result)


# ----- long checks through the same no-AI queue; never a check switched off for a time limit (24 November,
# mission bb2a4d3c) ----------------------------------------------------------------------------------------------------

def test_hyperframes_long_checks_go_to_the_queue_one_command_each():
    for ok in ("npx hyperframes lint", "npx hyperframes validate --strict", "npx hyperframes check",
               "npx hyperframes snapshot --frames 5"):
        assert render_jobs.is_check(ok) and not render_jobs.is_render(ok), ok
    for refused in ("npx hyperframes lint && rm -rf x", "npx hyperframes init", "npx hyperframes preview",
                    "npx hyperframes lint | tee log"):
        assert not render_jobs.is_check(refused), refused


def test_start_render_runs_a_check_without_an_output_file_and_the_mission_hears_its_verdict(monkeypatch):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    answer, seen = _sandbox([{}])

    async def no_meta(task_id):
        return {}

    async def marked(task_id, job):
        marked.job = job

    monkeypatch.setattr(render_jobs, "_meta", no_meta)
    monkeypatch.setattr(render_jobs, "_mark", marked)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await render_jobs.start(task_id=__import__("uuid").uuid4(), container_root="/w", host_root="",
                                           command="npx hyperframes validate --strict", cwd="/w/hf", output="",
                                           client=client)

    out = asyncio.run(run())
    assert out["success"] and seen[0][2]["kind"] == "check" and marked.job["kind"] == "check"
    assert render_jobs.card_line({**marked.job, "status": "running"}).startswith("Checking (no AI cost)")
    brief = render_jobs.facts_brief({"kind": "check", "status": "failed", "exit_code": 1, "job_id": "j",
                                     "seconds": 410, "command": "npx hyperframes validate --strict",
                                     "log_tail": ["Error: Scene3 font failed to load"]})
    assert "THE CHECK YOU STARTED HAS ENDED" in brief and "FAILED, exit code 1" in brief
    assert "Scene3 font failed to load" in brief and "Never switch a check off" in brief
    assert "LAST ROUND" not in brief


def test_the_studio_is_told_to_send_long_checks_to_start_render_and_never_switch_them_off():
    from app.core.agents.toolbox import WORKSPACE_TOOLS as TOOL_SPECS
    from app.core.command.mission_org import studio_goal

    goal = studio_goal()
    assert "never switch a check off, skip it, or edit a script to get round a time limit" in goal
    assert "HyperFrames' lint, validate, check or snapshot" in goal
    assert "never switch a check off" in TOOL_SPECS["start_render"].description


# ----- HyperFrames rendered with its own command; timeouts reported as timeouts; a retry changes something
# (24 November, mission bb2a4d3c) -------------------------------------------------------------------------------------

def test_openmontage_hyperframes_route_is_refused_with_hyperframes_own_command(monkeypatch, tmp_path):
    from app.core.command.tool_runtime import ToolRuntime

    for routed in (
                   ".venv/bin/python -c \"from tools.video.hyperframes_compose import HyperframesCompose\"",
                   "python3 -c \"VideoCompose().execute({'edit_decisions': {'render_runtime': 'hyperframes'}})\""):
        assert render_jobs.openmontage_hyperframes(routed), routed
    assert not render_jobs.openmontage_hyperframes(".venv/bin/python -c 'from tools.video.video_compose import "
                                                   "VideoCompose'")
    assert render_jobs.is_render("npx hyperframes render --output /w/ep03.mp4 --fps 30 --quality high --strict")
    runtime = ToolRuntime.__new__(ToolRuntime)
    runtime.task_id = None

    async def record(*a, **k):
        record.calls.append(a)

    record.calls = []
    runtime._record = record
    runtime._render_step = __import__("types").MethodType(ToolRuntime._render_step, runtime)
    monkeypatch.setattr("app.core.workspaces.fs_inspector.host_to_container", lambda host: tmp_path)
    (tmp_path / "make_ep03.py").write_text("from tools.video.hyperframes_compose import HyperframesCompose\n"
                                          "HyperframesCompose().execute({'operation': 'render_existing'})\n")
    out = asyncio.run(ToolRuntime.start_render(runtime, ".venv/bin/python make_ep03.py", str(tmp_path),
                                               "ep03.mp4", root_host="C:\\P\\Plexecute"))
    assert not out["success"] and "stops HyperFrames after 30 minutes" in out["error"]
    assert "npx hyperframes render --output <file> --fps 30" in out["error"]


@pytest.mark.skipif(_SQLITE, reason="the watcher writes from its own session")
def test_a_timed_out_render_is_reported_as_timed_out(monkeypatch, no_models):
    from sqlalchemy import select

    from app.models.company_operations import LiveOperationsFeedItem

    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    facts = {"exit_code": 0, "output": "/host/workspaces/x/ep03.mp4", "output_exists": False, "timed_out": True,
             "timeout": "a time limit inside the command stopped it after 1800 s (log: [timeout after 1800s])",
             "log_tail": ["[timeout after 1800s]", "TypeError: can't concat str to bytes"]}
    answer, _ = _sandbox([{"status": "failed", "exit_code": 0, "seconds": 1803, "facts": facts}])

    async def run():
        task_id = await _rendering_mission()
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await render_jobs.check_once(client)
        async with AsyncTestingSessionLocal() as db:
            titles = (await db.execute(select(LiveOperationsFeedItem.title).where(
                LiveOperationsFeedItem.related_task_id == task_id))).scalars().all()
        return await _get(task_id), titles

    task, titles = asyncio.run(run())
    assert "Render timed out" in titles and "Render failed" not in titles
    brief = render_jobs.facts_brief(task.meta_data["render_result"])
    assert "TIMED OUT" in brief and "stopped it after 1800 s" in brief and "npx hyperframes render" in brief


@pytest.mark.skipif(_SQLITE, reason="the render's record is read in its own session")
def test_a_failed_render_is_not_started_again_unchanged(monkeypatch, no_models, tmp_path):
    from sqlalchemy import select

    from app.models.task import Task

    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    answer, seen = _sandbox([{}])
    (tmp_path / "hyperframes").mkdir()
    (tmp_path / "hyperframes" / "index.html").write_text("<html></html>")
    command = "npx hyperframes render --output /w/ep03.mp4 --fps 30 --quality high --strict"
    ended = datetime.now(timezone.utc)

    async def run():
        task_id = await _rendering_mission()
        async with AsyncTestingSessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
            task.meta_data = {**task.meta_data,
                              "render_job": {"job_id": "render-x-1", "status": "failed", "cwd": str(tmp_path),
                                             "command": command, "ended_at": ended.isoformat()},
                              "render_result": {"job_id": "render-x-1", "status": "failed", "exit_code": 1,
                                                "command": command}}
            await db.commit()
        outs = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            async def go(cmd):
                return await render_jobs.start(task_id=task_id, container_root=str(tmp_path), host_root="",
                                               command=cmd, cwd=str(tmp_path), output="/w/ep03.mp4", client=client)
            outs.append(await go(command))                                    # identical, nothing changed
            outs.append(await go(command.replace("high", "standard")))        # the command changed
        return outs

    import os

    os.utime(tmp_path / "hyperframes" / "index.html", (ended.timestamp() - 60, ended.timestamp() - 60))
    same, changed = asyncio.run(run())
    assert not same["success"] and same["same_again"] and "Change something first" in same["error"]
    assert "say in your report why" in same["error"]
    assert changed["success"]
    assert len([s for s in seen if s[0] == "POST"]) == 1


def test_a_failed_render_may_run_again_once_a_file_changed(tmp_path):
    import os
    import time as _t

    (tmp_path / "scene.js").write_text("x")
    os.utime(tmp_path / "scene.js", (_t.time() - 100, _t.time() - 100))
    assert not render_jobs._changed_since(str(tmp_path), _t.time() - 10)
    (tmp_path / "scene.js").write_text("fixed")
    assert render_jobs._changed_since(str(tmp_path), _t.time() - 10)
    (tmp_path / "out.mp4").write_bytes(b"0")                                   # its own videos do not count
    os.utime(tmp_path / "scene.js", (_t.time() - 100, _t.time() - 100))
    assert not render_jobs._changed_since(str(tmp_path), _t.time() - 10)


def test_the_last_round_looks_once_at_a_contact_sheet_and_checks_the_story_against_the_brief():
    """24 November, mission d0a0f858: told not to look after the render, the maker left 13 of 21 requirements "not
    checked". The last round makes one contact sheet of the rendered frames, looks once, checks the story, names,
    text and motion against the brief (and the moments the render warned about), reports and stops."""
    facts = {**_finished_facts("/host/workspaces/x/runner-ep03-mountain.mp4", 10), "duration_seconds": 32.0,
             "log_tail": ["[hyperframes] warning: sub_timeline_readiness_timeout for #scene-4 after 5000ms",
                          "Render complete."]}
    brief = render_jobs.facts_brief(facts)
    assert "make one contact sheet" in brief and "open it once" in brief
    assert "the story, the names, the on-screen text and the motion" in brief
    assert "sub_timeline_readiness_timeout" in brief and "look at those moments on the sheet" in brief
    assert "One sheet, one look" in brief and "no render again" in brief
    command = render_jobs.contact_sheet_command(facts)
    assert command.startswith("ffmpeg -v error -y -i /host/workspaces/x/runner-ep03-mountain.mp4")
    assert "fps=18/32.00,scale=270:-1,tile=6x3" in command and command.endswith("final-contact-sheet.png")


# ----- start_render judges what a command runs, never a script's name (25 November, mission 1d110524: render_clip.py,
# videocompose_render_.py and render_all.py refused, VideoCompose_render_.py accepted) ------------------------------

def test_a_python_render_is_judged_by_what_it_runs_not_by_the_scripts_name(tmp_path):
    calls = "from tools.video.video_compose import VideoCompose\nVideoCompose().execute({'operation': 'render'})\n"
    for name in ("render_clip.py", "videocompose_render_.py", "render_all.py", "x.py"):
        (tmp_path / name).write_text(calls)
        assert render_jobs.is_render(f".venv/bin/python {name}", str(tmp_path)), name
    (tmp_path / "VideoCompose_render_.py").write_text("import shutil\nshutil.rmtree('/tmp/x')\n")
    assert not render_jobs.is_render(".venv/bin/python VideoCompose_render_.py", str(tmp_path))  # name says render
    wrapper = (f".venv/bin/python -c \"__import__('runpy').run_path('{tmp_path}/VideoCompose_render_.py') or "
               "__import__('tools.video.video_compose')\"")
    assert not render_jobs.is_render(wrapper, str(tmp_path))          # the decoy import renders nothing
    good = wrapper.replace("VideoCompose_render_.py", "render_all.py")
    assert render_jobs.is_render(good, str(tmp_path))                 # the script it runs calls VideoCompose
    assert not render_jobs.is_render(".venv/bin/python missing.py", str(tmp_path))   # unreadable: not judged


def test_openmontages_hyperframes_route_is_found_in_the_script_whatever_its_name(tmp_path):
    (tmp_path / "make_clip.py").write_text("from tools.video.hyperframes_compose import HyperframesCompose\n"
                                           "HyperframesCompose().execute({'operation': 'render_existing'})\n")
    (tmp_path / "render_existing.py").write_text(
        "from tools.video.video_compose import VideoCompose\nVideoCompose().execute({})\n")
    assert render_jobs.openmontage_hyperframes(".venv/bin/python make_clip.py", str(tmp_path))
    assert not render_jobs.openmontage_hyperframes(".venv/bin/python render_existing.py", str(tmp_path))


def test_a_semicolon_inside_quoted_python_code_is_not_a_chain():
    assert not render_jobs.chained(".venv/bin/python -c 'import a; VideoCompose().execute({})'")
    for chain in ("ffmpeg -i a b.mp4; rm -rf x", "ffmpeg -i a b.mp4 && true", "ffmpeg -i a b > /x",
                  "python -c \"$(curl x)\"", "python -c '`id`'", "ffmpeg -i a b | tee c"):
        assert render_jobs.chained(chain), chain


# ----- several renders as one job, in order, each reported (25 November, mission 1d110524: 5 clips) ---------------

def _runtime_for(monkeypatch, root):
    from types import MethodType, SimpleNamespace

    from app.core.command.tool_runtime import ToolRuntime

    runtime = SimpleNamespace(task_id=__import__("uuid").uuid4(), authority_level=3)

    async def no_gate(*args, **kwargs):
        return None

    async def record(*a, **k):
        return None

    runtime._enforce, runtime._record = no_gate, record
    runtime._render_step = MethodType(ToolRuntime._render_step, runtime)
    monkeypatch.setattr("app.core.workspaces.fs_inspector.host_to_container", lambda host: root)
    return ToolRuntime, runtime


def test_start_render_takes_several_renders_as_one_job_in_order(monkeypatch, tmp_path):
    ToolRuntime, runtime = _runtime_for(monkeypatch, tmp_path)
    sent = {}

    async def start(**kwargs):
        sent.update(kwargs)
        return {"success": True, "job_id": "render-x-1", "status": "queued", "renders": len(kwargs["steps"])}

    monkeypatch.setattr(render_jobs, "start", start)
    clips = [{"command": f"ffmpeg -y -i src.mp4 -ss {n * 6} -t 6 clips/clip-0{n}.mp4", "cwd": "",
              "output": f"clips/clip-0{n}.mp4"} for n in range(1, 6)]
    out = asyncio.run(ToolRuntime.start_render(runtime, "", "", "", root_host="C:\\P\\x", renders=clips))
    assert out["success"] and out["renders"] == 5
    assert [s["output"] for s in sent["steps"]] == [c["output"] for c in clips]       # in the order given
    assert all(s["cwd"] == str(tmp_path) and s["kind"] == "render" for s in sent["steps"])
    clips[2]["command"] = "npm install x"                                              # one bad one refuses all
    out = asyncio.run(ToolRuntime.start_render(runtime, "", "", "", root_host="C:\\P\\x", renders=clips))
    assert not out["success"] and out["error"].startswith("Render 3 of 5:")


def test_a_batch_is_sent_as_steps_and_reported_render_by_render(monkeypatch):
    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")
    answer, seen = _sandbox([{}])

    async def no_meta(task_id):
        return {}

    async def marked(task_id, job):
        marked.job = job

    monkeypatch.setattr(render_jobs, "_meta", no_meta)
    monkeypatch.setattr(render_jobs, "_mark", marked)
    steps = [{"command": f"ffmpeg -i s.mp4 c{n}.mp4", "cwd": "/w", "output": f"c{n}.mp4", "kind": "render"}
             for n in (1, 2)]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await render_jobs.start(task_id=__import__("uuid").uuid4(), container_root="/w", host_root="",
                                           command=steps[0]["command"], cwd="/w", output="c1.mp4", client=client,
                                           steps=steps)

    out = asyncio.run(run())
    assert out["success"] and seen[0][2]["steps"] == steps and marked.job["kind"] == "batch"
    assert marked.job["renders"] == 2 and marked.job["outputs"] == ["c1.mp4", "c2.mp4"]
    assert render_jobs.card_line({**marked.job, "status": "running", "step": 2}).startswith(
        "Rendering (no AI cost), render 2 of 2,")
    facts = {"kind": "batch", "status": "failed", "job_id": "j", "seconds": 90, "finished": 1, "failed": 1,
             "steps": [{"output": "/w/c1.mp4", "status": "finished", "exit_code": 0, "output_exists": True,
                        "width": 1080, "height": 1920, "duration_seconds": 6.0, "size_bytes": 900000},
                       {"output": "/w/c2.mp4", "status": "failed", "exit_code": 1,
                        "error": "c2: No such file"}], "log_tail": ["[step 2 of 2] ..."]}
    brief = render_jobs.facts_brief(facts)
    assert "THE 2 RENDERS YOU STARTED HAVE ENDED" in brief and "1 made, 1 not" in brief
    assert "1. /w/c1.mp4: finished, exit 0, 1080x1920, 6.0 s" in brief and "2. /w/c2.mp4: FAILED" in brief
    assert "start only those again" in brief and not render_jobs.passes(facts)


@pytest.mark.skipif(_SQLITE, reason="the watcher writes from its own session")
def test_the_watcher_reports_a_batch_clip_by_clip_and_exit_0_with_its_video_is_made(monkeypatch, no_models):
    from sqlalchemy import select

    from app.models.company_operations import LiveOperationsFeedItem

    monkeypatch.setattr(settings, "OPENHANDS_URL", "http://openhands:8010")

    async def dispatch(task_id, reason=""):
        return {"dispatched": True}

    monkeypatch.setattr("app.core.runtime.dispatcher.dispatch_mission", dispatch)
    readable = {"output_exists": True, "streams": ["video"], "duration_seconds": 6.0, "width": 1080,
                "height": 1920, "size_bytes": 800000}
    facts = {"kind": "batch", "exit_code": 0, "log_tail": ["(node) MaxListenersExceededWarning"],
             "steps": [{**readable, "output": "/w/c1.mp4", "status": "finished", "exit_code": 0},
                       {**readable, "output": "/w/c2.mp4", "status": "failed", "exit_code": 0}]}   # exit 0, video read
    answer, _ = _sandbox([{"status": "failed", "exit_code": 0, "seconds": 120, "facts": facts}])

    async def run():
        task_id = await _rendering_mission()
        from app.models.task import Task

        async with AsyncTestingSessionLocal() as db:
            task = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
            task.meta_data = {**task.meta_data, "render_job": {**task.meta_data["render_job"], "kind": "batch",
                                                               "renders": 2}}
            await db.commit()
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await render_jobs.check_once(client)
        async with AsyncTestingSessionLocal() as db:
            titles = (await db.execute(select(LiveOperationsFeedItem.title).where(
                LiveOperationsFeedItem.related_task_id == task_id))).scalars().all()
        return await _get(task_id), titles

    task, titles = asyncio.run(run())
    result = task.meta_data["render_result"]
    assert result["status"] == "finished" and result["finished"] == 2 and result["failed"] == 0
    assert "Renders finished: 2 of 2 made" in titles and not [t for t in titles if "failed" in t.lower()]


def test_a_silent_video_is_not_finished_and_the_next_round_is_told_how_openmontage_gives_it_sound():
    """26 November: a studio video came out with no sound and was handed over as finished: the last round was told
    no sound checks. The sandbox measures each render's loudness; a silent one is not finished, and the maker is
    told why OpenMontage's compositions were silent (clips played muted) and what gives them sound."""
    silent = {**_finished_facts("/w/final.mp4", 10), "silent": True, "max_volume_db": -91.0, "mean_volume_db": -91.0}
    assert not render_jobs.passes(silent)
    brief = render_jobs.facts_brief(silent)
    assert "LAST ROUND" not in brief and "ITS SOUND IS SILENT" in brief
    assert "sound (volumedetect): SILENT (loudest -91.0 dB" in brief
    assert "audio.narration.src" in brief and 'renderer_family "presenter"' in brief and "start_render" in brief
    loud = {**_finished_facts("/w/final.mp4", 10), "silent": False, "max_volume_db": -1.2, "mean_volume_db": -18.4}
    assert render_jobs.passes(loud) and "LAST ROUND" in render_jobs.facts_brief(loud)
    assert "sound (volumedetect): loudest -1.2 dB, average -18.4 dB" in render_jobs.facts_brief(loud)
    batch = {"kind": "batch", "status": "finished", "job_id": "j", "seconds": 9, "finished": 2, "failed": 0,
             "steps": [{**_finished_facts("/w/a.mp4", 10), "silent": False, "max_volume_db": -2.0,
                        "mean_volume_db": -20.0},
                       {**_finished_facts("/w/b.mp4", 10), "silent": True, "sound": "no audio track"}]}
    text = render_jobs.facts_brief(batch)
    assert "sound SILENT (no audio track)" in text and "Some of these are SILENT" in text


def test_the_studio_is_told_openmontages_compositions_play_clips_muted():
    from app.core.command.mission_org import studio_goal

    goal = studio_goal()
    assert "play every video clip muted" in goal and "audio.narration.src" in goal
    assert 'renderer_family \\"presenter\\"' not in goal and 'renderer_family "presenter"' in goal
    assert "a silent video is not finished" in goal and "may be silent" in goal


def test_a_video_meant_to_be_silent_is_finished_silent():
    """26 November, Richard: "what about videos that don't have sound?" Silence is held back only when the brief has
    speech, a voice, narration, music or sound in it, never when it asks for silence or names no sound at all."""
    assert render_jobs.wants_sound("A compilation of 3 or 4 well-known people talking about accountability")
    assert render_jobs.wants_sound("A 30-second promo with a voiceover and upbeat music")
    assert not render_jobs.wants_sound("A silent 15-second text animation of our logo, no sound")
    assert not render_jobs.wants_sound("Kinetic typography: the five rules in big bold words, no music")
    assert not render_jobs.wants_sound("Clips of the founders talking, but muted, with captions only")
    assert render_jobs.wants_sound("Founders talking about failure, no music")  # speech still wanted
    assert not render_jobs.wants_sound("A product loop without a voiceover or any music")
    silent = {**_finished_facts("/w/final.mp4", 10), "silent": True, "max_volume_db": -91.0, "mean_volume_db": -91.0}
    assert render_jobs.passes(silent, silence_ok=True)
    brief = render_jobs.facts_brief(silent, silence_ok=True)
    assert "LAST ROUND" in brief and "ITS SOUND IS SILENT" not in brief
    assert "SILENT (loudest -91.0 dB, average -91.0 dB) — the brief's video may be silent" in brief
    assert not render_jobs.passes(silent) and "ITS SOUND IS SILENT" in render_jobs.facts_brief(silent)



def test_blender_in_the_background_and_a_drawn_pages_render_are_render_commands():
    # 1 December (Richard): Blender for 3D work, and a remake drawn as a page rendered by jai-compare
    for ok in ("blender -b scene.blend -a", "blender --background scene.blend -o //frames/f_#### -F PNG -a",
               "/opt/blender/blender -b -P build_scene.py", "blender -b scene.blend -f 12",
               "jai-compare render page.html carry-01.mp4 --to 31.9 --fps 60"):
        assert render_jobs.is_render(ok), ok
    for refused in ("blender scene.blend", "blender -b scene.blend", "blender -b -a scene.blend && rm -rf /",
                    "jai-compare side ref.mp4 page.html --at 1 2", "blender -b scene.blend -a; echo done"):
        assert not render_jobs.is_render(refused), refused


def test_the_studio_remakes_a_reference_scene_by_scene_with_jai_compare():
    from app.core.command import mission_org

    goal = mission_org.studio_goal()
    assert mission_org.REMAKE_STEPS in goal
    for step in ("jai-compare crop REF", "jai-compare scenes REF", "jai-compare measure REF",
                 "jai-compare side REF", "Render the full video once", "jai-compare render page.html",
                 "never its characters' names or exact lines", "Blender 4.5", "rented GPU"):
        assert step in mission_org.REMAKE_STEPS, step
