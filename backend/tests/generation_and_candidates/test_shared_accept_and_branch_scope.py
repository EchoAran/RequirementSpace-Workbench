"""A04 复验：同 UUID 双分支解析、共享采纳命令与同键并发收敛。"""

import asyncio
import json
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from backend.api.modules.decision_workflow.choice_group.application.commands import (
    ChoiceCommands,
)
from backend.api.modules.decision_workflow.choice_group.application.contracts import (
    AcceptChoiceRequest,
)
from backend.application.context import Principal
from backend.application.executor import ApplicationExecutor
from backend.application.operations import OperationReplay, prepare_application_operation
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    RequirementBranchModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _branch_workspace_id(env, branch_public_id: str) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.id)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
                )
                .where(RequirementBranchModel.public_id == branch_public_id)
            )
        )


async def _workspace_revision(env, workspace_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )


async def _actor_names(env, workspace_id: int) -> dict[str, str]:
    async with env.factory() as session:
        rows = (
            await session.execute(
                select(ActorModel.logical_uuid, ActorModel.name).where(
                    ActorModel.workspace_id == workspace_id
                )
            )
        ).all()
    return {logical_uuid: name for logical_uuid, name in rows}


async def _submit_update_actor(client, workspace, *, logical_uuid: str, name: str, revision: int):
    return await client.post(
        f"/api/projects/{workspace['project_id']}/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "改参与者名字",
            "operations": [
                {
                    "op": "update",
                    "kind": "actor",
                    "ref": {"kind": "actor", "logical_uuid": logical_uuid},
                    "fields": {"name": name},
                }
            ],
            "baseRevision": revision,
        },
    )


@pytest.mark.asyncio
async def test_a04_03_same_logical_uuid_writes_the_target_workspace(env):
    """两个分支合法共享同一 logical_uuid 时，B 的候选预览与采纳按 B 的对象解析。"""
    client = env.make_client()
    await register(client, "a04-03-twin@test.com")
    workspace = await provision_workspace(client, name="A04-03 双分支")
    ids = await db_ids(env, workspace["project_id"])

    created_branch = await client.post(
        f"/api/projects/{workspace['project_id']}/branches",
        json={"name": "review-b"},
    )
    assert created_branch.status_code == 201, created_branch.text
    branch_b = created_branch.json()["public_id"]
    workspace_b = await _branch_workspace_id(env, branch_b)

    actor_a = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "Actor on A", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert actor_a.status_code == 200, actor_a.text
    revision_b = await _workspace_revision(env, workspace_b)
    actor_b = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": branch_b},
        json={"name": "Actor on B", "description": ""},
        headers={"X-Model-Revision": str(revision_b)},
    )
    assert actor_b.status_code == 200, actor_b.text

    twin = (await _actor_names(env, ids["workspace_id"])).popitem()[0]
    async with env.factory() as session:
        rows = (
            await session.execute(
                select(ActorModel).where(ActorModel.workspace_id == workspace_b)
            )
        ).scalars().all()
        assert len(rows) == 1
        rows[0].logical_uuid = twin
        await session.commit()

    revision_b = await _workspace_revision(env, workspace_b)
    revision_a = await _workspace_revision(env, ids["workspace_id"])
    submitted = await _submit_update_actor(
        client,
        {"project_id": workspace["project_id"], "branch": branch_b},
        logical_uuid=twin,
        name="Edit only B",
        revision=revision_b,
    )
    assert submitted.status_code == 200, submitted.text
    choice_id = submitted.json()["choices"][0]["id"]

    preview = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_id}/preview",
        params={"branch": branch_b},
    )
    assert preview.status_code == 200, preview.text
    assert [item["change"] for item in preview.json()["changes"]] == ["update"]

    accepted = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_id}/accept",
        params={"branch": branch_b},
        headers={
            "Idempotency-Key": f"a04-03-twin-{uuid.uuid4()}",
            "X-Model-Revision": str(revision_b),
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["applyBehavior"] == "operations"

    assert await _actor_names(env, ids["workspace_id"]) == {twin: "Actor on A"}
    assert await _actor_names(env, workspace_b) == {twin: "Edit only B"}
    assert await _workspace_revision(env, ids["workspace_id"]) == revision_a
    assert await _workspace_revision(env, workspace_b) == revision_b + 1


@pytest.mark.asyncio
async def test_a04_04_preview_reports_field_values_and_separate_scope(env):
    """更新预览返回字段前后值，读范围与实际写范围分开给出。"""
    client = env.make_client()
    await register(client, "a04-04-preview@test.com")
    workspace = await provision_workspace(client, name="A04-04 预览字段")
    ids = await db_ids(env, workspace["project_id"])

    created = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "原参与者名", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert created.status_code == 200, created.text
    twin = (await _actor_names(env, ids["workspace_id"])).popitem()[0]

    submitted = await _submit_update_actor(
        client,
        workspace,
        logical_uuid=twin,
        name="新参与者名",
        revision=workspace["revision"] + 1,
    )
    assert submitted.status_code == 200, submitted.text
    choice_id = submitted.json()["choices"][0]["id"]

    preview = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_id}/preview",
        params={"branch": workspace["branch"]},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["changes"][0]["fields"]["name"] == {
        "before": "原参与者名",
        "after": "新参与者名",
    }
    assert body["readScope"] == ["actor"]
    assert body["writeScope"] == ["actor"]

    assert await _actor_names(env, ids["workspace_id"]) == {twin: "原参与者名"}
    assert await _workspace_revision(env, ids["workspace_id"]) == workspace["revision"] + 1


