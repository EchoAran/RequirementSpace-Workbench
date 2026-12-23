"""Scope 生成三阶段边界与真实生成核心回归。"""

import asyncio
import json
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.api.modules.requirements_core.public import (
    ScopeGenerationInput,
    ScopeGenerationService,
)
from backend.api.modules.requirements_core.scope.application.choice_adapter import (
    ScopeGenerationChoiceAdapter,
)
from backend.api.modules.requirements_core.scope.application.scope_generation_service import (
    ScopeGenerationRunInvalidated,
)
from backend.api.modules.requirements_core.scope.application.draft_commands import (
    authorize_scope_draft_access,
    confirm_scope_draft,
)
from backend.api.modules.decision_workflow.ports.ports import CandidateContext
from backend.application.errors import ApplicationError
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
    ProjectMemberModel,
    RequirementCommitModel,
    RequirementBranchModel,
    ScopeModel,
    UserModel,
)
from backend.integration.skill_backed_services.scope_generation_service import (
    SkillBackedScopeGenerationService,
)
from backend.mcp.write_adapter import _Replay, _scope_confirm_result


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
                created_by_user_id=1, responsible_user_id=1,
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
        assert workspace.kano_generation_status == "draft_ready"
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
        assert workspace.kano_status == "missing"
        assert workspace.kano_generation_status == "failed"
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
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
        assert workspace.kano_generation_status == "draft_ready"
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
        assert project.kano_status == "missing"
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
        assert workspace.kano_generation_status == "failed"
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


