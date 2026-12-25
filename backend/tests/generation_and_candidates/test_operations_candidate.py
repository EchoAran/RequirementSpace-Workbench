"""A04-04 / A04-05 / A04-07：无模型配置的外部候选闭环与直接编辑边界。"""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActivityEventModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    FeatureModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _count(session, model, *conditions) -> int:
    statement = select(func.count()).select_from(model)
    for condition in conditions:
        statement = statement.where(condition)
    return int(await session.scalar(statement) or 0)


async def _revision(session, workspace_id: int) -> int:
    return int(
        await session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
    )


def _feature_operations(name: str) -> list[dict]:
    return [
        {
            "op": "create",
            "kind": "feature",
            "client_ref": "candidate-feature",
            "fields": {"name": name, "description": "外部候选提出的功能"},
        }
    ]


async def _submit(
    client, workspace, *, name: str, key: str | None = None, base_revision: int | None = None
):
    headers = {"Idempotency-Key": key} if key else None
    return await client.post(
        f"/api/projects/{workspace['project_id']}/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "新增功能候选",
            "rationale": "来自外部提议",
            "operations": _feature_operations(name),
            "baseRevision": (
                workspace["revision"] if base_revision is None else base_revision
            ),
            "source": {
                "statements": ["用户希望有对账入口"],
                "connection": "codex-extension",
            },
            "assertions": [{"text": "对账入口属于本期范围", "status": "assumption"}],
        },
        headers=headers,
    )


@pytest.mark.asyncio
async def test_a04_04_external_candidate_saved_read_preview_accepted_without_llm(env):
    """无 LLM 配置时可保存、读取、预览和采纳一项外部候选；预览前后模型不变。"""
    client = env.make_client()
    await register(client, "a04-04@test.com")
    workspace = await provision_workspace(client, name="A04-04")
    ids = await db_ids(env, workspace["project_id"])

    submitted = await _submit(client, workspace, name="对账入口")
    assert submitted.status_code == 200, submitted.text
    group = submitted.json()
    assert group["status"] == "open"
    choice = group["choices"][0]
    assert choice["applyMode"] == "operations"
    assert choice["payload"]["operations"] == _feature_operations("对账入口")
    assert choice["payload"]["baseRevision"] if "baseRevision" in choice["payload"] else True
    assert choice["payload"]["base_revision"] == workspace["revision"]

    # 读取：单组与列表看到同一份候选内容。
    single = await client.get(
        f"/api/projects/{workspace['project_id']}/choice_groups/{group['id']}",
        params={"branch": workspace["branch"]},
    )
    assert single.status_code == 200, single.text
    listed = await client.get(
        f"/api/projects/{workspace['project_id']}/choice_groups",
        params={"branch": workspace["branch"]},
    )
    assert listed.status_code == 200, listed.text
    from_list = next(item for item in listed.json() if item["id"] == group["id"])

    def content(body: dict) -> dict:
        return {
            "id": body["id"],
            "status": body["status"],
            "selectionMode": body["selectionMode"],
            "contextHash": body["contextHash"],
            "candidateCount": body["candidateCount"],
            "choices": [
                {
                    "id": item["id"],
                    "status": item["status"],
                    "applyMode": item["applyMode"],
                    "draftType": item["draftType"],
                    "payload": item["payload"],
                    "preview": item["preview"],
                }
                for item in body["choices"]
            ],
        }

    assert content(single.json()) == content(group)
    assert content(from_list) == content(group)

    # 预览：返回差异与影响，模型、修订与对象都不变。
    preview = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice['id']}/preview",
        params={"branch": workspace["branch"]},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["valid"] is True
    assert body["modelRevision"] == workspace["revision"]
    assert [item["change"] for item in body["changes"]] == ["create"]
    assert body["writeScope"] == ["feature"]
    assert body["assumptions"][0]["text"] == "对账入口属于本期范围"
    async with env.factory() as session:
        assert await _count(session, FeatureModel) == 0
        assert await _revision(session, ids["workspace_id"]) == workspace["revision"]

    accepted = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice['id']}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": "a04-04-accept",
            "X-Model-Revision": str(workspace["revision"]),
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["message"] == "choice_accepted"
    assert accepted.json()["applyBehavior"] == "operations"

    async with env.factory() as session:
        feature = await session.scalar(select(FeatureModel))
        assert feature is not None and feature.name == "对账入口"
        assert feature.confirmation_status == "ai_assumption"
        assert await _revision(session, ids["workspace_id"]) == workspace["revision"] + 1
        group_row = await session.get(ChoiceGroupModel, group["id"])
        choice_row = await session.get(ChoiceModel, choice["id"])
        assert group_row.status == "resolved"
        assert choice_row.status == "accepted"