@pytest.mark.asyncio
async def test_a04_04_shared_accept_command_accepts_operations_candidate(env):
    """共享应用命令与 HTTP 走同一采纳链：operations 候选不再被拒绝。"""
    client = env.make_client()
    user_id = await register(client, "a04-04-shared@test.com")
    workspace = await provision_workspace(client, name="A04-04 共享命令")
    ids = await db_ids(env, workspace["project_id"])

    submitted = await client.post(
        f"/api/projects/{workspace['project_id']}/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "共享命令候选",
            "operations": [
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "shared-feature",
                    "fields": {"name": "共享命令功能", "description": ""},
                }
            ],
            "baseRevision": workspace["revision"],
        },
    )
    assert submitted.status_code == 200, submitted.text
    choice_id = submitted.json()["choices"][0]["id"]

    async with env.factory() as session:
        await prepare_application_operation(
            session,
            action="choice.accept",
            actor_user_id=user_id,
            project_public_id=workspace["project_id"],
            branch_ref=workspace["branch"],
            resources={"choice_id": choice_id},
            expected_model_revision=await _workspace_revision(env, ids["workspace_id"]),
        )
        result = await ApplicationExecutor(session).execute(
            lambda: ChoiceCommands().accept_choice(
                session,
                Principal(user_id=user_id),
                AcceptChoiceRequest(
                    project_public_id=workspace["project_id"],
                    branch_ref=workspace["branch"],
                    choice_id=choice_id,
                ),
            )
        )

    assert result.status == "accepted"
    assert result.apply_behavior == "operations"
    async with env.factory() as session:
        feature = await session.scalar(select(FeatureModel))
        assert feature is not None and feature.name == "共享命令功能"
        assert await _workspace_revision(env, ids["workspace_id"]) == workspace["revision"] + 1