async def _run_scope_service(session_factory, operation):
    session = session_factory()
    try:
        system_operation(
            session,
            operation_id="test.scope.lifecycle",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        executor = ApplicationExecutor(session)
        return await executor.execute(lambda: operation(session, executor))
    finally:
        await session.close()


async def _create_scope_draft(session_factory):
    async def operation(session, executor):
        service = ScopeGenerationService()
        service._scopes_generator = _FakeScopesGenerator(session, {})
        return await service.create_draft(
            project_id=1, owner_user_id=1, session=session,
            workspace_id=1, commit_stage=executor.commit_stage,
        )
    return await _run_scope_service(session_factory, operation)


async def _set_formal_kano(session_factory, status):
    async with session_factory() as session:
        workspace = await session.get(BranchWorkspaceModel, 1)
        workspace.kano_status = status
        await session.commit()


async def _scope_state(session_factory):
    async with session_factory() as session:
        workspace = await session.get(BranchWorkspaceModel, 1)
        drafts = (await session.execute(
            select(GenerativeDraftModel).order_by(GenerativeDraftModel.id.asc())
        )).scalars().all()
        return {
            "formal": workspace.kano_status,
            "generation": workspace.kano_generation_status,
            "run_id": workspace.kano_generation_run_id,
            "draft_id": workspace.kano_generation_draft_id,
            "revision": workspace.model_revision,
            "drafts": {draft.draft_id: draft.payload for draft in drafts},
        }


@pytest.mark.asyncio
async def test_skip_survives_discard_of_older_and_newer_scope_drafts(scope_environment):
    session_factory, _engine, _session = scope_environment
    first = await _create_scope_draft(session_factory)
    await _set_formal_kano(session_factory, "skipped")
    before_discard = await _scope_state(session_factory)
    assert before_discard["formal"] == "skipped"
    assert before_discard["generation"] == "draft_ready"

    async def discard_first(session, _executor):
        return await ScopeGenerationService().discard_draft(
            first["draft_id"], 1, session,
        )
    await _run_scope_service(session_factory, discard_first)
    after_first_discard = await _scope_state(session_factory)
    assert after_first_discard["formal"] == "skipped"
    assert after_first_discard["generation"] is None
    assert after_first_discard["drafts"] == {}

    # A new draft after a formal skip must not clear skipped; discarding it
    # likewise only removes that draft's temporary state.
    second = await _create_scope_draft(session_factory)
    after_second = await _scope_state(session_factory)
    assert after_second["formal"] == "skipped"
    assert after_second["generation"] == "draft_ready"
    async def discard_second(session, _executor):
        return await ScopeGenerationService().discard_draft(
            second["draft_id"], 1, session,
        )
    await _run_scope_service(session_factory, discard_second)
    after_second_discard = await _scope_state(session_factory)
    assert after_second_discard["formal"] == "skipped"
    assert after_second_discard["generation"] is None
    assert after_second_discard["drafts"] == {}

    # Two drafts exist at once: discarding the older one must not clear the
    # newer draft's run state; discarding the newer one leaves formal skipped.
    third = await _create_scope_draft(session_factory)
    fourth = await _create_scope_draft(session_factory)
    assert fourth["draft_id"] != third["draft_id"]
    before_pair_discard = await _scope_state(session_factory)
    assert before_pair_discard["generation"] == "draft_ready"
    assert before_pair_discard["draft_id"] == fourth["draft_id"]
    assert set(before_pair_discard["drafts"]) == {third["draft_id"], fourth["draft_id"]}
    async def discard_older(session, _executor):
        return await ScopeGenerationService().discard_draft(third["draft_id"], 1, session)
    await _run_scope_service(session_factory, discard_older)
    after_older_discard = await _scope_state(session_factory)
    assert after_older_discard["generation"] == "draft_ready"
    assert after_older_discard["draft_id"] == fourth["draft_id"]
    assert set(after_older_discard["drafts"]) == {fourth["draft_id"]}
    assert after_older_discard["formal"] == "skipped"
    async def discard_newer(session, _executor):
        return await ScopeGenerationService().discard_draft(fourth["draft_id"], 1, session)
    await _run_scope_service(session_factory, discard_newer)
    after_newer_discard = await _scope_state(session_factory)
    assert after_newer_discard["formal"] == "skipped"
    assert after_newer_discard["generation"] is None
    assert after_newer_discard["drafts"] == {}


@pytest.mark.asyncio
async def test_regenerate_failure_keeps_formal_generated_decision(scope_environment):
    session_factory, _engine, _session = scope_environment
    created = await _create_scope_draft(session_factory)
    await _set_formal_kano(session_factory, "generated")
    before = await _scope_state(session_factory)

    async def regenerate_fails(session, executor):
        service = ScopeGenerationService()
        service._scopes_generator = _FakeScopesGenerator(
            session, {}, error=RuntimeError("model unavailable")
        )
        return await service.regenerate_draft(
            created["draft_id"], 1, None, session,
            commit_stage=executor.commit_stage,
        )
    with pytest.raises(RuntimeError):
        await _run_scope_service(session_factory, regenerate_fails)
    after = await _scope_state(session_factory)
    assert after["formal"] == "generated"
    assert after["generation"] == "failed"
    assert after["run_id"] is None
    assert after["revision"] == before["revision"]
    assert after["drafts"][created["draft_id"]]["scopes"][0]["reason"] == "in scope"


@pytest.mark.asyncio
async def test_regenerate_publish_recheck_revocation_does_not_save(scope_environment):
    session_factory, _engine, _session = scope_environment
    created = await _create_scope_draft(session_factory)
    await _set_formal_kano(session_factory, "skipped")
    before = await _scope_state(session_factory)

    async def authorize_publish():
        raise ApplicationError("branch_read_only", 403, detail="branch_read_only")

    async def regenerate_revoked(session, executor):
        service = ScopeGenerationService()
        service._scopes_generator = _FakeScopesGenerator(
            session, {},
            raw={"scopes": [{"feature_id": 1, "scope_status": "exclude", "reason": "must not publish"}]},
        )
        return await service.regenerate_draft(
            created["draft_id"], 1, None, session,
            commit_stage=executor.commit_stage,
            authorize_publish=authorize_publish,
        )
    with pytest.raises(ApplicationError):
        await _run_scope_service(session_factory, regenerate_revoked)
    after = await _scope_state(session_factory)
    assert after["formal"] == "skipped"
    assert after["generation"] == "failed"
    assert after["run_id"] is None
    assert after["revision"] == before["revision"]
    assert after["drafts"][created["draft_id"]]["scopes"][0]["reason"] == "in scope"


@pytest.mark.asyncio
async def test_scope_draft_access_uses_actual_principal_and_branch_owner(scope_environment):
    session_factory, _engine, _session = scope_environment
    async with session_factory() as session:
        session.add(UserModel(id=100, email="owner@test.local", password_hash="x"))
        session.add(UserModel(id=101, email="editor@test.local", password_hash="x"))
        session.add(ProjectMemberModel(project_id=1, user_id=100, role="editor", status="active"))
        session.add(ProjectMemberModel(project_id=1, user_id=101, role="editor", status="active"))
        session.add(RequirementBranchModel(
            id=2, public_id="task", project_id=1, name="task",
            is_default=False, is_protected=False,
            created_by_user_id=100, responsible_user_id=100,
        ))
        await session.flush()
        session.add(BranchWorkspaceModel(
            id=2, project_id=1, branch_id=2, user_requirements="task",
        ))
        await session.flush()
        session.add(GenerativeDraftModel(
            owner_user_id=100, project_id=1, draft_id="d-access", draft_type="scope",
            payload={"project_id": 1, "workspace_id": 2, "scopes": []},
        ))
        await session.commit()

    async with session_factory() as session:
        allowed = await authorize_scope_draft_access(
            session, actor_user_id=100, draft_id="d-access",
        )
        assert allowed.actor_user_id == 100
        assert allowed.workspace.id == 2

    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.responsible_user_id = 101
        await session.commit()

    async with session_factory() as session:
        with pytest.raises(ApplicationError) as owner_error:
            await authorize_scope_draft_access(session, actor_user_id=100, draft_id="d-access")
        assert owner_error.value.code == "branch_read_only"
        with pytest.raises(ApplicationError) as non_owner_error:
            await authorize_scope_draft_access(session, actor_user_id=101, draft_id="d-access")
        assert non_owner_error.value.code == "draft_not_owned"

    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.responsible_user_id = 100
        await session.commit()
    async with session_factory() as session:
        with pytest.raises(ApplicationError) as mismatch:
            await authorize_scope_draft_access(
                session, actor_user_id=100, draft_id="d-access",
                requested_branch_ref="main",
            )
        assert mismatch.value.code == "draft_branch_mismatch"


@pytest.mark.asyncio
async def test_confirm_scope_draft_enforces_owner_head_and_branch(scope_environment):
    session_factory, _engine, _session = scope_environment
    async with session_factory() as session:
        session.add(UserModel(id=100, email="confirm-owner@test.local", password_hash="x"))
        session.add(UserModel(id=101, email="confirm-editor@test.local", password_hash="x"))
        session.add(ProjectMemberModel(project_id=1, user_id=100, role="editor", status="active"))
        session.add(ProjectMemberModel(project_id=1, user_id=101, role="editor", status="active"))
        session.add(RequirementCommitModel(
            id=1, project_id=1, public_id="commit-1",
            message="first", state_json="{}", state_hash="hash-1",
        ))
        session.add(RequirementCommitModel(
            id=2, project_id=1, public_id="commit-2",
            message="second", state_json="{}", state_hash="hash-2",
        ))
        await session.flush()
        session.add(RequirementBranchModel(
            id=2, public_id="task-confirm", project_id=1, name="task-confirm",
            is_default=False, is_protected=False,
            created_by_user_id=100, responsible_user_id=100, head_commit_id=1,
        ))
        await session.flush()
        session.add(BranchWorkspaceModel(
            id=2, project_id=1, branch_id=2, user_requirements="task",
        ))
        await session.flush()
        session.add(FeatureModel(
            id=2, project_id=1, workspace_id=2, name="Confirm feature",
            description="", confirmation_status="ai_assumption",
        ))
        session.add(GenerativeDraftModel(
            owner_user_id=100, project_id=1, draft_id="d-confirm", draft_type="scope",
            payload={
                "project_id": 1, "workspace_id": 2,
                "branch_name": "task-confirm", "head_commit_id": 1,
                "scopes": [{
                    "feature_id": 2, "scope_status": "current", "reason": "ok",
                    "positive_summary": None, "negative_summary": None,
                    "positive_picture_base64": None, "negative_picture_base64": None,
                    "kano_category": None, "kano_category_name": None,
                }],
            },
        ))
        await session.commit()

    async def run_confirm(actor_user_id, requested_branch_ref=None):
        async with session_factory() as session:
            system_operation(
                session, operation_id="test.scope.confirm",
                write_basis=WRITE_BASIS_INITIALIZATION,
                resource_scope="project=project",
            )
            executor = ApplicationExecutor(session)
            return await executor.execute(
                lambda: confirm_scope_draft(
                    session,
                    actor_user_id=actor_user_id,
                    draft_id="d-confirm",
                    requested_branch_ref=requested_branch_ref,
                )
            )

    async def state():
        async with session_factory() as session:
            draft = await session.get(GenerativeDraftModel, 1)
            draft_exists = (await session.execute(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "d-confirm"
                )
            )).scalar_one_or_none() is not None
            scope_count = len((await session.execute(
                select(ScopeModel).where(ScopeModel.workspace_id == 2)
            )).scalars().all())
            workspace = await session.get(BranchWorkspaceModel, 2)
            return {
                "draft_exists": draft_exists,
                "scope_count": scope_count,
                "kano_status": workspace.kano_status,
            }

    # Non-owner editor who currently writes the branch cannot adopt.
    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.responsible_user_id = 101
        await session.commit()
    with pytest.raises(ApplicationError) as non_owner:
        await run_confirm(101)
    assert non_owner.value.code == "draft_not_owned"
    assert (await state())["draft_exists"] is True
    assert (await state())["scope_count"] == 0
    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.responsible_user_id = 100
        await session.commit()

    # Wrong requested branch is rejected before any scope write.
    with pytest.raises(ApplicationError) as wrong_branch:
        await run_confirm(100, requested_branch_ref="main")
    assert wrong_branch.value.code == "draft_branch_mismatch"
    assert (await state())["draft_exists"] is True

    # Current revision is not enough when the source branch HEAD advanced.
    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.head_commit_id = 2
        await session.commit()
    with pytest.raises(ApplicationError) as drift:
        await run_confirm(100)
    assert drift.value.code == "branch_drift_detected"
    assert drift.value.status_code == 409
    assert await state() == {"draft_exists": True, "scope_count": 0, "kano_status": "missing"}

    # At the current HEAD, the actual owner succeeds.
    async with session_factory() as session:
        branch = await session.get(RequirementBranchModel, 2)
        branch.head_commit_id = 1
        await session.commit()
    result = await run_confirm(100)
    assert result["scope_count"] == 1
    assert await state() == {"draft_exists": False, "scope_count": 1, "kano_status": "generated"}


