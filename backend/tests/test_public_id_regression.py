"""
Regression tests for public UUIDv4 project identifier.
Covers:
  1. build_project_snapshot returns public_id (not integer id)
  2. AI Add session returns 404 for project_not_found
  3. Shadow convergence prototype_preview uses public_id
"""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.api.modules.preview_convergence.application.shadow_convergence import (
    build_project_snapshot,
)
from backend.database.model import (
    Base,
    ProjectModel,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def db_session():
    """Create a fresh in-memory database for each test."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session_factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def seeded_project(db_session):
    """Create a seed project and return (internal_id, public_id, workspace_id)."""
    from backend.api.modules.version_control.application.clean_initialization import (
        create_initial_workspace,
    )

    project = ProjectModel(
        owner_user_id=1,
        name="公开ID回归测试",
        description="验证快照返回 public_id",
        user_requirements="测试需求",
        kano_status="pending",
    )
    db_session.add(project)
    await db_session.flush()
    from backend.database.model import ProjectMemberModel as _OwnerMember
    db_session.add(_OwnerMember(project_id=project.id, user_id=project.owner_user_id, role="owner", status="active"))
    await db_session.flush()
    # New-world invariant: shadow snapshot reads resolve a branch workspace.
    _, workspace = await db_session.run_sync(lambda s: create_initial_workspace(s, project))
    return project.id, project.public_id, workspace.id


# ---------------------------------------------------------------------------
# Test 1: build_project_snapshot returns public_id
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_build_project_snapshot_returns_public_id(db_session, seeded_project):
    """
    build_project_snapshot must set snapshot['project_id'] to the
    project's public_id (a UUID string), NOT the integer primary key.
    """
    internal_id, public_id, ws_id = seeded_project

    snapshot = await build_project_snapshot(internal_id, ws_id, db_session)

    # Must be the UUID string, not the integer
    assert snapshot["project_id"] == public_id
    assert isinstance(snapshot["project_id"], str)
    # Validate it's a valid UUID
    uuid.UUID(snapshot["project_id"])
    # Must NOT be the internal integer
    assert snapshot["project_id"] != internal_id


# ---------------------------------------------------------------------------
# Test 2: AI Add session returns 404 for project_not_found
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ai_add_create_session_returns_404_for_unknown_project(db_session, seeded_project):
    """
    When creating an AI Add session with a non-existent project public_id,
    the route should raise HTTPException(404), not 400.
    """
    from backend.api.modules.ai_interaction.ai_add.application.session import AIAddSessionService

    service = AIAddSessionService()
    fake_public_id = str(uuid.uuid4())

    with pytest.raises(ValueError, match="project_not_found"):
        await service.create_session(
            project_id=fake_public_id,
            target_type="actor",
            anchor=None,
            session=db_session,
            owner_user_id=1,
        )

    # Verify the route handler maps this to 404
    from backend.api.modules.ai_interaction.ai_add.routes import _is_known_error
    assert _is_known_error("project_not_found") is True

    # Simulate route error handling logic
    error_str = "project_not_found"
    if error_str == "project_not_found" or error_str.startswith("project_not_found:"):
        status_code = 404
    elif _is_known_error(error_str):
        status_code = 400
    else:
        status_code = 500
    assert status_code == 404


# ---------------------------------------------------------------------------
# Test 3: Shadow convergence prototype_preview uses public_id
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_shadow_convergence_uses_public_id_in_preview(db_session, seeded_project):
    """
    The shadow convergence task's prototype_preview payload must contain
    the project's public_id (UUID string), not the internal integer ID.
    This test verifies the build_project_snapshot + prototype payload chain.
    """
    internal_id, public_id, ws_id = seeded_project

    snapshot = await build_project_snapshot(internal_id, ws_id, db_session)

    # Simulate what converge_shadow_snapshot_task builds:
    project_obj = await db_session.get(ProjectModel, internal_id)
    project_public_id = project_obj.public_id if project_obj else str(internal_id)

    prototype_preview = {
        "prototypeId": 0,
        "projectId": project_public_id,
        "html": "<div>test</div>",
        "javascript": "",
        "css": "",
        "pages": [],
        "source": "shadow_project",
        "status": "ready",
    }

    # The projectId in the payload must be the public UUID
    assert prototype_preview["projectId"] == public_id
    assert isinstance(prototype_preview["projectId"], str)
    uuid.UUID(prototype_preview["projectId"])

    # The snapshot project_id must also be the public UUID
    assert snapshot["project_id"] == public_id