@pytest.mark.asyncio
async def test_a04_05_same_group_choices_and_keys_converge(env):
    """同组不同候选并发采纳只落一份；同键重复回到原结果，不同键竞争明确冲突。"""
    owner = env.make_client()
    await register(owner, "a04-05@test.com")
    workspace = await provision_workspace(owner, name="A04-05")
    ids = await db_ids(env, workspace["project_id"])

    submitted = await _submit(owner, workspace, name="并发功能")
    assert submitted.status_code == 200, submitted.text
    group = submitted.json()
    first = group["choices"][0]

    async with env.factory() as session:
        seed = ChoiceModel(
            choice_group_id=group["id"],
            workspace_id=ids["workspace_id"],
            title="第二候选",
            rationale="同组另一份操作集合",
            status="candidate",
            patch={},
            payload=first["payload"],
            draft_type=first["draftType"],
            apply_mode="operations",
        )
        session.add(seed)
        await session.commit()
        second_id = seed.id

    second = env.make_client()
    await second.post(
        "/api/auth/login",
        json={"email": "a04-05@test.com", "password": "password123"},
    )
    accept_url = f"/api/projects/{workspace['project_id']}/choices/{first['id']}/accept"
    other_url = f"/api/projects/{workspace['project_id']}/choices/{second_id}/accept"
    revision_header = str(workspace["revision"])
    responses = await asyncio.gather(
        owner.post(
            accept_url,
            params={"branch": workspace["branch"]},
            headers={
                "Idempotency-Key": "a04-05-a",
                "X-Model-Revision": revision_header,
            },
        ),
        second.post(
            other_url,
            params={"branch": workspace["branch"]},
            headers={
                "Idempotency-Key": "a04-05-b",
                "X-Model-Revision": revision_header,
            },
        ),
    )
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200, 409], [response.text for response in responses]

    async with env.factory() as session:
        assert await _count(session, FeatureModel) == 1
        assert await _revision(session, ids["workspace_id"]) == workspace["revision"] + 1

    winner = next(
        (response, url)
        for response, url in zip(responses, (accept_url, other_url))
        if response.status_code == 200
    )
    replay = await owner.post(
        winner[1],
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": "a04-05-a" if winner[1] == accept_url else "a04-05-b",
            "X-Model-Revision": revision_header,
        },
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == winner[0].json()

    repeated = await owner.post(
        winner[1],
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": str(uuid.uuid4()),
            "X-Model-Revision": revision_header,
        },
    )
    assert repeated.status_code == 409, repeated.text
    async with env.factory() as session:
        assert await _count(session, FeatureModel) == 1
        assert await _revision(session, ids["workspace_id"]) == workspace["revision"] + 1


@pytest.mark.asyncio
async def test_a04_07_candidate_save_creates_no_side_effects(env):
    """直接编辑独立可调；保存候选无隐式确认或提交，也不暗中建项目、工作区或版本。"""
    client = env.make_client()
    await register(client, "a04-07@test.com")
    workspace = await provision_workspace(client, name="A04-07")
    ids = await db_ids(env, workspace["project_id"])

    async with env.factory() as session:
        before = {
            "projects": await _count(session, ProjectModel),
            "branches": await _count(session, RequirementBranchModel),
            "workspaces": await _count(session, BranchWorkspaceModel),
            "commits": await _count(session, RequirementCommitModel),
            "events": await _count(session, ActivityEventModel),
            "revision": await _revision(session, ids["workspace_id"]),
        }

    # 直接编辑不依赖任何候选，也不必先生成。
    direct = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "直接编辑参与者", "description": ""},
        headers={"X-Model-Revision": str(before["revision"])},
    )
    assert direct.status_code == 200, direct.text

    submitted = await _submit(
        client, workspace, name="待确认功能", base_revision=before["revision"] + 1
    )
    assert submitted.status_code == 200, submitted.text
    group = submitted.json()

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == before["projects"]
        assert await _count(session, RequirementBranchModel) == before["branches"]
        assert await _count(session, BranchWorkspaceModel) == before["workspaces"]
        assert await _count(session, RequirementCommitModel) == before["commits"]
        assert await _count(session, FeatureModel) == 0
        assert await _revision(session, ids["workspace_id"]) == before["revision"] + 1
        choice_row = await session.get(ChoiceModel, group["choices"][0]["id"])
        assert choice_row.status == "candidate"

    accepted = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{group['choices'][0]['id']}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": "a04-07-accept",
            "X-Model-Revision": str(before["revision"] + 1),
        },
    )
    assert accepted.status_code == 200, accepted.text

    async with env.factory() as session:
        feature = await session.scalar(select(FeatureModel))
        assert feature is not None
        # 采纳不把内容直接置为已确认，确认由 A05 的动作接管。
        assert feature.confirmation_status == "ai_assumption"
        assert await _count(session, RequirementCommitModel) == before["commits"]
        assert await _count(session, ProjectModel) == before["projects"]
        assert await _count(session, RequirementBranchModel) == before["branches"]
        assert await _revision(session, ids["workspace_id"]) == before["revision"] + 2
