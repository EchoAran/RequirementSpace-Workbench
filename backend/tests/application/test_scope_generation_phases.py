"""Scope 生成三阶段边界与真实生成核心回归。"""

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.api.modules.requirements_core.public import (
    ScopeGenerationInput,
    ScopeGenerationService,
)
from backend.application.executor import ApplicationExecutor
from backend.application.operations import (
    WRITE_BASIS_INITIALIZATION,
    system_operation,
)
from backend.database.model import (
    Base,
    BranchWorkspaceModel,
    FeatureModel,
    GenerativeDraftModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.integration.skill_backed_services.scope_generation_service import (
    SkillBackedScopeGenerationService,
)


class _FakeScopesGenerator:
    def __init__(self, session, observed, raw=None, error=None):
        self._session = session
        self._observed = observed
        self._raw = raw or {
            "scopes": [
                {"feature_id": 1, "scope_status": "current", "reason": "in scope"}
            ]
        }
        self._error = error

    async def generate(self, generator_input):
        self._observed["in_transaction"] = self._session.in_transaction()
        self._observed["input"] = generator_input
        if self._error is not None:
            raise self._error
        return self._raw


@pytest.fixture
async def scope_environment(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scope.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        session.add(
            ProjectModel(
                id=1,
                public_id="project",
                name="Project",
                description="",
                user_requirements="",
                owner_user_id=1,
            )
        )
        session.add(
            RequirementBranchModel(
                id=1,
                public_id="main",
                project_id=1,
                name="main",
                is_default=True,
                is_protected=False,
                created_by_user_id=1,
            )
        )
        await session.flush()
        session.add(
            BranchWorkspaceModel(
                id=1,
                project_id=1,
                branch_id=1,
                user_requirements="Build a scoped product",
            )
        )
        await session.flush()
        session.add(
            FeatureModel(
                id=1,
                project_id=1,
                workspace_id=1,
                name="Feature A",
                description="",
                confirmation_status="ai_assumption",
            )
        )
        await session.commit()

    yield session_factory, engine, session

    await engine.dispose()


@pytest.mark.asyncio
async def test_create_draft_generates_without_transaction_and_commits_result(scope_environment):
    session_factory, _engine, session = scope_environment
    observed = {}
    service = ScopeGenerationService()
    service._scopes_generator = _FakeScopesGenerator(session, observed)

    commits = []
    def _count_commit(_session):
        commits.append(1)
    event.listen(Session, "after_commit", _count_commit)
    try:
        system_operation(
            session,
            operation_id="test.scope.setup",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        executor = ApplicationExecutor(session)
        result = await executor.execute(
            lambda: service.create_draft(
                project_id=1,
                owner_user_id=1,
                session=session,
                workspace_id=1,
                commit_stage=executor.commit_stage,
            )
        )
    finally:
        event.remove(Session, "after_commit", _count_commit)

    assert observed["in_transaction"] is False
    assert len(commits) == 2
    assert result["draft_id"]

    async with session_factory() as fresh:
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
        drafts = (await fresh.execute(select(GenerativeDraftModel))).scalars().all()
        assert [draft.draft_id for draft in drafts] == [result["draft_id"]]


@pytest.mark.asyncio
async def test_create_draft_failure_persists_failed_state_only(scope_environment):
    session_factory, _engine, session = scope_environment
    observed = {}
    service = ScopeGenerationService()
    service._scopes_generator = _FakeScopesGenerator(
        session, observed, error=RuntimeError("model unavailable")
    )

    system_operation(
        session,
        operation_id="test.scope.setup",
        write_basis=WRITE_BASIS_INITIALIZATION,
        resource_scope="project=project",
    )
    executor = ApplicationExecutor(session)
    with pytest.raises(RuntimeError):
        await executor.execute(
            lambda: service.create_draft(
                project_id=1,
                owner_user_id=1,
                session=session,
                workspace_id=1,
                commit_stage=executor.commit_stage,
            )
        )

    assert observed["in_transaction"] is False
    async with session_factory() as fresh:
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "failed"
        drafts = (await fresh.execute(select(GenerativeDraftModel))).scalars().all()
        assert drafts == []


@pytest.mark.asyncio
async def test_regenerate_draft_uses_three_phases(scope_environment):
    session_factory, _engine, session = scope_environment
    await GenerativeDraftStore.save_draft(
        project_id=1,
        draft_id="draft-1",
        draft_type="scope",
        payload={"project_id": 1, "workspace_id": 1, "scopes": []},
        owner_user_id=1,
        session=session,
    )
    await session.commit()

    observed = {}
    service = ScopeGenerationService()
    service._scopes_generator = _FakeScopesGenerator(session, observed)

    system_operation(
        session,
        operation_id="test.scope.setup",
        write_basis=WRITE_BASIS_INITIALIZATION,
        resource_scope="project=project",
    )
    executor = ApplicationExecutor(session)
    result = await executor.execute(
        lambda: service.regenerate_draft(
            "draft-1",
            1,
            "more detail",
            session,
            commit_stage=executor.commit_stage,
        )
    )

    assert observed["in_transaction"] is False
    assert result["draft_id"] == "draft-1"

    async with session_factory() as fresh:
        project = await fresh.get(ProjectModel, 1)
        assert project.kano_status == "missing"
        draft = (
            await fresh.execute(
                select(GenerativeDraftModel).where(
                    GenerativeDraftModel.draft_id == "draft-1"
                )
            )
        ).scalar_one()
        assert draft.payload["scopes"][0]["reason"] == "in scope"


@pytest.mark.asyncio
async def test_regenerate_failure_keeps_existing_draft_and_marks_failed(scope_environment):
    session_factory, _engine, session = scope_environment
    await GenerativeDraftStore.save_draft(
        project_id=1,
        draft_id="draft-fail",
        draft_type="scope",
        payload={"project_id": 1, "workspace_id": 1, "scopes": [{"feature_id": 1, "reason": "old"}]},
        owner_user_id=1,
        session=session,
    )
    await session.commit()

    observed = {}
    service = ScopeGenerationService()
    service._scopes_generator = _FakeScopesGenerator(
        session, observed, error=RuntimeError("model unavailable")
    )

    system_operation(
        session,
        operation_id="test.scope.setup",
        write_basis=WRITE_BASIS_INITIALIZATION,
        resource_scope="project=project",
    )
    executor = ApplicationExecutor(session)
    with pytest.raises(RuntimeError):
        await executor.execute(
            lambda: service.regenerate_draft(
                "draft-fail",
                1,
                None,
                session,
                commit_stage=executor.commit_stage,
            )
        )

    async with session_factory() as fresh:
        project = await fresh.get(ProjectModel, 1)
        assert project.kano_status == "failed"
        draft = (
            await fresh.execute(
                select(GenerativeDraftModel).where(
                    GenerativeDraftModel.draft_id == "draft-fail"
                )
            )
        ).scalar_one()
        assert draft.payload["scopes"][0]["reason"] == "old"


@pytest.mark.asyncio
async def test_skill_backed_service_reuses_same_core_without_transaction(scope_environment):
    session_factory, _engine, session = scope_environment
    service = SkillBackedScopeGenerationService()
    observed = {}

    def fake_analyze(requirement_text, feature_tree):
        observed["in_transaction"] = session.in_transaction()
        observed["requirement_text"] = requirement_text
        return {
            "participant_count": 5,
            "results": [
                {
                    "feature": "Feature A",
                    "kano_category": "O",
                    "kano_category_name": "Performance",
                    "better_worse": {"Better": 0.8, "Worse": -0.7},
                    "reason_summary": {"functional_viewpoint": "it helps"},
                    "satisfaction_distribution": {"functional": {}, "dysfunctional": {}},
                }
            ],
        }

    service._kano_skill.analyze = fake_analyze

    system_operation(
        session,
        operation_id="test.scope.setup",
        write_basis=WRITE_BASIS_INITIALIZATION,
        resource_scope="project=project",
    )
    executor = ApplicationExecutor(session)
    result = await executor.execute(
        lambda: service.create_draft(
            project_id=1,
            owner_user_id=1,
            session=session,
            workspace_id=1,
            commit_stage=executor.commit_stage,
        )
    )

    assert observed["in_transaction"] is False
    assert observed["requirement_text"] == "Build a scoped product"
    assert result["scopes"][0]["feature_id"] == 1

    async with session_factory() as fresh:
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
        drafts = (await fresh.execute(select(GenerativeDraftModel))).scalars().all()
        assert len(drafts) == 1


@pytest.mark.asyncio
async def test_pure_generation_core_has_no_implicit_state(scope_environment):
    session_factory, _engine, session = scope_environment
    service = ScopeGenerationService()
    observed = {}
    service._scopes_generator = _FakeScopesGenerator(session, observed)

    draft_payload, response_payload = await service._generate_preview(
        generation_input=ScopeGenerationInput(
            project_id=1,
            user_requirements="Build a scoped product",
            feature_nodes=[],
            leaf_feature_nodes=[],
        ),
        user_feedback=None,
    )

    assert draft_payload["project_id"] == 1
    assert observed["in_transaction"] is False
    async with session_factory() as fresh:
        assert (await fresh.execute(select(GenerativeDraftModel))).scalars().all() == []
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