def test_scope_confirm_mcp_result_shape_is_stable_first_and_replay():
    first = _scope_confirm_result({
        "project_id": "project-a", "scope_count": 1, "message": "scopes_created",
    })
    replay = _scope_confirm_result(_Replay(json.dumps({
        "projectId": "project-a", "scopeCount": 1, "message": "scopes_created",
    }), 200, 2))
    assert first["replayed"] is False and replay["replayed"] is True
    assert {k: v for k, v in first.items() if k != "replayed"} == {
        "project_id": "project-a", "scope_count": 1, "message": "scopes_created",
    }
    assert {k: v for k, v in replay.items() if k != "replayed"} == {
        k: v for k, v in first.items() if k != "replayed"
    }


class _PausingScopesGenerator:
    def __init__(self, entered, release):
        self._entered = entered
        self._release = release

    async def generate(self, generator_input):
        self._entered.set()
        await self._release.wait()
        return {"scopes": [{"feature_id": 1, "scope_status": "current", "reason": "old callback"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("formal_decision", ["skipped", "generated", "missing"])
async def test_paused_old_generation_cannot_override_new_formal_decision(
    scope_environment, formal_decision,
):
    session_factory, _engine, _session = scope_environment
    entered = asyncio.Event()
    release = asyncio.Event()
    before = await _scope_state(session_factory)

    async def run_generation():
        session = session_factory()
        try:
            system_operation(
                session, operation_id="test.scope.paused",
                write_basis=WRITE_BASIS_INITIALIZATION,
                resource_scope="project=project",
            )
            executor = ApplicationExecutor(session)
            service = ScopeGenerationService()
            service._scopes_generator = _PausingScopesGenerator(entered, release)
            return await executor.execute(
                lambda: service.create_draft(
                    project_id=1, owner_user_id=1, session=session,
                    workspace_id=1, commit_stage=executor.commit_stage,
                )
            )
        finally:
            await session.close()

    task = asyncio.create_task(run_generation())
    await asyncio.wait_for(entered.wait(), timeout=5)
    # The short transaction persisted generating and released the model call.
    during = await _scope_state(session_factory)
    assert during["formal"] == "missing"
    assert during["generation"] == "generating"
    assert during["run_id"] is not None
    await _set_formal_kano(session_factory, formal_decision)
    release.set()
    result = await asyncio.wait_for(task, timeout=5)
    after = await _scope_state(session_factory)
    assert after["formal"] == formal_decision
    assert after["generation"] == "draft_ready"
    assert after["run_id"] is None
    assert after["revision"] == before["revision"]
    assert after["draft_id"] == result["draft_id"]
    assert after["drafts"][result["draft_id"]]["scopes"][0]["reason"] == "old callback"


@pytest.mark.asyncio
async def test_scope_choice_adapter_materializes_input_for_real_core(scope_environment):
    session_factory, _engine, session = scope_environment
    service = ScopeGenerationService()
    observed = {}
    service._scopes_generator = _FakeScopesGenerator(session, observed)
    adapter = ScopeGenerationChoiceAdapter()
    adapter._service = service
    context = CandidateContext(
        index=0,
        strategy="balanced",
        strategy_label="均衡版",
        project_id=1,
        workspace_id=1,
        session=session,
    )
    candidate = await adapter.generate_candidate(context)
    assert candidate.draft_type == "scope"
    assert candidate.apply_mode == "draft_payload"
    assert candidate.payload["project_id"] == 1
    assert candidate.payload["scopes"][0]["feature_id"] == 1
    assert observed["in_transaction"] is False
    async with session_factory() as fresh:
        workspace = await fresh.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "missing"
        assert (await fresh.execute(select(GenerativeDraftModel))).scalars().all() == []


@pytest.mark.asyncio
async def test_regenerate_invalidated_after_discard_does_not_resurrect(scope_environment):
    session_factory, _engine, _session = scope_environment
    created = await _create_scope_draft(session_factory)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def run_regenerate():
        session = session_factory()
        try:
            system_operation(
                session, operation_id="test.scope.regen.discard",
                write_basis=WRITE_BASIS_INITIALIZATION,
                resource_scope="project=project",
            )
            executor = ApplicationExecutor(session)
            service = ScopeGenerationService()
            service._scopes_generator = _PausingScopesGenerator(entered, release)
            return await executor.execute(
                lambda: service.regenerate_draft(
                    created["draft_id"], 1, "regen", session,
                    commit_stage=executor.commit_stage,
                )
            )
        finally:
            await session.close()

    task = asyncio.create_task(run_regenerate())
    await asyncio.wait_for(entered.wait(), timeout=5)
    async def discard(session, _executor):
        return await ScopeGenerationService().discard_draft(
            created["draft_id"], 1, session,
        )
    await _run_scope_service(session_factory, discard)
    release.set()
    with pytest.raises(ScopeGenerationRunInvalidated):
        await asyncio.wait_for(task, timeout=5)
    after = await _scope_state(session_factory)
    assert created["draft_id"] not in after["drafts"]
    assert after["formal"] == "missing"
    assert after["generation"] is None


@pytest.mark.asyncio
async def test_recover_interrupted_kano_generation_idempotent(scope_environment):
    from backend.application.job_recovery import recover_interrupted_jobs
    from backend.database.model import GenerativeDraftModel

    session_factory, _engine, _session = scope_environment
    async with session_factory() as session:
        workspace = await session.get(BranchWorkspaceModel, 1)
        workspace.kano_status = "skipped"
        workspace.kano_generation_status = "generating"
        workspace.kano_generation_run_id = "legacy-run-id"
        workspace.kano_generation_draft_id = "legacy-draft"
        session.add(GenerativeDraftModel(
            owner_user_id=1, project_id=1, draft_id="legacy-draft",
            draft_type="scope", payload={"project_id": 1, "scopes": []},
            resolution_payload={"_scope_generation_run_id": "legacy-run-id"},
        ))
        await session.commit()
        before = (
            workspace.model_revision,
            workspace.activity_sequence,
        )
    first = await recover_interrupted_jobs(session_factory)
    second = await recover_interrupted_jobs(session_factory)
    assert first["kano_generation"] == 1
    assert second["kano_generation"] == 0
    async with session_factory() as session:
        workspace = await session.get(BranchWorkspaceModel, 1)
        assert workspace.kano_status == "skipped"
        assert workspace.kano_generation_status == "failed"
        assert workspace.kano_generation_run_id is None
        assert (workspace.model_revision, workspace.activity_sequence) == before
        draft = (await session.execute(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == "legacy-draft"
            )
        )).scalar_one()
        assert draft.resolution_payload is None
        assert draft.payload == {"project_id": 1, "scopes": []}
