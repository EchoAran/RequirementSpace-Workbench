import pytest
from sqlalchemy import select

from backend.database.model import (
    ActorModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    ProjectModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace


@pytest.mark.asyncio
async def test_direct_confirmation_creates_completed_task_and_binding(env):
    client = env.make_client()
    await register(client, "owner@a05.test")
    project = await provision_workspace(client, name="A05 direct")
    project_id = project["project_id"]
    branch = project["branch"]
    revision = project["revision"]

    created = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "直接确认对象", "description": "内容"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert created.status_code in (200, 201), created.text
    actor_id = created.json()["actor_id"]
    revision = int(created.headers["x-model-revision"])

    confirmed = await client.patch(
        f"/api/projects/{project_id}/node-status",
        params={"branch": branch},
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["decision_task_id"] is not None
    revision = int(confirmed.headers["x-model-revision"])

    async with env.factory() as session:
        actor = await session.get(ActorModel, actor_id)
        assert actor.confirmation_status == "confirmed"
        task = await session.scalar(
            select(CollaborationTaskModel).where(
                CollaborationTaskModel.id == confirmed.json()["decision_task_id"]
            )
        )
        assert task.status == "done"
        assert task.decision_source == "direct"
        assert task.completed_by_user_id is not None
        assert task.public_ref
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "actor",
                ConfirmationBindingModel.logical_uuid == actor.logical_uuid,
            )
        )
        assert binding is not None
        assert binding.task_id == task.id

    updated = await client.put(
        f"/api/projects/{project_id}/actors/{actor_id}",
        params={"branch": branch},
        json={"name": "直接确认对象", "description": "内容已变化"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert updated.status_code == 200, updated.text

    async with env.factory() as session:
        actor = await session.get(ActorModel, actor_id)
        assert actor.confirmation_status == "needs_confirmation"
        old_task = await session.scalar(
            select(CollaborationTaskModel).where(
                CollaborationTaskModel.id == confirmed.json()["decision_task_id"]
            )
        )
        assert old_task.status == "done"
        assert old_task.content_hash is not None
        assert (
            await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.kind == "actor",
                    ConfirmationBindingModel.logical_uuid == actor.logical_uuid,
                )
            )
            is None
        )
