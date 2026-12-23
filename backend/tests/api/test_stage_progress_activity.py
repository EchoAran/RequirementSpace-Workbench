import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

if "LLM_CONFIG_ENCRYPTION_KEY" not in os.environ:
    os.environ["LLM_CONFIG_ENCRYPTION_KEY"] = "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI="

from backend.database.database import Base, get_session
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    DomainRuleModel,
    FeatureModel,
    FeatureRelationModel,
    FlowModel,
    FlowStepModel,
    ProjectModel,
    RequirementBranchModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
    feature_actor_table,
)
from backend.main import app

DATABASE_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
async def progress_db():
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


def _client_and_project(progress_db, name="Stage Activity Project"):
    client = TestClient(app)
    client.post("/api/auth/register", json={"email": "stage_activity@example.com", "password": "password123"})
    client.post("/api/auth/login", json={"email": "stage_activity@example.com", "password": "password123"})
    response = client.post("/api/blank_projects", json={
        "name": name,
        "initial_intent": "Stage activity semantics",
        "description": "Stage activity semantics",
    })
    assert response.status_code == 200, response.text
    return client, response.json()["projectId"]


def _stages(client, public_id):
    response = client.get(f"/api/projects/{public_id}/stage-progress")
    assert response.status_code == 200, response.text
    data = response.json()
    return data, {stage["stage"]: stage for stage in data["stages"]}


async def _ids(progress_db, public_id):
    async with progress_db() as session:
        project = (await session.execute(
            select(ProjectModel).where(ProjectModel.public_id == public_id)
        )).scalar_one()
        workspace = (await session.execute(
            select(BranchWorkspaceModel).where(BranchWorkspaceModel.project_id == project.id)
        )).scalars().first()
        return project.id, workspace.id


async def _branch_workspaces(progress_db, public_id):
    async with progress_db() as session:
        project = (await session.execute(
            select(ProjectModel).where(ProjectModel.public_id == public_id)
        )).scalar_one()
        branches = (await session.execute(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project.id
            )
        )).scalars().all()
        workspaces = (await session.execute(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.project_id == project.id
            )
        )).scalars().all()
        by_branch = {workspace.branch_id: workspace for workspace in workspaces}
        return project.id, {
            branch.name: (branch.id, by_branch[branch.id].id)
            for branch in branches
        }


def _project_views(client, public_id, branch_ref):
    detail = client.get(f"/api/projects/{public_id}", params={"branch": branch_ref})
    assert detail.status_code == 200, detail.text
    hydration = client.get(
        f"/api/projects/{public_id}/hydrate", params={"branch": branch_ref}
    )
    assert hydration.status_code == 200, hydration.text
    listing = client.get("/api/projects")
    assert listing.status_code == 200, listing.text
    item = next(
        row for row in listing.json() if row["projectId"] == public_id
    )
    return detail.json(), hydration.json()["projectDetail"], item


