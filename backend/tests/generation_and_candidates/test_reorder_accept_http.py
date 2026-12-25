"""A04 复验：重排候选的 HTTP 预览与采纳经共同执行链。"""

import uuid

import pytest
from sqlalchemy import select

from backend.database.model import FlowModel, FlowStepModel
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _flow_steps(env, workspace_id: int):
    async with env.factory() as session:
        flow = await session.scalar(
            select(FlowModel).where(FlowModel.workspace_id == workspace_id)
        )
        steps = (
            await session.execute(
                select(FlowStepModel)
                .where(FlowStepModel.flow_id == flow.id)
                .order_by(FlowStepModel.position)
            )
        ).scalars().all()
        return flow, [(int(item.id), int(item.position), item.name) for item in steps]


@pytest.mark.asyncio
async def test_operations_reorder_preview_and_accept_http(env):
    client = env.make_client()
    await register(client, "a04-reorder@test.com")
    workspace = await provision_workspace(client, name="A04 重排候选")
    ids = await db_ids(env, workspace["project_id"])

    revision = workspace["revision"]
    flow = await client.post(
        f"/api/projects/{workspace['project_id']}/flows",
        params={"branch": workspace["branch"]},
        json={"name": "重排流程", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert flow.status_code == 200, flow.text
    revision += 1
    flow_id = int(flow.json()["flow_id"])
    for name in ("步骤甲", "步骤乙"):
        step = await client.post(
            f"/api/projects/{workspace['project_id']}/flows/{flow_id}/steps",
            params={"branch": workspace["branch"]},
            json={"name": name, "description": "", "step_type": "systemAction"},
            headers={"X-Model-Revision": str(revision)},
        )
        assert step.status_code == 200, step.text
        revision += 1

    flow_row, before = await _flow_steps(env, ids["workspace_id"])
    assert [item[2] for item in before] == ["步骤甲", "步骤乙"]

    submitted = await client.post(
        f"/api/projects/{workspace['project_id']}/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "调整步骤顺序",
            "operations": [
                {
                    "op": "reorder",
                    "kind": "flow",
                    "ref": {"kind": "flow", "logical_uuid": flow_row.logical_uuid},
                    "order": [
                        {"kind": "flow_step", "logical_uuid": await _uuid(env, before[1][0])},
                        {"kind": "flow_step", "logical_uuid": await _uuid(env, before[0][0])},
                    ],
                }
            ],
            "baseRevision": revision,
        },
    )
    assert submitted.status_code == 200, submitted.text
    choice_id = submitted.json()["choices"][0]["id"]

    preview = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_id}/preview",
        params={"branch": workspace["branch"]},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["changes"][0]["change"] == "reorder"
    assert body["writeScope"] == ["flow_steps"]

    accepted = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_id}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": f"a04-reorder-{uuid.uuid4()}",
            "X-Model-Revision": str(revision),
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["applyBehavior"] == "operations"
    _flow_row, after = await _flow_steps(env, ids["workspace_id"])
    assert [item[2] for item in after] == ["步骤乙", "步骤甲"]


async def _uuid(env, step_id: int) -> str:
    async with env.factory() as session:
        return str(
            await session.scalar(
                select(FlowStepModel.logical_uuid).where(FlowStepModel.id == step_id)
            )
        )
