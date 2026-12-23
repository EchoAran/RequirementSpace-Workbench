import os
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

if "LLM_CONFIG_ENCRYPTION_KEY" not in os.environ:
    os.environ["LLM_CONFIG_ENCRYPTION_KEY"] = "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI="

from backend.api.modules.diagnosis_quality.finding.application.finding_service import FindingService
from backend.database.database import Base, ProtocolAsyncSession, get_session
from backend.database.model import (
    ActivityEventModel,
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    FeatureModel,
    FlowModel,
    FlowStepModel,
    ProjectModel,
    RequirementBranchModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
    feature_actor_table,
    flow_step_actor_table,
)
from backend.main import app
from backend.schemas import BlockingScope, Finding, FindingType, IssueSeverity, IssueStage

DATABASE_URL = "sqlite+aiosqlite:///:memory:"

@pytest.fixture
async def transition_test_db():
    engine = create_async_engine(
        DATABASE_URL,
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = sessionmaker(engine, class_=ProtocolAsyncSession, expire_on_commit=False)

    async def override_get_session():
        session = session_factory()
        try:
            yield session
        except Exception:
            operation = session.info.get("operation")
            if operation is None or not operation.mutable:
                await session.rollback()
            raise
        else:
            operation = session.info.get("operation")
            if operation is None or not operation.mutable:
                await session.close()

    app.dependency_overrides[get_session] = override_get_session
    yield session_factory
    app.dependency_overrides.pop(get_session, None)
    await engine.dispose()


def _register_and_login(client):
    reg_payload = {"email": "test_user@example.com", "password": "password123"}
    res = client.post("/api/auth/register", json=reg_payload)
    user_id = int(res.json()["id"])
    login_payload = {"email": "test_user@example.com", "password": "password123"}
    client.post("/api/auth/login", json=login_payload)
    return user_id


async def _complete_what_stage(session_factory, public_project_id, branch_name: str | None = None):
    async with session_factory() as session:
        project = (await session.execute(
            sa.select(ProjectModel).where(ProjectModel.public_id == public_project_id)
        )).scalar_one()
        stmt = sa.select(BranchWorkspaceModel).where(BranchWorkspaceModel.project_id == project.id)
        if branch_name:
            stmt = stmt.join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id
            ).where(RequirementBranchModel.name == branch_name)
        ws_obj = (await session.execute(stmt)).scalars().first()
        ws_id = ws_obj.id if ws_obj else None

        actor = ActorModel(project_id=project.id, workspace_id=ws_id, name="Warehouse Clerk", description="Handles inbound stock")
        feature = FeatureModel(project_id=project.id, workspace_id=ws_id, name="Register inbound stock", description="Create an inbound record")
        session.add_all([actor, feature])
        await session.flush()
        await session.execute(feature_actor_table.insert().values(feature_id=feature.id, actor_id=actor.id))
        scenario = ScenarioModel(
            project_id=project.id,
            workspace_id=ws_id,
            feature_id=feature.id,
            actor_id=actor.id,
            name="Warehouse clerk registers inbound stock",
            content="Given stock arrives, when the clerk records it, then the inventory is updated",
        )
        session.add(scenario)
        await session.flush()
        session.add(ScenarioAcceptanceCriterionModel(
            scenario_id=scenario.id,
            workspace_id=ws_id,
            position=1,
            content="Inventory quantity is updated after inbound registration",
        ))
        await session.commit()


async def _complete_how_stage(session_factory, public_project_id, branch_name: str | None = None):
    async with session_factory() as session:
        project = (await session.execute(
            sa.select(ProjectModel).where(ProjectModel.public_id == public_project_id)
        )).scalar_one()
        stmt = sa.select(BranchWorkspaceModel).where(BranchWorkspaceModel.project_id == project.id)
        if branch_name:
            stmt = stmt.join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id
            ).where(RequirementBranchModel.name == branch_name)
        ws_obj = (await session.execute(stmt)).scalars().first()
        ws_id = ws_obj.id if ws_obj else None

        actor = (await session.execute(
            sa.select(ActorModel).where(
                ActorModel.project_id == project.id,
                ActorModel.workspace_id == ws_id,
            )
        )).scalars().first()
        flow = FlowModel(project_id=project.id, workspace_id=ws_id, name="Inbound registration flow", description="Register inbound stock")
        session.add(flow)
        await session.flush()
        step = FlowStepModel(
            flow_id=flow.id,
            workspace_id=ws_id,
            position=1,
            name="Record inbound stock",
            description="Clerk records the arrived stock",
            step_type="task",
        )
        session.add(step)
        await session.flush()
        await session.execute(flow_step_actor_table.insert().values(flow_step_id=step.id, actor_id=actor.id))
        await session.commit()


