"""A08 复验修复：409 失败、取消与后续请求的会话收尾。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from backend.database.database import _request_session
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.confirmation.test_workflows import _revision


@pytest.mark.asyncio
async def test_stale_write_409_rolls_back_without_session_teardown_error(
    env, caplog
):
    caplog.set_level(logging.ERROR)
    client = env.make_client()
    await register(client, "a08-session-409@test.local")
    workspace = await provision_workspace(client, name="A08 session 409")
    project_id = workspace["project_id"]
    branch = workspace["branch"]

    revision = await _revision(env, project_id, branch)
    first = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "原对象", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert first.status_code == 200, first.text
    actor_id = first.json()["actor_id"]
    revision = await _revision(env, project_id, branch)

    second = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "推进修订", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert second.status_code == 200, second.text
    current_revision = await _revision(env, project_id, branch)

    caplog.clear()
    stale = await client.put(
        f"/api/projects/{project_id}/actors/{actor_id}",
        params={"branch": branch},
        json={"name": "旧草稿", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert stale.status_code == 409, stale.text
    assert "IllegalStateChangeError" not in caplog.text

    # 失败请求后同一客户端/会话仍可读、可继续写入。
    assert (
        await client.get(f"/api/projects/{project_id}", params={"branch": branch})
    ).status_code == 200
    continued = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "后续写入", "description": ""},
        headers={"X-Model-Revision": str(current_revision)},
    )
    assert continued.status_code == 200, continued.text


class _FakeSession:
    def __init__(self):
        self.info: dict = {}
        self.closed = 0

    def in_transaction(self) -> bool:
        return False

    async def commit(self) -> None:
        return None

    async def close(self) -> None:
        self.closed += 1


@pytest.mark.asyncio
async def test_request_session_closes_once_on_cancellation_and_failure():
    cancelled = _FakeSession()
    generator = _request_session(lambda: cancelled)
    await anext(generator)
    with pytest.raises(asyncio.CancelledError):
        await generator.athrow(asyncio.CancelledError())
    assert cancelled.closed == 1

    failed = _FakeSession()
    generator = _request_session(lambda: failed)
    await anext(generator)
    with pytest.raises(RuntimeError):
        await generator.athrow(RuntimeError("failed request"))
    assert failed.closed == 1