@pytest.mark.asyncio
async def test_project_status_uses_workspace_content_authority(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspaces = await _branch_workspaces(progress_db, public_id)
    task_ref, (task_branch_id, task_ws_id) = next(
        (ref, ids) for ref, ids in workspaces.items() if ref != "main"
    )
    async with progress_db() as session:
        for workspace in (await session.execute(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.project_id == project_id
            )
        )).scalars():
            workspace.unlocked_stages = ""
        await session.commit()

    detail, hydration, item = _project_views(client, public_id, task_ref)
    assert detail["statusCode"] == "not_started"
    assert hydration["statusCode"] == "not_started"
    assert item["statusCode"] == "not_started"

    async def add_status_object(model):
        async with progress_db() as session:
            obj = model(
                project_id=project_id, workspace_id=task_ws_id,
                **({"title": "Rule", "statement": "A rule"} if model is DomainRuleModel
                   else {"name": "Object", "description": ""}),
            )
            session.add(obj)
            await session.flush()
            obj_id = obj.id
            await session.commit()
            return obj_id

    # Any of rule / feature / business object is real How/What construction content.
    for model in (DomainRuleModel, FeatureModel, BusinessObjectModel):
        obj_id = await add_status_object(model)
        detail, hydration, item = _project_views(client, public_id, task_ref)
        assert detail["statusCode"] == "in_progress", model.__name__
        assert hydration["statusCode"] == "in_progress", model.__name__
        # Project list remains the main-workspace view, not the task branch.
        assert item["statusCode"] == "not_started", model.__name__
        async with progress_db() as session:
            await session.delete(await session.get(model, obj_id))
            await session.commit()
        detail, hydration, _item = _project_views(client, public_id, task_ref)
        assert detail["statusCode"] == "not_started", model.__name__
        assert hydration["statusCode"] == "not_started", model.__name__

    # Backbone + pending/default scope is not converged; a formal decision is.
    async with progress_db() as session:
        actor = ActorModel(project_id=project_id, workspace_id=task_ws_id, name="Student", description="")
        feature = FeatureModel(project_id=project_id, workspace_id=task_ws_id, name="Feature", description="")
        flow = FlowModel(project_id=project_id, workspace_id=task_ws_id, name="Flow", description="")
        session.add_all([actor, feature, flow])
        await session.flush()
        scope = ScopeModel(
            workspace_id=task_ws_id, feature_id=feature.id,
            status="pending", reason="default",
        )
        session.add(scope)
        await session.commit()
        feature_id, scope_id = feature.id, scope.id
    detail, hydration, item = _project_views(client, public_id, task_ref)
    assert detail["statusCode"] == "scope_pending"
    assert hydration["statusCode"] == "scope_pending"
    assert item["statusCode"] == "not_started"

    async with progress_db() as session:
        scope = await session.get(ScopeModel, scope_id)
        scope.status = "current"
        await session.commit()
    detail, hydration, _item = _project_views(client, public_id, task_ref)
    assert detail["statusCode"] == "converged"
    assert hydration["statusCode"] == "converged"

    main_ws_id = workspaces["main"][1]
    async with progress_db() as session:
        main_rule = DomainRuleModel(
            project_id=project_id, workspace_id=main_ws_id,
            title="Main rule", statement="Only on main.", 
        )
        session.add(main_rule)
        await session.commit()
        main_rule_id = main_rule.id
    main_detail, main_hydration, item = _project_views(client, public_id, "main")
    assert main_detail["statusCode"] == "in_progress"
    assert main_hydration["statusCode"] == "in_progress"
    assert item["statusCode"] == "in_progress"
    task_detail, _task_hydration, _task_item = _project_views(client, public_id, task_ref)
    assert task_detail["statusCode"] == "converged"
    async with progress_db() as session:
        await session.delete(await session.get(DomainRuleModel, main_rule_id))
        await session.commit()
    main_detail, main_hydration, item = _project_views(client, public_id, "main")
    assert main_detail["statusCode"] == "not_started"
    assert main_hydration["statusCode"] == "not_started"
    assert item["statusCode"] == "not_started"

    # A formal Kano decision also counts; resetting it removes that Scope result.
    async with progress_db() as session:
        for model in (ScopeModel, FlowModel, ActorModel, FeatureModel):
            rows = (await session.execute(
                select(model).where(model.workspace_id == task_ws_id)
            )).scalars().all()
            for row in rows:
                await session.delete(row)
        ws = await session.get(BranchWorkspaceModel, task_ws_id)
        ws.kano_status = "skipped"
        await session.commit()
    detail, hydration, _item = _project_views(client, public_id, task_ref)
    assert detail["statusCode"] == "in_progress"
    assert hydration["statusCode"] == "in_progress"
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, task_ws_id)
        ws.kano_status = "missing"
        await session.commit()
    detail, hydration, _item = _project_views(client, public_id, task_ref)
    assert detail["statusCode"] == "not_started"
    assert hydration["statusCode"] == "not_started"
async def _add_what_complete(progress_db, project_id, workspace_id):
    async with progress_db() as session:
        actor = ActorModel(project_id=project_id, workspace_id=workspace_id, name="Student", description="")
        feature = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Reserve pickup", description="")
        session.add_all([actor, feature])
        await session.flush()
        await session.execute(feature_actor_table.insert().values(feature_id=feature.id, actor_id=actor.id))
        scenario = ScenarioModel(
            project_id=project_id, workspace_id=workspace_id, feature_id=feature.id,
            actor_id=actor.id, name="Pickup timeout", content="Student reserves and waits.",
        )
        session.add(scenario)
        await session.flush()
        session.add(ScenarioAcceptanceCriterionModel(
            scenario_id=scenario.id, workspace_id=workspace_id, position=1,
            content="Given a reservation, When 24 hours elapse, Then release it.",
        ))
        await session.commit()


