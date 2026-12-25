"""A04 复验：候选预览的试写不占用调用方事务，也不阻塞其他写入。"""

import asyncio

import pytest
from sqlalchemy import select

from backend.api.modules.requirements_core.application.operations import (
    preview_requirement_operations,
)
from backend.database.model import ActorModel
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


@pytest.mark.asyncio
async def test_preview_releases_write_lock_before_caller_commits(env):
    client = env.make_client()
    await register(client, "a04-preview-tx@test.com")
    workspace = await provision_workspace(client, name="A04 预览事务边界")
    ids = await db_ids(env, workspace["project_id"])

    created = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "原来的名字", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert created.status_code == 200, created.text

    async with env.factory() as session:
        twin = await session.scalar(select(ActorModel.logical_uuid))
        outcome = await preview_requirement_operations(
            session,
            project_id=ids["project_db_id"],
            workspace_id=ids["workspace_id"],
            operations=[
                {
                    "op": "update",
                    "kind": "actor",
                    "ref": {"kind": "actor", "logical_uuid": twin},
                    "fields": {"name": "预览里的名字"},
                }
            ],
            confirmation_status="ai_assumption",
        )

        assert outcome.affected[0]["fields"]["name"] == {
            "before": "原来的名字",
            "after": "预览里的名字",
        }

        # 调用方事务仍然打开：另一个连接此刻必须能立即写入，不被试写锁阻塞。
        async def _write_elsewhere():
            async with env.factory() as other:
                actor = await other.scalar(select(ActorModel))
                actor.name = "并发写入的名字"
                await other.commit()

        await asyncio.wait_for(_write_elsewhere(), timeout=3)

    async with env.factory() as session:
        actor = await session.scalar(select(ActorModel))
        assert actor.name == "并发写入的名字"
