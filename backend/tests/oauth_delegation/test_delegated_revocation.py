"""A08 第二轮：委托原型发布事务重查连接。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from backend.api.modules.preview_convergence.application.prototype_generation import (
    PrototypeGenerationService,
)
from backend.database.model import (
    OAuthConnectionModel,
    ProjectModel,
    PrototypePreviewModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.collaboration.test_acceptance import _call_branch


async def _seed_project(owner, env, workspace) -> None:
    actor = await _call_branch(
        owner,
        env,
        workspace,
        workspace["branch"],
        "POST",
        "/actors",
        {"name": "生成角色"},
    )
    assert actor.status_code == 200, actor.text
    actor_id = actor.json()["actor_id"]
    feature = await _call_branch(
        owner,
        env,
        workspace,
        workspace["branch"],
        "POST",
        "/features",
        {"name": "生成功能", "description": "", "parent_id": None},
    )
    assert feature.status_code == 200, feature.text
    feature_id = feature.json()["feature_id"]
    scenario = await _call_branch(
        owner,
        env,
        workspace,
        workspace["branch"],
        "POST",
        "/scenarios",
        {
            "feature_id": feature_id,
            "actor_id": actor_id,
            "name": "生成场景",
            "content": "Given 输入 When 生成 Then 完成",
        },
    )
    assert scenario.status_code == 200, scenario.text
    scenario_id = scenario.json()["scenario_id"]
    criterion = await _call_branch(
        owner,
        env,
        workspace,
        workspace["branch"],
        "POST",
        f"/scenarios/{scenario_id}/acceptance_criteria",
        {"content": "生成完成"},
    )
    assert criterion.status_code == 200, criterion.text


async def _new_connection(env, user_id: int, suffix: str = "") -> int:
    async with env.factory() as session:
        connection = OAuthConnectionModel(
            public_id=f"conn-delegated-{suffix or user_id}",
            user_id=user_id,
            client_id="client-delegated",
            client_name="Delegated client",
            resource="https://workbench.example.test/api",
            scopes_json=["generation:invoke"],
            project_access_mode="all",
            project_ids_json=[],
        )
        session.add(connection)
        await session.commit()
        return connection.id


async def _revoke_connection(env, connection_id: int) -> None:
    async with env.factory() as session:
        await session.execute(
            update(OAuthConnectionModel)
            .where(OAuthConnectionModel.id == connection_id)
            .values(revoked_at=datetime.now(UTC))
        )
        await session.commit()


async def _wait_job(owner, project_public_id: str, job_ref: str) -> dict:
    last = {}
    for _ in range(100):
        response = await owner.get(
            f"/api/projects/{project_public_id}/jobs/{job_ref}"
        )
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"succeeded", "failed"}:
            return last
        await asyncio.sleep(0.05)
    return last


async def _start_paused(
    env,
    owner,
    project_public_id: str,
    branch: str,
    *,
    user_id: int,
    connection_id: int | None,
):
    started = asyncio.Event()
    release = asyncio.Event()

    class PausedGenerator:
        async def generate_pages(self, targets):
            started.set()
            await release.wait()
            return [
                {
                    "page_id": "delegated-page",
                    "role_id": 1,
                    "role_name": "角色",
                    "feature_id": 1,
                    "feature_name": "功能",
                    "html": "<html><body>delegated</body></html>",
                    "javascript": "",
                    "css": "",
                    "source": "paused-test",
                    "status": "ready",
                }
            ]

        def preview_source(self):
            return "paused-test"

    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(
                ProjectModel.public_id == project_public_id
            )
        )
    service = PrototypeGenerationService(session_factory=env.factory)
    service._page_generator = PausedGenerator()
    response = await service.start_generation(
        project_id=project_db_id,
        branch_ref=branch,
        force_regenerate=True,
        requested_by_user_id=user_id,
        requested_by_connection_id=connection_id,
    )
    await asyncio.wait_for(started.wait(), 5)
    return response, release


@pytest.mark.asyncio
async def test_revoked_delegation_fails_prototype_publication_without_artifacts(env):
    owner = env.make_client()
    await register(owner, "a08-delegated-prototype@test.local")
    async with env.factory() as session:
        from backend.database.model import UserModel

        user_id = await session.scalar(
            select(UserModel.id).where(
                UserModel.email == "a08-delegated-prototype@test.local"
            )
        )
    workspace = await provision_workspace(owner, name="Delegated prototype")
    await _seed_project(owner, env, workspace)
    connection_id = await _new_connection(env, user_id, "revoked")
    response, release = await _start_paused(
        env,
        owner,
        workspace["project_id"],
        workspace["branch"],
        user_id=user_id,
        connection_id=connection_id,
    )
    await _revoke_connection(env, connection_id)
    release.set()
    job = await _wait_job(owner, workspace["project_id"], response.job_ref)
    assert job["status"] == "failed"
    assert job["error"] == "requestor_revoked"

    async with env.factory() as session:
        preview = await session.get(PrototypePreviewModel, response.prototype_id)
        assert preview is not None
        assert preview.status == "failed"
        assert preview.error_message == "requestor_revoked"
        assert preview.html == ""
        assert preview.javascript == ""
        assert preview.css == ""
        assert preview.pages == []


@pytest.mark.asyncio
async def test_cookie_initiated_prototype_is_unaffected_by_other_revocation(env):
    owner = env.make_client()
    await register(owner, "a08-cookie-prototype@test.local")
    async with env.factory() as session:
        from backend.database.model import UserModel

        user_id = await session.scalar(
            select(UserModel.id).where(
                UserModel.email == "a08-cookie-prototype@test.local"
            )
        )
    workspace = await provision_workspace(owner, name="Cookie prototype")
    await _seed_project(owner, env, workspace)
    response, release = await _start_paused(
        env,
        owner,
        workspace["project_id"],
        workspace["branch"],
        user_id=user_id,
        connection_id=None,
    )
    # Cookie path has no recorded connection; revoking a delegated connection is irrelevant.
    release.set()
    job = await _wait_job(owner, workspace["project_id"], response.job_ref)
    assert job["status"] == "succeeded", job
    async with env.factory() as session:
        preview = await session.get(PrototypePreviewModel, response.prototype_id)
        assert preview.status == "ready"
        assert "<html" in preview.html


@pytest.mark.asyncio
async def test_unrelated_connection_revocation_does_not_fail_job(env):
    owner = env.make_client()
    await register(owner, "a08-unrelated-prototype@test.local")
    async with env.factory() as session:
        from backend.database.model import UserModel

        user_id = await session.scalar(
            select(UserModel.id).where(
                UserModel.email == "a08-unrelated-prototype@test.local"
            )
        )
    workspace = await provision_workspace(owner, name="Unrelated prototype")
    await _seed_project(owner, env, workspace)
    own_connection = await _new_connection(env, user_id, "own")
    other_connection = await _new_connection(env, user_id, "other")
    response, release = await _start_paused(
        env,
        owner,
        workspace["project_id"],
        workspace["branch"],
        user_id=user_id,
        connection_id=own_connection,
    )
    await _revoke_connection(env, other_connection)
    release.set()
    job = await _wait_job(owner, workspace["project_id"], response.job_ref)
    assert job["status"] == "succeeded", job