@pytest.mark.asyncio
async def test_what_activity_single_feature_and_actor_only(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)

    data, stages = _stages(client, public_id)
    assert stages["what"]["statusCode"] == "unlocked_not_started"
    assert stages["what"]["hasContent"] is False
    assert data["previewReady"] is False
    assert set(data["previewUnreadyStages"]) == {"what", "how", "scope"}

    async with progress_db() as session:
        session.add(ActorModel(project_id=project_id, workspace_id=workspace_id, name="Student", description=""))
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["what"]["statusCode"] == "in_progress"
    assert stages["what"]["hasContent"] is True
    assert {c["code"] for c in stages["what"]["failedChecks"]} >= {"missing_leaf_features"}

    async with progress_db() as session:
        feature = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Reserve pickup", description="")
        session.add(feature)
        await session.commit()
    _, stages = _stages(client, public_id)
    what = stages["what"]
    assert what["statusCode"] == "in_progress"
    assert what["hasContent"] is True
    assert what["contentComplete"] is False
    codes = {c["code"] for c in what["failedChecks"]}
    assert {"missing_actors", "missing_leaf_features"}.isdisjoint(codes)
    assert {"leaf_feature_without_actor", "leaf_feature_without_scenario"} <= codes
    # A single unlinked top-level feature is a valid start, not a hidden first-root-only check.
    assert "missing_flows" not in codes
    assert any(t["name"] == "Reserve pickup" for c in what["failedChecks"] for t in c.get("targets", []))

    async with progress_db() as session:
        actor = (await session.execute(select(ActorModel).where(ActorModel.project_id == project_id))).scalars().first()
        feature = (await session.execute(select(FeatureModel).where(FeatureModel.project_id == project_id))).scalars().first()
        await session.execute(feature_actor_table.insert().values(feature_id=feature.id, actor_id=actor.id))
        scenario = ScenarioModel(
            project_id=project_id, workspace_id=workspace_id, feature_id=feature.id,
            actor_id=actor.id, name="Pickup timeout", content="Student reserves and waits.",
        )
        session.add(scenario)
        await session.flush()
        session.add(ScenarioAcceptanceCriterionModel(
            scenario_id=scenario.id, workspace_id=workspace_id, position=1,
            content="Given a reservation, When 24 hours elapse, Then release it.",
        ))
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["what"]["statusCode"] == "ready_to_advance"
    assert stages["what"]["contentComplete"] is True
    assert stages["what"]["hasContent"] is True
    assert stages["what"]["failedChecks"] == []