@pytest.mark.asyncio
async def test_stage_transition_endpoints(transition_test_db):
    client = TestClient(app)
    user_id = _register_and_login(client)

    # 1. Create a blank project
    create_payload = {
        "name": "Test Project",
        "initial_intent": "Test PRD requirements",
        "description": "Test Description"
    }
    response = client.post("/api/blank_projects", json=create_payload)
    assert response.status_code == 200
    project_id = response.json()["projectId"]

    # 2. Directly transitioning protected main must be rejected with 403
    with patch.object(FindingService, "list_findings", return_value=[]):
        resp_main = client.post(
            f"/api/projects/{project_id}/stage-transition",
            json={"action": "enter_how", "force": False}
        )
        assert resp_main.status_code == 403

    # 3. Create a feature branch
    branch_resp = client.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "feature/phase-1", "from_ref": "main"}
    )
    assert branch_resp.status_code == 201

    # 4. A blank project on feature branch must not be unlocked just because there are no blocking findings.
    with patch.object(FindingService, "list_findings", return_value=[]):
        response = client.post(
            f"/api/projects/{project_id}/stage-transition?branch=feature/phase-1",
            json={"action": "enter_how", "force": False}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "blocked"
        assert data["unlockedStage"] is None
        assert "what" not in data["unlockedStages"]

    await _complete_what_stage(transition_test_db, project_id, branch_name="feature/phase-1")

    # 5. Test transition enter_how when mandatory checks pass and there are no blocking findings.
    with patch.object(FindingService, "list_findings", return_value=[]):
        response = client.post(
            f"/api/projects/{project_id}/stage-transition?branch=feature/phase-1",
            json={"action": "enter_how", "force": False}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "unlocked"
        assert data["action"] == "enter_how"
        assert data["unlockedStage"] == "what"
        assert "what" in data["unlockedStages"]
        assert len(data["blockingFindings"]) == 0

    await _complete_how_stage(transition_test_db, project_id, branch_name="feature/phase-1")

    # 6. Test transition enter_scope when there ARE blocking findings and force=False
    mock_finding = Finding(
        findingId="how:FLOW_ERROR:flow:1",
        type=FindingType.GATE_CONDITION,
        stage=IssueStage.HOW,
        code="FLOW_ERROR",
        severity=IssueSeverity.BLOCKING,
        title="泳道流程错误",
        description="描述测试泳道流程错误",
        blockingScope=BlockingScope.STAGE_TRANSITION,
        metadata={}
    )
    with patch.object(FindingService, "list_findings", return_value=[mock_finding]):
        response = client.post(
            f"/api/projects/{project_id}/stage-transition?branch=feature/phase-1",
            json={"action": "enter_scope", "force": False}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "blocked"
        assert len(data["blockingFindings"]) == 1
        assert data["blockingFindings"][0]["code"] == "FLOW_ERROR"

    # 7. Test transition enter_scope when there ARE blocking findings and force=True
    with patch.object(FindingService, "list_findings", return_value=[mock_finding]):
        response = client.post(
            f"/api/projects/{project_id}/stage-transition?branch=feature/phase-1",
            json={"action": "enter_scope", "force": True}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "unlocked"
        assert data["unlockedStage"] == "how"
        assert data["unlockedStages"] == ["what", "how"] # Stable ordered: what, then how
        assert len(data["blockingFindings"]) == 0

        # Verify audit logs for forced transition
        async with transition_test_db() as session:
            res_db = await session.execute(
                sa.select(AuditLogModel).where(
                    AuditLogModel.action_type == "stage_transition_forced"
                )
            )
            log = res_db.scalar_one_or_none()
            assert log is not None
            assert log.actor_user_id == user_id
            assert log.payload["is_forced_transition"] is True
            assert log.payload["from_stage"] == "how"
            assert log.payload["target_stage"] == "scope"
            assert log.payload["blocking_finding_ids"] == ["how:FLOW_ERROR:flow:1"]
            assert log.payload["operator_id"] == user_id

    # 8. Direct unlock route must not be exposed.
    response = client.post(
        f"/api/projects/{project_id}/unlock-stage",
        json={"stage": "invalid-stage-name"}
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_stage_metadata_refreshes_workspace_activity_without_model_revision(
    transition_test_db,
):
    client = TestClient(app)
    _register_and_login(client)
    project_id = client.post(
        "/api/blank_projects",
        json={"name": "Stage metadata events", "initial_intent": "Refresh current branch", "description": ""},
    ).json()["projectId"]
    branch = client.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "feature/events", "from_ref": "main"},
    )
    assert branch.status_code == 201, branch.text
    await _complete_what_stage(transition_test_db, project_id, branch_name="feature/events")

    async def snapshot():
        async with transition_test_db() as session:
            ws = (await session.execute(
                sa.select(BranchWorkspaceModel)
                .join(RequirementBranchModel, RequirementBranchModel.id == BranchWorkspaceModel.branch_id)
                .where(RequirementBranchModel.name == "feature/events")
            )).scalar_one()
            events = (await session.execute(
                sa.select(ActivityEventModel)
                .where(
                    ActivityEventModel.scope_type == "workspace",
                    ActivityEventModel.scope_id == ws.id,
                )
                .order_by(ActivityEventModel.sequence.asc())
            )).scalars().all()
            return {
                "ws_id": ws.id,
                "revision": ws.model_revision,
                "sequence": ws.activity_sequence,
                "unlocked": ws.unlocked_stages,
                "kano": ws.kano_status,
                "events": [
                    (event.sequence, event.event_type, event.scope_type, event.scope_id, event.workspace_id, bool(event.requires_projection))
                    for event in events
                ],
            }

    before = await snapshot()
    with patch.object(FindingService, "list_findings", return_value=[]):
        entered = client.post(
            f"/api/projects/{project_id}/stage-transition?branch=feature/events",
            json={"action": "enter_how", "force": False},
        )
    assert entered.status_code == 200, entered.text
    assert entered.json()["status"] == "unlocked"
    after_enter = await snapshot()
    assert after_enter["revision"] == before["revision"]
    assert after_enter["sequence"] == before["sequence"] + 1, after_enter
    assert len(after_enter["events"]) == len(before["events"]) + 1
    assert after_enter["events"][-1] == (
        after_enter["sequence"], "project.stage.transition", "workspace",
        after_enter["ws_id"], after_enter["ws_id"], False,
    )

    async with transition_test_db() as session:
        feature = (await session.execute(
            sa.select(FeatureModel).where(
                FeatureModel.workspace_id == after_enter["ws_id"]
            )
        )).scalars().first()
        session.add(ScopeModel(
            workspace_id=after_enter["ws_id"],
            feature_id=feature.id,
            status="current",
            reason="manual decision",
        ))
        await session.commit()

    skip_headers = {"Idempotency-Key": "stage-metadata-skip"}
    skipped = client.post(
        f"/api/projects/{project_id}/scope/skip_kano?branch=feature/events",
        headers=skip_headers,
    )
    assert skipped.status_code == 200, skipped.text
    after_skip = await snapshot()
    assert after_skip["kano"] == "skipped"
    assert after_skip["revision"] == after_enter["revision"]
    assert after_skip["sequence"] == after_enter["sequence"] + 1
    assert after_skip["events"][-1] == (
        after_skip["sequence"], "requirement.scope.kano.skip", "workspace",
        after_skip["ws_id"], after_skip["ws_id"], False,
    )

    replay = client.post(
        f"/api/projects/{project_id}/scope/skip_kano?branch=feature/events",
        headers=skip_headers,
    )
    assert replay.status_code == 200, replay.text
    after_replay = await snapshot()
    assert after_replay["kano"] == "skipped"
    assert after_replay["revision"] == after_skip["revision"]
    assert after_replay["sequence"] == after_skip["sequence"]
    assert after_replay["events"] == after_skip["events"]

    reset = client.post(
        f"/api/projects/{project_id}/scope/reset_kano?branch=feature/events",
        headers={"Idempotency-Key": "stage-metadata-reset"},
    )
    assert reset.status_code == 200, reset.text
    after_reset = await snapshot()
    assert after_reset["kano"] == "missing"
    assert after_reset["revision"] == after_replay["revision"]
    assert after_reset["sequence"] == after_replay["sequence"] + 1
    assert after_reset["events"][-1] == (
        after_reset["sequence"], "requirement.scope.kano.reset", "workspace",
        after_reset["ws_id"], after_reset["ws_id"], False,
    )
