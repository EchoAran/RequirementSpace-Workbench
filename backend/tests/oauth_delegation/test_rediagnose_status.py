"""A08 第四轮：重诊断状态查询只读。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from backend.core.security import hash_session_token
from backend.database.model import (
    ActivityEventModel,
    OAuthConnectionModel,
    OAuthTokenModel,
    OperationReceiptModel,
    PerceptionJobModel,
    PerceptionSlotModel,
    UserModel,
    beijing_now,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace
from backend.tests.oauth_delegation.helpers import API_RESOURCE


async def _bearer_token(env, user_id: int, scopes: list[str]) -> str:
    token = "token-status-readonly"
    now = beijing_now()
    async with env.factory() as session:
        connection = OAuthConnectionModel(
            public_id="conn-status-readonly",
            user_id=user_id,
            client_id="client-status",
            client_name="Status client",
            resource=API_RESOURCE,
            scopes_json=scopes,
            project_access_mode="all",
            project_ids_json=[],
        )
        session.add(connection)
        await session.flush()
        session.add(
            OAuthTokenModel(
                connection_id=connection.id,
                user_id=user_id,
                client_id="client-status",
                access_token_hash=hash_session_token(token),
                refresh_token_hash=None,
                scope=" ".join(scopes),
                resource=API_RESOURCE,
                access_expires_at=now + timedelta(hours=1),
                refresh_expires_at=None,
                access_revoked_at=None,
                refresh_revoked_at=None,
            )
        )
        await session.commit()
    return token


async def _counts(env) -> dict[str, int]:
    async with env.factory() as session:
        return {
            "jobs": int(await session.scalar(select(func.count()).select_from(PerceptionJobModel))),
            "slots": int(await session.scalar(select(func.count()).select_from(PerceptionSlotModel))),
            "receipts": int(await session.scalar(select(func.count()).select_from(OperationReceiptModel))),
            "activity": int(await session.scalar(select(func.count()).select_from(ActivityEventModel))),
        }


@pytest.mark.asyncio
async def test_rediagnose_status_is_read_only_for_read_scope_bearer(env):
    cookie = env.make_client()
    await register(cookie, "a08-status-readonly@test.local")
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-status-readonly@test.local"
                )
            )
        )
    workspace = await provision_workspace(cookie, name="Status readonly")
    token = await _bearer_token(env, user_id, ["diagnostics:read"])
    before = await _counts(env)

    client = env.make_client()
    headers = {"Authorization": f"Bearer {token}"}
    for _ in range(3):
        status_response = await client.get(
            f"/api/projects/{workspace['project_id']}/next-suggestion/rediagnose/status",
            params={"stage": "what", "branch": workspace["branch"]},
            headers=headers,
        )
        assert status_response.status_code == 200, status_response.text
    assert await _counts(env) == before

    denied = await client.post(
        f"/api/projects/{workspace['project_id']}/next-suggestion/rediagnose",
        params={"branch": workspace["branch"]},
        json={"stage": "what"},
        headers=headers,
    )
    assert denied.status_code == 403, denied.text
    assert await _counts(env) == before


async def _seed_terminal(
    env,
    *,
    project_id: int,
    workspace_id: int,
    user_id: int,
    status: str,
    description: str = "",
    error: str = "",
    execution_ref: str | None = None,
):
    async with env.factory() as session:
        job = PerceptionJobModel(
            project_id=project_id,
            workspace_id=workspace_id,
            stage="what",
            perception_kind="actor",
            target_type="project",
            target_id="",
            context_hash=f"terminal-{status}-{execution_ref}",
            triggered_by_user_id=user_id,
            input_basis_json=(
                {"_execution_ref": execution_ref} if execution_ref else {}
            ),
            status=status,
            result_slot_payload=(
                {
                    "perception_kind_code": "ACTOR",
                    "perception_description": description,
                }
                if status == "done_with_slot"
                else None
            ),
            error_message=error,
        )
        session.add(job)
        await session.commit()


@pytest.mark.asyncio
async def test_rediagnose_status_returns_terminal_states(env):
    cookie = env.make_client()
    await register(cookie, "a08-status-terminal@test.local")
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-status-terminal@test.local"
                )
            )
        )
    workspace = await provision_workspace(cookie, name="Status terminal")
    ids = await db_ids(env, workspace["project_id"])
    token = await _bearer_token(env, user_id, ["diagnostics:read"])
    client = env.make_client()
    url = f"/api/projects/{workspace['project_id']}/next-suggestion/rediagnose/status"
    headers = {"Authorization": f"Bearer {token}"}
    params = {"stage": "what", "branch": workspace["branch"]}

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_with_slot",
        description="补充参与者",
    )
    before = await _counts(env)
    body = (await client.get(url, params=params, headers=headers)).json()
    assert body["suggestion"]["status"] == "ready"
    assert body["suggestion"]["code"] == "ACTOR_SLOT"
    assert body["suggestion"]["description"] == "补充参与者"
    assert await _counts(env) == before

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="failed",
        error="model_timeout",
    )
    before = await _counts(env)
    body = (await client.get(url, params=params, headers=headers)).json()
    assert body["suggestion"]["status"] == "failed"
    assert body["suggestion"]["code"] == "actor_PERCEPTION_FAILED"
    assert "model_timeout" in body["suggestion"]["description"]
    assert await _counts(env) == before

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_empty",
    )
    before = await _counts(env)
    body = (await client.get(url, params=params, headers=headers)).json()
    assert body["suggestion"]["code"] == "PERCEPTION_DONE_EMPTY"
    assert body["suggestion"]["status"] == "ready"
    assert await _counts(env) == before


@pytest.mark.asyncio
async def test_rediagnose_status_follows_execution_ref_not_latest_job(env):
    cookie = env.make_client()
    await register(cookie, "a08-status-execution-ref@test.local")
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-status-execution-ref@test.local"
                )
            )
        )
    workspace = await provision_workspace(cookie, name="Status execution ref")
    ids = await db_ids(env, workspace["project_id"])
    token = await _bearer_token(env, user_id, ["diagnostics:read"])
    client = env.make_client()
    url = f"/api/projects/{workspace['project_id']}/next-suggestion/rediagnose/status"
    headers = {"Authorization": f"Bearer {token}"}
    params = {"stage": "what", "branch": workspace["branch"]}

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_with_slot",
        description="run one",
        execution_ref="execution-one",
    )
    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_empty",
        execution_ref="execution-two",
    )

    latest = (await client.get(url, params=params, headers=headers)).json()
    assert latest["suggestion"]["code"] == "PERCEPTION_DONE_EMPTY"

    referenced = (
        await client.get(
            url,
            params={**params, "execution_ref": "execution-one"},
            headers=headers,
        )
    ).json()
    assert referenced["suggestion"]["code"] == "ACTOR_SLOT"
    assert referenced["suggestion"]["description"] == "run one"


@pytest.mark.asyncio
async def test_rediagnose_status_separates_invalidation_from_legal_empty(env):
    cookie = env.make_client()
    await register(cookie, "a08-status-invalidated@test.local")
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-status-invalidated@test.local"
                )
            )
        )
    workspace = await provision_workspace(cookie, name="Status invalidation")
    ids = await db_ids(env, workspace["project_id"])
    token = await _bearer_token(env, user_id, ["diagnostics:read"])
    client = env.make_client()
    url = f"/api/projects/{workspace['project_id']}/next-suggestion/rediagnose/status"
    headers = {"Authorization": f"Bearer {token}"}
    params = {"stage": "what", "branch": workspace["branch"]}

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_empty",
        execution_ref="invalidated-run",
    )
    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="stale",
        execution_ref="invalidated-run",
    )
    invalidated = (
        await client.get(
            url,
            params={**params, "execution_ref": "invalidated-run"},
            headers=headers,
        )
    ).json()
    assert invalidated["suggestion"]["code"] == "PERCEPTION_INVALIDATED"
    assert invalidated["suggestion"]["status"] == "failed"

    async with env.factory() as session:
        from backend.database.model import ActivityEventModel

        before = int(
            await session.scalar(
                select(func.count()).select_from(ActivityEventModel)
            )
        )
    for _ in range(3):
        assert (
            await client.get(
                url,
                params={**params, "execution_ref": "invalidated-run"},
                headers=headers,
            )
        ).status_code == 200
    async with env.factory() as session:
        after = int(
            await session.scalar(
                select(func.count()).select_from(ActivityEventModel)
            )
        )
    assert after == before

    await _seed_terminal(
        env,
        project_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        user_id=user_id,
        status="done_empty",
        execution_ref="all-empty-run",
    )
    legal_empty = (
        await client.get(
            url,
            params={**params, "execution_ref": "all-empty-run"},
            headers=headers,
        )
    ).json()
    assert legal_empty["suggestion"]["code"] == "PERCEPTION_DONE_EMPTY"
