"""R5：HTTP 错误响应合同回归。

覆盖 A01 异常迁移与前置查询移除涉及的运行时分支：内部保持稳定 code，
外部 status / detail / 结构必须与迁移前一致。
"""

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from types import SimpleNamespace

from backend.api.dependencies.auth import get_current_user
from backend.database.database import get_session
from backend.database.model import (
    Base,
    BranchWorkspaceModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.main import app


@pytest.fixture
async def env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        project = ProjectModel(
            public_id="error-contract-project",
            owner_user_id=1,
            name="Error contract project",
            user_requirements="",
        )
        session.add(project)
        await session.flush()
        from backend.database.model import ProjectMemberModel as _OwnerMember
        session.add(_OwnerMember(project_id=project.id, user_id=project.owner_user_id, role="owner", status="active"))
        await session.flush()
        branch = RequirementBranchModel(
            project_id=project.id,
            name="feature",
            created_by_user_id=1, responsible_user_id=1,
            is_default=False,
            is_protected=False,
        )
        session.add(branch)
        await session.flush()
        session.add(BranchWorkspaceModel(project_id=project.id, branch_id=branch.id))
        await session.commit()

        async def session_dependency():
            yield session

        overrides = dict(app.dependency_overrides)
        app.dependency_overrides[get_session] = session_dependency
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=1, preferred_locale="zh-CN"
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://error-contract.test",
        ) as client:
            yield project, client
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)
    await engine.dispose()


@pytest.mark.asyncio
async def test_flow_transition_missing_keeps_status_and_detail(env):
    project, client = env
    base = f"/api/projects/{project.public_id}/flows/999/transitions/888"

    fetched = await client.get(f"{base}?branch=feature")
    assert fetched.status_code == 404
    assert fetched.json() == {"detail": "Flow transition not found"}

    updated = await client.put(f"{base}?branch=feature", json={"label": "renamed"})
    assert updated.status_code == 404
    assert updated.json() == {"detail": "Flow transition not found"}

    deleted = await client.delete(f"{base}?branch=feature")
    assert deleted.status_code == 404
    assert deleted.json() == {"detail": "Flow transition not found"}


@pytest.mark.asyncio
async def test_flow_missing_keeps_status_and_detail(env):
    project, client = env
    project_db_id = project.id
    base = f"/api/projects/{project.public_id}/flows/777"

    paths = await client.get(f"{base}/paths?branch=feature")
    assert paths.status_code == 404
    assert paths.json() == {"detail": "Flow not found"}

    usage = await client.get(f"{base}/object-usage?branch=feature")
    assert usage.status_code == 404
    assert usage.json() == {"detail": "Flow not found"}

    created = await client.post(
        f"{base}/transitions?branch=feature",
        json={"source_step_id": 1, "target_step_id": 2},
    )
    assert created.status_code == 404
    assert created.json() == {
        "detail": f"Flow 777 not found in project {project_db_id}"
    }


@pytest.mark.asyncio
async def test_node_status_missing_node_keeps_status_and_detail(env):
    project, client = env
    base = f"/api/projects/{project.public_id}/node-status?branch=feature"

    unknown = await client.patch(
        base,
        json={"node_kind": "bogus", "node_id": 1, "confirmation_status": "confirmed"},
    )
    assert unknown.status_code == 400
    assert unknown.json() == {"detail": "Unknown node_kind: bogus"}

    missing = await client.patch(
        base,
        json={"node_kind": "actor", "node_id": 999, "confirmation_status": "confirmed"},
    )
    assert missing.status_code == 404
    assert missing.json() == {"detail": "actor(id=999) not found"}
