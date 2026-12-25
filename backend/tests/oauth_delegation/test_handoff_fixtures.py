"""A08-05：匿名测试夹具覆盖与可复用性。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from backend.database.model import (
    ActorModel,
    ChoiceModel,
    CollaborationTaskModel,
    ProjectModel,
)
from backend.tests.oauth_delegation.fixtures import seed_anonymous_fixtures


@pytest.mark.asyncio
async def test_a08_05_anonymous_fixture_covers_roles_policies_and_connections(env):
    fixtures = await seed_anonymous_fixtures(env)

    async with env.factory() as session:
        owner_managed = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == fixtures.project_owner_managed
            )
        )
        independent = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == fixtures.project_independent_review
            )
        )
        assert owner_managed.merge_policy == "owner_managed"
        assert independent.merge_policy == "independent_review"

        confirmed = await session.get(ActorModel, fixtures.confirmed_actor_id)
        unconfirmed = await session.get(ActorModel, fixtures.unconfirmed_actor_id)
        assert confirmed.confirmation_status == "confirmed"
        assert unconfirmed.confirmation_status == "needs_confirmation"

        task = await session.get(
            CollaborationTaskModel, fixtures.confirmation_task_id
        )
        assert task is not None and task.status == "open"
        from backend.database.model import ProjectMemberModel

        members = (
            await session.execute(
                select(ProjectMemberModel.role).where(
                    ProjectMemberModel.project_id == owner_managed.id,
                    ProjectMemberModel.status == "active",
                )
            )
        ).scalars().all()
        assert set(members) >= {"owner", "editor", "reviewer", "viewer"}

        candidate = await session.get(ChoiceModel, fixtures.candidate_choice_id)
        assert candidate is not None and candidate.status == "candidate"

    # 失效连接：过期与已撤销都应返回 401 invalid_token。
    bare = env.make_client()
    expired = await bare.get(
        "/api/projects",
        headers={"Authorization": f"Bearer {fixtures.expired_access_token}"},
    )
    assert expired.status_code == 401
    revoked = await bare.get(
        "/api/projects",
        headers={"Authorization": f"Bearer {fixtures.revoked_access_token}"},
    )
    assert revoked.status_code == 401

    # 零项目账号；并从公开应用入口与 HTTP 接口调用知识交接示例。
    zero = env.make_client()
    from backend.tests.project_lifecycle.helpers import login

    await login(zero, fixtures.zero_project_user)
    empty = await zero.get("/api/projects")
    assert empty.status_code == 200
    assert empty.json() == []

    workspace = await zero.post("/api/knowledge_workspaces")
    assert workspace.status_code == 201, workspace.text
    workspace_id = workspace.json()["public_id"]
    documents = await zero.get(
        f"/api/knowledge_workspaces/{workspace_id}/documents"
    )
    assert documents.status_code == 200
    assert documents.json() == []

    from backend.api.modules.project_knowledge.public import (
        KnowledgeApplicationService,
    )
    from backend.application.access import load_principal
    from backend.database.model import UserModel

    async with env.factory() as session:
        zero_user = await session.scalar(
            select(UserModel).where(UserModel.email == fixtures.zero_project_user)
        )
        principal = await load_principal(session, zero_user.id)
        public_workspace = await KnowledgeApplicationService.create_account_workspace(
            session, principal
        )
        public_documents = await KnowledgeApplicationService.list_workspace_documents(
            session, principal, public_workspace.public_id
        )
        assert public_documents == []
