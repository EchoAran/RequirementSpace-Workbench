"""A08 第三轮：感知 Job 发布时复查原委托连接。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from backend.api.modules.diagnosis_quality.perception.application.job_executor import (
    PerceptionJobExecutor,
)
from backend.database.model import (
    OAuthConnectionModel,
    PerceptionJobModel,
    PerceptionSlotModel,
    ProjectModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _user_id(env, email: str) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(UserModel.id).where(UserModel.email == email)
            )
        )


@pytest.mark.asyncio
async def test_perception_requestor_check_uses_recorded_connection(env):
    client = env.make_client()
    await register(client, "a08-perception-delegated@test.local")
    user_id = await _user_id(env, "a08-perception-delegated@test.local")
    workspace = await provision_workspace(client, name="Perception delegation")
    ids = await db_ids(env, workspace["project_id"])
    async with env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == workspace["project_id"]
            )
        )
        connection = OAuthConnectionModel(
            public_id="conn-perception",
            user_id=user_id,
            client_id="client-perception",
            client_name="Perception client",
            resource="https://workbench.example.test/api",
            scopes_json=["generation:invoke"],
            project_access_mode="all",
            project_ids_json=[],
        )
        session.add(connection)
        await session.flush()
        job = PerceptionJobModel(
            project_id=project.id,
            workspace_id=ids["workspace_id"],
            stage="what",
            perception_kind="actor",
            target_type="project",
            target_id="",
            context_hash="hash",
            triggered_by_user_id=user_id,
            input_basis_json={
                "_requested_by_connection_id": connection.id,
            },
            status="running",
        )
        session.add(job)
        await session.commit()

        assert await PerceptionJobExecutor._requestor_allowed(job, session) is True
        connection.revoked_at = datetime.now(UTC)
        await session.commit()
        assert await PerceptionJobExecutor._requestor_allowed(job, session) is False

        cookie_job = PerceptionJobModel(
            project_id=project.id,
            workspace_id=ids["workspace_id"],
            stage="what",
            perception_kind="actor",
            target_type="project",
            target_id="",
            context_hash="cookie-hash",
            triggered_by_user_id=user_id,
            input_basis_json={},
            status="running",
        )
        session.add(cookie_job)
        await session.commit()
        assert (
            await PerceptionJobExecutor._requestor_allowed(cookie_job, session)
            is True
        )
        assert (
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
            == 0
        )