@pytest.mark.asyncio
async def test_a04_05_cross_entry_replay_uses_public_response_shape(env):
    """共享命令与 HTTP 双向重放：回执正文是对外形状，两个方向拿到同一份结果。"""
    client = env.make_client()
    user_id = await register(client, "a04-05-cross@test.com")
    workspace = await provision_workspace(client, name="A04-05 跨入口重放")
    ids = await db_ids(env, workspace["project_id"])

    async def _submit(client, base_revision):
        return await client.post(
            f"/api/projects/{workspace['project_id']}/choice_groups/operations",
            params={"branch": workspace["branch"]},
            json={
                "title": "跨入口候选",
                "operations": [
                    {
                        "op": "create",
                        "kind": "feature",
                        "client_ref": "cross-entry-feature",
                        "fields": {"name": "跨入口功能", "description": ""},
                    }
                ],
                "baseRevision": base_revision,
            },
        )

    shared_first = await _submit(client, workspace["revision"])
    assert shared_first.status_code == 200, shared_first.text
    choice_a = shared_first.json()["choices"][0]["id"]
    revision = await _workspace_revision(env, ids["workspace_id"])

    async with env.factory() as session:
        await prepare_application_operation(
            session,
            action="choice.accept",
            actor_user_id=user_id,
            project_public_id=workspace["project_id"],
            branch_ref=workspace["branch"],
            resources={"choice_id": choice_a},
            expected_model_revision=revision,
            idempotency_key="a04-05-cross-shared-first",
        )
        shared_result = await ApplicationExecutor(session).execute(
            lambda: ChoiceCommands().accept_choice(
                session,
                Principal(user_id=user_id),
                AcceptChoiceRequest(
                    project_public_id=workspace["project_id"],
                    branch_ref=workspace["branch"],
                    choice_id=choice_a,
                ),
            )
        )
    assert shared_result.status == "accepted"

    replay = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_a}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": "a04-05-cross-shared-first",
            "X-Model-Revision": str(revision),
        },
    )
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert replay_body["choiceId"] == choice_a
    assert replay_body["applyBehavior"] == "operations"
    assert "choice_id" not in replay_body
    assert "apply_behavior" not in replay_body

    revision = await _workspace_revision(env, ids["workspace_id"])
    http_first = await _submit(client, revision)
    assert http_first.status_code == 200, http_first.text
    choice_b = http_first.json()["choices"][0]["id"]
    headers = {
        "Idempotency-Key": "a04-05-cross-http-first",
        "X-Model-Revision": str(revision),
    }
    accepted = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{choice_b}/accept",
        params={"branch": workspace["branch"]},
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text

    async with env.factory() as session:
        with pytest.raises(OperationReplay) as replayed:
            await prepare_application_operation(
                session,
                action="choice.accept",
                actor_user_id=user_id,
                project_public_id=workspace["project_id"],
                branch_ref=workspace["branch"],
                resources={"choice_id": choice_b},
                expected_model_revision=revision,
                idempotency_key="a04-05-cross-http-first",
            )
            await ApplicationExecutor(session).execute(
                lambda: ChoiceCommands().accept_choice(
                    session,
                    Principal(user_id=user_id),
                    AcceptChoiceRequest(
                        project_public_id=workspace["project_id"],
                        branch_ref=workspace["branch"],
                        choice_id=choice_b,
                    ),
                )
            )

    assert replayed.value.status_code == 200
    assert json.loads(replayed.value.body) == accepted.json()

    async with env.factory() as session:
        assert await session.scalar(select(func.count()).select_from(FeatureModel)) == 2
        assert await _workspace_revision(env, ids["workspace_id"]) == workspace["revision"] + 2


@pytest.mark.asyncio
async def test_a04_05_same_key_overlap_returns_original_receipt(env):
    """同候选同键真实重叠：只写一次，等待方拿到首次成功回执而不是 409。"""
    owner = env.make_client()
    await register(owner, "a04-05-overlap@test.com")
    workspace = await provision_workspace(owner, name="A04-05 同键重叠")
    ids = await db_ids(env, workspace["project_id"])

    submitted = await owner.post(
        f"/api/projects/{workspace['project_id']}/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "同键并发候选",
            "operations": [
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "overlap-feature",
                    "fields": {"name": "只写一次", "description": ""},
                }
            ],
            "baseRevision": workspace["revision"],
        },
    )
    assert submitted.status_code == 200, submitted.text
    choice_id = submitted.json()["choices"][0]["id"]

    second = env.make_client()
    await second.post(
        "/api/auth/login",
        json={"email": "a04-05-overlap@test.com", "password": "password123"},
    )

    accept_url = f"/api/projects/{workspace['project_id']}/choices/{choice_id}/accept"
    headers = {
        "Idempotency-Key": "a04-05-overlap-key",
        "X-Model-Revision": str(workspace["revision"]),
    }

    import backend.application.requirement_candidates as candidate_module

    entered = asyncio.Event()
    release = asyncio.Event()
    real_apply = candidate_module.apply_requirement_operations

    async def hold_first(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
        return await real_apply(*args, **kwargs)

    with patch.object(candidate_module, "apply_requirement_operations", hold_first):
        first = asyncio.create_task(
            owner.post(accept_url, params={"branch": workspace["branch"]}, headers=headers)
        )
        await asyncio.wait_for(entered.wait(), 10)
        waiting = asyncio.create_task(
            second.post(accept_url, params={"branch": workspace["branch"]}, headers=headers)
        )
        await asyncio.sleep(0.3)
        assert not waiting.done()
        release.set()
        first_response, waiting_response = await asyncio.gather(first, waiting)

    assert first_response.status_code == 200, first_response.text
    assert waiting_response.status_code == 200, waiting_response.text
    assert waiting_response.json() == first_response.json()

    async with env.factory() as session:
        assert await session.scalar(select(func.count()).select_from(FeatureModel)) == 1
        assert await _workspace_revision(env, ids["workspace_id"]) == workspace["revision"] + 1
