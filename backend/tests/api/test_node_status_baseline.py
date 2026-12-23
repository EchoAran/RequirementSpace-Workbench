"""
Baseline tests for node status updates.
Verifies that:
1. Owner can update a single node's confirmation status.
2. Owner can batch update multiple nodes' confirmation statuses.
3. Update fails for non-owners (returns 404).
"""
import os

import pytest
from fastapi.testclient import TestClient
from backend.tests.support.revision_client import SyncRevisionClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

if "LLM_CONFIG_ENCRYPTION_KEY" not in os.environ:
    os.environ["LLM_CONFIG_ENCRYPTION_KEY"] = "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI="

from backend.api.modules.version_control.application.clean_initialization import create_initial_workspace
from backend.database.database import Base, get_session
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.main import app

DATABASE_URL = "sqlite+aiosqlite:///:memory:"

@pytest.fixture
async def test_db():
    engine = create_async_engine(
        DATABASE_URL,
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_session():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = override_get_session
    yield session_factory
    app.dependency_overrides.pop(get_session, None)
    await engine.dispose()


def register_user(client, email, password):
    res = client.post("/api/auth/register", json={"email": email, "password": password})
    assert res.status_code == 200
    user_id = int(res.json()["id"])
    cookie = client.cookies.get("auth_session")
    assert cookie
    return user_id, cookie


@pytest.mark.asyncio
async def test_node_status_updates_baseline(test_db):
    client = SyncRevisionClient(TestClient(app))
    user_a_id, cookie_a = register_user(client, "owner@node.test", "password123")
    client.cookies.clear()
    _user_b_id, cookie_b = register_user(client, "other@node.test", "password123")

    async with test_db() as session:
        project = ProjectModel(name="Proj", description="", owner_user_id=user_a_id, user_requirements="")
        session.add(project)
        await session.commit()
        from backend.database.model import ProjectMemberModel as _OwnerMember
        session.add(_OwnerMember(project_id=project.id, user_id=project.owner_user_id, role="owner", status="active"))
        await session.flush()
        await session.commit()
        # New-world invariant: every project owns a protected main branch and workspace.
        await session.run_sync(lambda s: create_initial_workspace(s, project))

    # Owner creates a writable feature branch for node status updates.
    client.cookies.clear()
    client.cookies.set("auth_session", cookie_a)
    branch_resp = client.post(
        f"/api/projects/{project.public_id}/branches",
        json={"name": "feature/node-status", "from_ref": "main"}
    )
    assert branch_resp.status_code == 201

    async with test_db() as session:
        feature_ws = (await session.execute(
            select(BranchWorkspaceModel).join(
                RequirementBranchModel, RequirementBranchModel.id == BranchWorkspaceModel.branch_id
            ).where(
                BranchWorkspaceModel.project_id == project.id,
                RequirementBranchModel.name == "feature/node-status",
            )
        )).scalar_one()

        actor = ActorModel(
            name="Actor 1", description="", project_id=project.id,
            workspace_id=feature_ws.id, confirmation_status="ai_assumption"
        )
        feature = FeatureModel(
            name="Feature 1", description="", project_id=project.id,
            workspace_id=feature_ws.id, confirmation_status="ai_assumption"
        )
        session.add_all([actor, feature])
        await session.commit()

        project_public_id = project.public_id
        actor_id = actor.id
        feature_id = feature.id

    # 1. Owner updates single node status (ai_assumption -> needs_confirmation)
    client.cookies.clear()
    client.cookies.set("auth_session", cookie_a)
    payload = {
        "node_kind": "actor",
        "node_id": actor_id,
        "confirmation_status": "needs_confirmation"
    }
    res = client.patch(f"/api/projects/{project_public_id}/node-status?branch=feature/node-status", json=payload)
    assert res.status_code == 200
    assert res.json()["confirmation_status"] == "needs_confirmation"

    # Verify database update
    async with test_db() as session:
        db_actor = await session.get(ActorModel, actor_id)
        assert db_actor.confirmation_status == "needs_confirmation"

    # 2. Owner batch updates multiple nodes (needs_confirmation / ai_assumption -> confirmed)
    batch_payload = {
        "nodes": [
            {"node_kind": "actor", "node_id": actor_id, "confirmation_status": "confirmed"},
            {"node_kind": "feature", "node_id": feature_id, "confirmation_status": "confirmed"}
        ],
        "confirmation_status": "confirmed"
    }
    res = client.patch(f"/api/projects/{project_public_id}/node-status/batch?branch=feature/node-status", json=batch_payload)
    assert res.status_code == 200
    assert res.json()["updated_count"] == 2

    # Verify database update
    async with test_db() as session:
        db_actor = await session.get(ActorModel, actor_id)
        db_feature = await session.get(FeatureModel, feature_id)
        assert db_actor.confirmation_status == "confirmed"
        assert db_feature.confirmation_status == "confirmed"

    # 3. Non-owner tries to update node status (returns 404)
    client.cookies.clear()
    client.cookies.set("auth_session", cookie_b)
    payload = {
        "node_kind": "actor",
        "node_id": actor_id,
        "confirmation_status": "needs_confirmation"
    }
    res = client.patch(f"/api/projects/{project_public_id}/node-status?branch=feature/node-status", json=payload)
    assert res.status_code == 404
