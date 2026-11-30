"""
30 November, mission f576b4e9 (Claude Agent SDK engine): every tool call logged "tool feed write failed" and "tool
audit write failed" ("concurrent operations are not permitted", "Session is already flushing", "Session is in
'prepared' state"). The feed line and audit entry were written through the mission's own AsyncSession while other
tasks used it, and SQLAlchemy's AsyncSession is not safe for concurrent tasks: each needs its own. The mission card
showed no tool lines and the audit log missed the actions. Each record is now written in a session of its own.
Real: the test database and ToolRuntime._record; nothing spends credit.
"""
from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.core.command.tool_runtime import ToolRuntime
from app.models.task import Task
from tests.conftest import AsyncTestingSessionLocal
from tests.test_repair12e3a_workspace_tools import _seed, project  # noqa: F401

CALLS = 16


@pytest.mark.integration
def test_concurrent_tool_calls_each_reach_the_feed_and_the_audit_log(tmp_path):
    from app.models.operations import AuditLog
    from app.models.company_operations import LiveOperationsFeedItem

    async def run():
        async with AsyncTestingSessionLocal() as db:
            user_id, ws_id = await _seed(db, str(tmp_path))
            task_id = uuid4()
            db.add(Task(id=task_id, workspace_id=ws_id, title="m", description="m", task_type="command",
                        status="running", priority=5))
            await db.commit()
            runtime = ToolRuntime(db, ws_id, task_id, operator="agent:partnerships", authority_level=3,
                                  user_id=user_id)

            async def busy():  # the engine's hooks and tools using the mission's session at the same moments
                for _ in range(CALLS):
                    try:
                        await db.execute(text("select pg_sleep(0.01)"))
                    except Exception:  # noqa: BLE001 - only the records are under test
                        pass

            await asyncio.gather(busy(), *(runtime._record("fetch_url", {"url": f"https://example.com/{n}"}, True,
                                                           f"WebFetch https://example.com/{n}")
                                           for n in range(CALLS)))
        async with AsyncTestingSessionLocal() as check:
            feed = (await check.execute(select(func.count()).select_from(LiveOperationsFeedItem).where(
                LiveOperationsFeedItem.related_task_id == task_id,
                LiveOperationsFeedItem.item_type == "tool"))).scalar_one()
            audit = (await check.execute(select(AuditLog.description).where(
                AuditLog.target_id == str(task_id), AuditLog.action == "tool:fetch_url"))).scalars().all()
        return feed, sorted(audit), runtime

    feed, audit, runtime = asyncio.run(run())
    assert feed == CALLS
    assert audit == sorted(f"WebFetch https://example.com/{n}" for n in range(CALLS))
    assert len(runtime.calls) == CALLS


@pytest.mark.integration
def test_the_independent_check_has_its_own_session_while_the_engine_still_uses_the_missions(project, monkeypatch):
    """Worker log of f576b4e9: the six failures came at 18:39:14, after the first round's session had finished and
    JAI's independent check had started (its model calls at 18:39:04 to 18:39:08). The check ran its tools on the
    mission's session while the Claude session's last hooks still wrote through it. The check now has a session of
    its own: here it runs while the mission's session is kept busy, and the mission's records keep arriving."""
    import json as _json

    from app.core.command import agent_executor
    from app.core.command.claude_engine import ClaudeRoleExecutor
    from app.core.providers.base import CompletionResponse
    from app.models.company_operations import LiveOperationsFeedItem

    host, _root = project
    replies = [
        CompletionResponse(id="1", model="m", content="", usage={"total_tokens": 1}, tool_calls=[
            {"id": "c1", "function": {"name": "list_files", "arguments": _json.dumps({"path": "."})}}]),
        CompletionResponse(id="2", model="m", content="", usage={"total_tokens": 1}, tool_calls=[
            {"id": "c2", "function": {"name": "verdict", "arguments": _json.dumps(
                {"verified": False, "checks": [], "unmet": ["R1: not built"]})}}]),
    ]

    class Router:
        async def complete(self, request):
            return replies.pop(0)

    monkeypatch.setattr(agent_executor, "get_router", lambda: Router())
    used = []
    real_toolbox = agent_executor.mission_toolbox

    def toolbox(runtime, root, **kw):
        used.append(runtime)
        return real_toolbox(runtime, root, **kw)

    monkeypatch.setattr(agent_executor, "mission_toolbox", toolbox)

    async def run():
        async with AsyncTestingSessionLocal() as db:
            user_id, ws_id = await _seed(db, host)
            task_id = uuid4()
            db.add(Task(id=task_id, workspace_id=ws_id, title="m", description="m", task_type="command",
                        status="running", priority=5))
            await db.commit()
            runtime = ToolRuntime(db, ws_id, task_id, operator="agent:partnerships", authority_level=3,
                                  user_id=user_id)
            runner = ClaudeRoleExecutor(runtime, "gpt-6-luna", host, role="partnerships")
            runner.requirements = [{"id": "R1", "text": "the workbook exists", "status": "open", "source": "job"}]

            async def engine_hooks():  # the Claude session's last hooks, on the mission's session
                for n in range(CALLS):
                    await runtime._record("read_file", {"path": f"f{n}.md"}, True, f"Read f{n}.md")
                    try:
                        await db.execute(text("select pg_sleep(0.005)"))
                    except Exception:  # noqa: BLE001
                        pass

            verdict, _ = await asyncio.gather(runner.verify("Build the workbook", "done"), engine_hooks())
        async with AsyncTestingSessionLocal() as check:
            lines = (await check.execute(select(LiveOperationsFeedItem.message).where(
                LiveOperationsFeedItem.related_task_id == task_id))).scalars().all()
        return verdict, used, runtime, lines

    verdict, used, runtime, lines = asyncio.run(run())
    assert verdict["verified"] is False and "R1: not built" in verdict["unmet"]
    assert len(used) == 1 and used[0].db is not runtime.db       # the check's own session
    assert used[0].operator == "agent:verifier"
    assert len([m for m in lines if m.startswith("Read f")]) == CALLS   # every hook's record arrived
    assert any("list" in m.lower() or "entries" in m.lower() for m in lines)  # and the check's own
