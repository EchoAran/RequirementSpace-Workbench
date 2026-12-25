"""A08 第五轮：感知后台执行绑定本次运行。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from backend.api.modules.diagnosis_quality.perception.application.job_executor import (
    PerceptionJobExecutor,
)
from backend.database.model import (
    PerceptionJobModel,
    PerceptionSlotModel,
    ProjectModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _seed_job(env, user_id: int, workspace_id: int, project_id: int, run_token: str):
    async with env.factory() as session:
        job = PerceptionJobModel(
            project_id=project_id,
            workspace_id=workspace_id,
            stage="what",
            perception_kind="actor",
            target_type="project",
            target_id="",
            context_hash=f"hash-{run_token}",
            triggered_by_user_id=user_id,
            input_basis_json={"_run_token": run_token},
            status="running",
        )
        session.add(job)
        await session.commit()
        return job.id


@pytest.mark.asyncio
async def test_old_run_cannot_publish_empty_fail_or_cleanup(env):
    client = env.make_client()
    await register(client, "a08-run-binding@test.local")
    workspace = await provision_workspace(client, name="Run binding")
    ids = await db_ids(env, workspace["project_id"])
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-run-binding@test.local"
                )
            )
        )
        project_id = int(
            await session.scalar(
                select(ProjectModel.id).where(
                    ProjectModel.public_id == workspace["project_id"]
                )
            )
        )
    executor = PerceptionJobExecutor()

    empty_id = await _seed_job(
        env, user_id, ids["workspace_id"], project_id, "new-run-empty"
    )
    async with env.factory() as session:
        job = await session.get(PerceptionJobModel, empty_id)
        await executor._mark_job_empty(job, session, 0.0, "old-run")
        await session.refresh(job)
        assert job.status == "running"
        await executor._mark_job_empty(job, session, 0.0, "new-run-empty")
        await session.commit()
        await session.refresh(job)
        assert job.status == "done_empty"

    slot_id = await _seed_job(
        env, user_id, ids["workspace_id"], project_id, "new-run-slot"
    )
    async with env.factory() as session:
        job = await session.get(PerceptionJobModel, slot_id)
        await executor._mark_job_with_slot(
            job, {"perception_description": "old"}, "old", session, 0.0, "old-run"
        )
        assert (
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
            == 0
        )
        await executor._mark_job_with_slot(
            job,
            {"perception_description": "new"},
            "new",
            session,
            0.0,
            "new-run-slot",
        )
        await session.refresh(job)
        assert job.status == "done_with_slot"
        assert (
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
            == 1
        )

    fail_id = await _seed_job(
        env, user_id, ids["workspace_id"], project_id, "new-run-fail"
    )
    async with env.factory() as session:
        job = await session.get(PerceptionJobModel, fail_id)
        await executor._handle_job_failure(
            job.id, RuntimeError("old"), session, 0.0, "old-run"
        )
        await session.refresh(job)
        assert job.status == "running"
        await executor._handle_job_failure(
            job.id, RuntimeError("new"), session, 0.0, "new-run-fail"
        )
        await session.refresh(job)
        assert job.status == "failed"
        assert "RuntimeError" in job.error_message