@pytest.mark.asyncio
async def test_how_activity_domain_rule_only_and_last_rule_removal(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = "what"
        await session.commit()

    _, stages = _stages(client, public_id)
    assert stages["how"]["statusCode"] == "unlocked_not_started"
    assert stages["how"]["hasContent"] is False

    async with progress_db() as session:
        rule = DomainRuleModel(
            project_id=project_id, workspace_id=workspace_id,
            title="Money must be reserved", statement="Money is reserved at pickup.",
            confirmation_status="needs_confirmation",
        )
        session.add(rule)
        await session.commit()

    _, stages = _stages(client, public_id)
    how = stages["how"]
    assert how["statusCode"] in ("in_progress", "blocked")
    assert how["hasContent"] is True
    assert how["contentComplete"] is False
    assert how["transitionAvailable"] is False
    assert "missing_flows" in {c["code"] for c in how["failedChecks"]}
    assert stages["scope"]["unlocked"] is False
    assert stages["scope"]["statusCode"] == "locked"

    async with progress_db() as session:
        for index in range(23):
            session.add(DomainRuleModel(
                project_id=project_id, workspace_id=workspace_id,
                title=f"Rule {index + 2}", statement="Formal unconfirmed rule.",
                confirmation_status="needs_confirmation",
            ))
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["how"]["statusCode"] == "in_progress"
    assert stages["how"]["hasContent"] is True
    assert "missing_flows" in {c["code"] for c in stages["how"]["failedChecks"]}
    assert stages["scope"]["statusCode"] == "locked"

    async with progress_db() as session:
        rules = (await session.execute(
            select(DomainRuleModel).where(DomainRuleModel.project_id == project_id)
        )).scalars().all()
        assert len(rules) == 24
        for rule in rules:
            await session.delete(rule)
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["how"]["statusCode"] == "unlocked_not_started"
    assert stages["how"]["hasContent"] is False
    assert "missing_flows" in {c["code"] for c in stages["how"]["failedChecks"]}


@pytest.mark.asyncio
async def test_how_business_object_and_flow_without_steps(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = "what"
        business_object = BusinessObjectModel(
            project_id=project_id, workspace_id=workspace_id, name="Reservation", description=""
        )
        session.add(business_object)
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["how"]["statusCode"] == "in_progress"
    assert stages["how"]["hasContent"] is True
    codes = {c["code"] for c in stages["how"]["failedChecks"]}
    assert "missing_flows" in codes

    async with progress_db() as session:
        business_object = (await session.execute(
            select(BusinessObjectModel).where(BusinessObjectModel.project_id == project_id)
        )).scalars().first()
        session.add(BusinessObjectAttributeModel(
            workspace_id=workspace_id, business_object_id=business_object.id,
            name="pickup_deadline", description="", data_type="datetime",
        ))
        session.add(FlowModel(
            project_id=project_id, workspace_id=workspace_id, name="Pickup flow", description=""
        ))
        await session.commit()
    _, stages = _stages(client, public_id)
    how = stages["how"]
    assert how["statusCode"] in ("in_progress", "blocked")
    assert how["hasContent"] is True
    assert "flows_without_steps" in {c["code"] for c in how["failedChecks"]}
    assert "missing_flows" not in {c["code"] for c in how["failedChecks"]}


@pytest.mark.asyncio
async def test_scope_activity_decisions_kano_lifecycle_and_empty_leaf_guard(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = "what,how"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "unlocked_not_started"
    assert stages["scope"]["hasContent"] is False

    # A pending/default row is not a formal scope decision.
    async with progress_db() as session:
        feature = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Feature A", description="")
        session.add(feature)
        await session.flush()
        session.add(ScopeModel(
            workspace_id=workspace_id, feature_id=feature.id, status="pending", reason="default"
        ))
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "unlocked_not_started"
    assert stages["scope"]["hasContent"] is False
    assert "missing_scope_decision" in {c["code"] for c in stages["scope"]["failedChecks"]}

    async with progress_db() as session:
        feature = (await session.execute(select(FeatureModel).where(FeatureModel.project_id == project_id))).scalars().first()
        scope = (await session.execute(select(ScopeModel).where(ScopeModel.feature_id == feature.id))).scalar_one()
        scope.status = "postponed"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "in_progress"
    assert stages["scope"]["hasContent"] is True
    assert "missing_scope_decision" not in {c["code"] for c in stages["scope"]["failedChecks"]}
    assert "kano_not_ready" in {c["code"] for c in stages["scope"]["failedChecks"]}

    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_status = "skipped"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "ready_to_advance"
    assert stages["scope"]["contentComplete"] is True

    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_status = "generated"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "ready_to_advance"
    assert stages["scope"]["hasContent"] is True

    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_generation_status = "generating"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "analysis_running"
    assert stages["scope"]["analysisStatus"]["status"] == "running"
    assert stages["scope"]["transitionAvailable"] is False
    assert stages["scope"]["contentComplete"] is True

    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_generation_status = "failed"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["analysisStatus"]["status"] == "failed"
    assert stages["scope"]["contentComplete"] is True
    assert stages["scope"]["hasContent"] is True

    # Formal reset + generation failure: transient failure is not a formal result.
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_status = "missing"
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "in_progress"
    assert stages["scope"]["analysisStatus"]["status"] == "failed"
    assert stages["scope"]["contentComplete"] is False
    assert "kano_not_ready" in {c["code"] for c in stages["scope"]["failedChecks"]}

    # Reset Kano: prior formal decisions still count, but completeness is no longer satisfied.
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_status = "missing"
        ws.kano_generation_status = None
        await session.commit()
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "in_progress"
    assert stages["scope"]["hasContent"] is True
    assert "kano_not_ready" in {c["code"] for c in stages["scope"]["failedChecks"]}

    # No leaf feature: an empty leaf set must never be treated as all scope complete.
    async with progress_db() as session:
        feature = (await session.execute(select(FeatureModel).where(FeatureModel.project_id == project_id))).scalars().first()
        scope = (await session.execute(select(ScopeModel).where(ScopeModel.feature_id == feature.id))).scalar_one()
        await session.delete(scope)
        await session.delete(feature)
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.kano_status = "generated"
        await session.commit()
    data, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "in_progress"
    assert stages["scope"]["contentComplete"] is False
    assert stages["scope"]["transitionAvailable"] is False
    assert "missing_leaf_features" in {c["code"] for c in stages["scope"]["failedChecks"]}


@pytest.mark.asyncio
async def test_locked_content_and_preview_gate_are_independent(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    await _add_what_complete(progress_db, project_id, workspace_id)

    # Locked HOW may contain a real rule without being formally started/unlocked.
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = ""
        session.add(DomainRuleModel(
            project_id=project_id, workspace_id=workspace_id,
            title="Locked rule", statement="Rule written before unlock.",
            confirmation_status="needs_confirmation",
        ))
        await session.commit()
    data, stages = _stages(client, public_id)
    assert stages["how"]["unlocked"] is False
    assert stages["how"]["statusCode"] == "locked"
    assert stages["how"]["hasContent"] is True
    assert stages["how"]["contentComplete"] is False

    # Complete the HOW stage-progress checks (flow with a step and a defined object), but do not add a rule:
    # stage content_complete is true, while the existing preview gate still independently requires a rule.
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = "what"
        rules = (await session.execute(
            select(DomainRuleModel).where(DomainRuleModel.project_id == project_id)
        )).scalars().all()
        for rule in rules:
            await session.delete(rule)
        business_object = BusinessObjectModel(
            project_id=project_id, workspace_id=workspace_id, name="Reservation", description=""
        )
        session.add(business_object)
        await session.flush()
        session.add(BusinessObjectAttributeModel(
            workspace_id=workspace_id, business_object_id=business_object.id,
            name="id", description="", data_type="string",
        ))
        flow = FlowModel(project_id=project_id, workspace_id=workspace_id, name="Flow", description="")
        session.add(flow)
        await session.flush()
        session.add(FlowStepModel(
            flow_id=flow.id, workspace_id=workspace_id, position=1,
            name="Step", description="", step_type="systemAction",
        ))
        await session.commit()
    data, stages = _stages(client, public_id)
    assert stages["how"]["contentComplete"] is True
    assert stages["how"]["statusCode"] in ("blocked", "ready_to_advance")
    assert data["previewReady"] is False
    assert "how" in data["previewUnreadyStages"]

    from backend.core.stage_gates.stage_gate_evaluator import StageGateEvaluator
    async with progress_db() as session:
        session.add(DomainRuleModel(
            project_id=project_id, workspace_id=workspace_id,
            title="Rule required by preview gate", statement="Existing gate requirement.",
            confirmation_status="needs_confirmation",
        ))
        await session.commit()
    data, _ = _stages(client, public_id)
    async with progress_db() as session:
        gates = await StageGateEvaluator().evaluate_gates(project_id, session, workspace_id=workspace_id)
    assert data["previewReady"] == (all(gates.values()))
    assert data["previewUnreadyStages"] == [stage for stage in ("what", "how", "scope") if not gates[stage]]


@pytest.mark.asyncio
async def test_scope_candidate_apply_marks_kano_but_does_not_formally_advance(progress_db):
    from backend.api.modules.requirements_core.scope.application.choice_adapter import (
        ScopeGenerationChoiceAdapter,
    )

    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        ws.unlocked_stages = "what,how"
        feature = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Scope feature", description="")
        session.add(feature)
        await session.commit()
        feature_id = feature.id

    async with progress_db() as session:
        await ScopeGenerationChoiceAdapter().apply_candidate(
            {
                "project_id": project_id,
                "scopes": [{
                    "feature_id": feature_id,
                    "scope_status": "current",
                    "reason": "Adopted candidate scope",
                    "positive_summary": "",
                    "negative_summary": "",
                    "kano_category": "O",
                    "kano_category_name": "One-dimensional",
                }],
            },
            session,
            workspace_id=workspace_id,
        )
        await session.commit()

    async with progress_db() as session:
        ws = await session.get(BranchWorkspaceModel, workspace_id)
        assert ws.kano_status == "generated"
        assert ws.unlocked_stages == "what,how"
        scope = (await session.execute(
            select(ScopeModel).where(ScopeModel.feature_id == feature_id)
        )).scalar_one()
        assert scope.status == "current"
    _, stages = _stages(client, public_id)
    assert stages["scope"]["statusCode"] == "ready_to_advance"
    assert stages["scope"]["hasContent"] is True
    assert stages["scope"]["unlocked"] is True
    assert stages["scope"]["transitionAvailable"] is True


@pytest.mark.asyncio
async def test_stage_activity_is_workspace_scoped_on_branches(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, main_workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        project = await session.get(ProjectModel, project_id)
        branch = RequirementBranchModel(
            project_id=project_id,
            name="feature/stage-activity",
            responsible_user_id=project.owner_user_id,
            created_by_user_id=project.owner_user_id,
        )
        session.add(branch)
        await session.flush()
        workspace = BranchWorkspaceModel(
            project_id=project_id,
            branch_id=branch.id,
            unlocked_stages="what",
            model_revision=1,
        )
        session.add(workspace)
        await session.flush()
        session.add(DomainRuleModel(
            project_id=project_id,
            workspace_id=workspace.id,
            title="Branch-only rule",
            statement="Exists only on the feature branch.",
            confirmation_status="needs_confirmation",
        ))
        await session.commit()
        branch_public_id = branch.public_id
        branch_workspace_id = workspace.id
    assert branch_workspace_id != main_workspace_id

    main_response = client.get(f"/api/projects/{public_id}/stage-progress")
    branch_response = client.get(f"/api/projects/{public_id}/stage-progress?branch={branch_public_id}")
    assert main_response.status_code == 200, main_response.text
    assert branch_response.status_code == 200, branch_response.text
    main_how = next(s for s in main_response.json()["stages"] if s["stage"] == "how")
    branch_how = next(s for s in branch_response.json()["stages"] if s["stage"] == "how")
    assert main_how["hasContent"] is False
    assert main_how["statusCode"] == "locked"
    assert branch_how["hasContent"] is True
    assert branch_how["statusCode"] == "in_progress"


@pytest.mark.asyncio
async def test_what_activity_handles_multiple_top_level_and_nested_features(progress_db):
    client, public_id = _client_and_project(progress_db)
    project_id, workspace_id = await _ids(progress_db, public_id)
    async with progress_db() as session:
        actor = ActorModel(project_id=project_id, workspace_id=workspace_id, name="Student", description="")
        top_a = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Top A", description="")
        top_b = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Top B", description="")
        child = FeatureModel(project_id=project_id, workspace_id=workspace_id, name="Child of A", description="")
        session.add_all([actor, top_a, top_b, child])
        await session.flush()
        session.add(FeatureRelationModel(
            workspace_id=workspace_id, parent_feature_id=top_a.id,
            child_feature_id=child.id, position=1,
        ))
        for feature in (top_b, child):
            await session.execute(feature_actor_table.insert().values(feature_id=feature.id, actor_id=actor.id))
            scenario = ScenarioModel(
                project_id=project_id, workspace_id=workspace_id, feature_id=feature.id,
                actor_id=actor.id, name=f"Scenario {feature.name}", content="Given/When/Then",
            )
            session.add(scenario)
            await session.flush()
            session.add(ScenarioAcceptanceCriterionModel(
                scenario_id=scenario.id, workspace_id=workspace_id, position=1,
                content="Given a valid input, When processed, Then it succeeds.",
            ))
        await session.commit()
    _, stages = _stages(client, public_id)
    what = stages["what"]
    assert what["hasContent"] is True
    assert what["contentComplete"] is True
    assert what["statusCode"] == "ready_to_advance"
    assert what["failedChecks"] == []
