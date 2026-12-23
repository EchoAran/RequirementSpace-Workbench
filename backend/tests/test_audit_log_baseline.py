"""
Baseline tests for audit logs.
Verifies that:
1. Operations on node statuses write to the audit log.
2. We can list audit logs for a project via the API.
"""
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

if "LLM_CONFIG_ENCRYPTION_KEY" not in os.environ:
    os.environ["LLM_CONFIG_ENCRYPTION_KEY"] = "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI="

from sqlalchemy import select

from backend.tests.support.operations import create_branch_with_initialization
from backend.api.modules.version_control.application.branch_service import create_branch
from backend.api.modules.version_control.application.clean_initialization import create_initial_workspace
from backend.api.modules.version_control.schemas import BranchCreateRequest
from backend.database.database import Base, get_session
from backend.database.model import ActorModel, BranchWorkspaceModel, ProjectModel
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
async def test_audit_logs_baseline(test_db):
    client = TestClient(app)
    user_id, cookie = register_user(client, "audit@baseline.test", "password123")

    async with test_db() as session:
        project = ProjectModel(name="Proj", description="", owner_user_id=user_id, user_requirements="")
        session.add(project)
        await session.flush()
        from backend.database.model import ProjectMemberModel as _OwnerMember
        session.add(_OwnerMember(project_id=project.id, user_id=project.owner_user_id, role="owner", status="active"))
        await session.flush()
        # New-world invariant: audit-log routes resolve the branch context.
        await session.run_sync(lambda s: create_initial_workspace(s, project))

        def _seed(s):
            branch = create_branch_with_initialization(s, project.id, BranchCreateRequest(name="feature/audit"), user_id=user_id)
            ws = s.scalar(select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == branch.id))
            return ws.id, ws.model_revision

        feature_ws_id, feature_revision = await session.run_sync(_seed)

        actor = ActorModel(
            name="Actor 1", description="", project_id=project.id,
            workspace_id=feature_ws_id, confirmation_status="ai_assumption",
        )
        session.add(actor)
        await session.commit()

        project_public_id = project.public_id
        actor_id = actor.id

    client.cookies.clear()
    client.cookies.set("auth_session", cookie)

    # 1. Update confirmation status (writes require a writable feature branch)
    payload = {
        "node_kind": "actor",
        "node_id": actor_id,
        "confirmation_status": "needs_confirmation"
    }
    res = client.patch(
        f"/api/projects/{project_public_id}/node-status?branch=feature/audit",
        json=payload,
        headers={"X-Model-Revision": str(feature_revision)},
    )
    assert res.status_code == 200

    # 2. Verify audit log is recorded and can be queried via API
    res = client.get(f"/api/projects/{project_public_id}/audit-logs")
    assert res.status_code == 200
    logs = res.json()
    assert len(logs) >= 1

    status_log = next((l for l in logs if l["actionType"] == "update_confirmation_status"), None)
    assert status_log is not None
    assert status_log["targetType"] == "actor"
    assert status_log["targetId"] == str(actor_id)
    assert "old_status" in status_log["payload"]
    assert "new_status" in status_log["payload"]
