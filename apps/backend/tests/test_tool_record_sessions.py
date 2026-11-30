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
from tests.test_repair12e3a_workspace_tools import _seed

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
