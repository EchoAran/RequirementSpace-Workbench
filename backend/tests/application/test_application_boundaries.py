import ast
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.actor_context import get_actor_context
from backend.api.dependencies.auth import get_current_user
from backend.api.modules.decision_workflow.choice_group.routes import (
    router as choice_router,
)
from backend.api.modules.decision_workflow.public import (
    AcceptChoiceRequest,
    ChoiceCommands,
    DiscardChoiceGroupRequest,
    RejectChoiceRequest,
)
from backend.api.modules.project_lifecycle.public import (
    AddProjectMemberCommand,
    ProjectMemberCommands,
    UpdateProjectMemberCommand,
)
from backend.api.modules.project_lifecycle.routes import members as member_routes
from backend.api.modules.requirements_core.node_status.routes import (
    router as node_status_router,
)
from backend.api.modules.requirements_core.public import (
    NodeStatusCommands,
    UpdateNodeStatusCommand,
)
from backend.application.context import Principal
from backend.application.errors import ApplicationError
from backend.application.executor import ApplicationExecutor
from backend.application.operations import (
    WRITE_BASIS_INITIALIZATION,
    system_operation,
)
from backend.core.actor_context import ActorContext
from backend.database.database import get_session
from backend.database.model import (
    AuditLogModel,
    Base,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    FeatureModel,
    ProjectMemberModel,
    ProjectMemberRole,
    ProjectMemberStatus,
    ProjectModel,
    RequirementBranchModel,
    UserLLMConfigModel,
    UserModel,
)
from backend.core.security.encryption import encrypt_llm_api_key


@pytest.fixture
async def member_environment():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        # 夹具以明确的初始化依据写入；公开命令本身要求已登记的操作上下文。
        system_operation(
            session,
            operation_id="test.boundary.setup",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        session.add_all([
            UserModel(id=2, email="direct@example.com", password_hash="locked"),
            UserModel(id=3, email="http@example.com", password_hash="locked"),
            UserModel(id=4, email="rollback@example.com", password_hash="locked"),
            UserModel(id=5, email="viewer@example.com", password_hash="locked"),
            UserModel(id=6, email="disabled@example.com", password_hash="locked", is_active=False),
            UserModel(id=7, email="outsider@example.com", password_hash="locked"),
        ])
        session.add(ProjectModel(
            id=1,
            public_id="project",
            name="Project",
            description="",
            user_requirements="",
            owner_user_id=1,
        ))
        session.add_all([
            # owner 成员由建项用例显式创建；这里补 owner 行，避免依赖 ORM 插入监听。
            ProjectMemberModel(project_id=1, user_id=1, role=ProjectMemberRole.OWNER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=1, user_id=5, role=ProjectMemberRole.VIEWER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=1, user_id=6, role=ProjectMemberRole.VIEWER.value, status=ProjectMemberStatus.ACTIVE.value),
        ])
        await session.commit()

        commands = ProjectMemberCommands()
        actor = ActorContext.user(1)

        app = FastAPI()

        @app.exception_handler(ApplicationError)
        async def _application_error_handler(request, exc):
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        app.include_router(member_routes.router)
        app.dependency_overrides[member_routes.get_session] = lambda: session
        app.dependency_overrides[member_routes.get_actor_context] = lambda: actor

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield SimpleNamespace(
                client=client,
                app=app,
                session=session,
                session_factory=session_factory,
                commands=commands,
                actor=actor,
            )

    await engine.dispose()


async def _count_members(session_factory, email: str) -> int:
    async with session_factory() as verifier:
        result = await verifier.execute(
            select(func.count(ProjectMemberModel.id))
            .join(UserModel, UserModel.id == ProjectMemberModel.user_id)
            .where(UserModel.email == email)
        )
        return result.scalar_one()


@pytest.mark.asyncio
async def test_direct_command_and_http_route_share_member_contract(member_environment):
    env = member_environment

    direct_member = await ApplicationExecutor(env.session).execute(
        lambda: env.commands.add_member(
            env.session,
            Principal(user_id=1),
            AddProjectMemberCommand(
                project_public_id="project",
                email="direct@example.com",
                role="viewer",
            ),
        )
    )

    response = await env.client.post(
        "/api/projects/project/members",
        json={"email": "http@example.com", "role": "editor"},
    )

    assert response.status_code == 200, response.text
    http_member = response.json()
    assert direct_member.user_id == 2
    assert direct_member.role == "viewer"
    assert http_member["email"] == "http@example.com"
    assert http_member["role"] == "editor"
    assert direct_member.status == http_member["status"] == "active"
    assert await _count_members(env.session_factory, "direct@example.com") == 1
    assert await _count_members(env.session_factory, "http@example.com") == 1


@pytest.mark.asyncio
async def test_direct_command_and_http_route_share_error_contract(member_environment):
    env = member_environment

    with pytest.raises(ApplicationError) as invalid_role:
        await ApplicationExecutor(env.session).execute(
            lambda: env.commands.add_member(
                env.session,
                Principal(user_id=1),
                AddProjectMemberCommand(
                    project_public_id="project",
                    email="direct@example.com",
                    role="invalid",
                ),
            )
        )
    assert invalid_role.value.code == "invalid_role"
    assert invalid_role.value.status_code == 400

    http_invalid_role = await env.client.post(
        "/api/projects/project/members",
        json={"email": "http@example.com", "role": "invalid"},
    )
    assert http_invalid_role.status_code == 400
    assert http_invalid_role.json() == {"detail": invalid_role.value.detail}

    with pytest.raises(ApplicationError) as missing_user:
        await ApplicationExecutor(env.session).execute(
            lambda: env.commands.add_member(
                env.session,
                Principal(user_id=1),
                AddProjectMemberCommand(
                    project_public_id="project",
                    email="missing@example.com",
                    role="viewer",
                ),
            )
        )
    assert missing_user.value.code == "user_not_found"
    assert missing_user.value.status_code == 404

    http_missing_user = await env.client.post(
        "/api/projects/project/members",
        json={"email": "missing@example.com", "role": "viewer"},
    )
    assert http_missing_user.status_code == 404
    assert http_missing_user.json() == {"detail": missing_user.value.detail}


@pytest.mark.asyncio
async def test_viewer_is_denied_by_shared_entry_and_http(member_environment):
    env = member_environment

    with pytest.raises(ApplicationError) as direct_denied:
        await ApplicationExecutor(env.session).execute(
            lambda: env.commands.add_member(
                env.session,
                Principal(user_id=5),
                AddProjectMemberCommand(
                    project_public_id="project",
                    email="direct@example.com",
                    role="owner",
                ),
            )
        )
    assert direct_denied.value.status_code == 403
    assert direct_denied.value.code == "insufficient_project_role"

    env.app.dependency_overrides[member_routes.get_actor_context] = lambda: ActorContext.user(5)
    response = await env.client.post(
        "/api/projects/project/members",
        json={"email": "http@example.com", "role": "owner"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": direct_denied.value.detail}
    assert await _count_members(env.session_factory, "direct@example.com") == 0
    assert await _count_members(env.session_factory, "http@example.com") == 0


@pytest.mark.asyncio
async def test_disabled_and_outsider_principals_are_denied(member_environment):
    env = member_environment

    with pytest.raises(ApplicationError) as disabled:
        await ApplicationExecutor(env.session).execute(
            lambda: env.commands.add_member(
                env.session,
                Principal(user_id=6),
                AddProjectMemberCommand("project", "direct@example.com", "viewer"),
            )
        )
    assert disabled.value.status_code == 401
    assert disabled.value.code == "account_disabled"

    with pytest.raises(ApplicationError) as outsider:
        await ApplicationExecutor(env.session).execute(
            lambda: env.commands.add_member(
                env.session,
                Principal(user_id=7),
                AddProjectMemberCommand("project", "direct@example.com", "viewer"),
            )
        )
    assert outsider.value.status_code == 404
    assert outsider.value.code == "project_not_found"


@pytest.mark.asyncio
async def test_failed_command_rolls_back_all_writes(member_environment):
    env = member_environment

    async def add_then_fail():
        await env.commands.add_member(
            env.session,
            Principal(user_id=1),
            AddProjectMemberCommand("project", "rollback@example.com", "viewer"),
        )
        raise ApplicationError("forced_failure", 409)

    with pytest.raises(ApplicationError, match="forced_failure"):
        await ApplicationExecutor(env.session).execute(add_then_fail)

    assert await _count_members(env.session_factory, "rollback@example.com") == 0


@pytest.mark.asyncio
async def test_http_member_command_commits_exactly_once(member_environment):
    env = member_environment
    commits: list[int] = []

    async def session_dependency():
        async with env.session_factory() as request_session:
            request_session.info["count_commit"] = True
            system_operation(
                request_session,
                operation_id="test.boundary.http",
                write_basis=WRITE_BASIS_INITIALIZATION,
                resource_scope="project=project",
            )
            try:
                yield request_session
                if request_session.in_transaction():
                    await request_session.commit()
            except Exception:
                await request_session.rollback()
                raise

    def count_commit(session):
        if session.info.get("count_commit"):
            commits.append(1)

    event.listen(Session, "after_commit", count_commit)
    env.app.dependency_overrides[member_routes.get_session] = session_dependency
    try:
        response = await env.client.post(
            "/api/projects/project/members",
            json={"email": "http@example.com", "role": "editor"},
        )
        assert response.status_code == 200, response.text
        assert len(commits) == 1

        commits.clear()
        failed = await env.client.post(
            "/api/projects/project/members",
            json={"email": "http@example.com", "role": "invalid"},
        )
        assert failed.status_code == 400
        assert commits == []
    finally:
        event.remove(Session, "after_commit", count_commit)
        env.app.dependency_overrides[member_routes.get_session] = lambda: env.session


@pytest.mark.asyncio
async def test_update_member_uses_shared_entry(member_environment):
    env = member_environment

    result = await ApplicationExecutor(env.session).execute(
        lambda: env.commands.update_member(
            env.session,
            Principal(user_id=1),
            UpdateProjectMemberCommand(
                project_public_id="project",
                member_id=2,
                role="reviewer",
                status="active",
            ),
        )
    )

    assert result.role == "reviewer"
    assert result.status == "active"


def test_application_kernel_has_no_http_dependencies():
    kernel_dir = Path(__file__).resolve().parents[2] / "application"
    violations = []

    for file_path in kernel_dir.rglob("*.py"):
        with open(file_path, encoding="utf-8-sig") as handle:
            tree = ast.parse(handle.read(), filename=str(file_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            else:
                continue

            for module in modules:
                if module == "fastapi" or module.startswith("fastapi."):
                    violations.append(f"{file_path.name}:{node.lineno} imports {module}")
                if module == "starlette" or module.startswith("starlette."):
                    violations.append(f"{file_path.name}:{node.lineno} imports {module}")
                if module == "backend.api.dependencies" or module.startswith("backend.api.dependencies."):
                    violations.append(f"{file_path.name}:{node.lineno} imports {module}")

    assert not violations, "Application kernel must stay transport agnostic:\n" + "\n".join(violations)
    assert not issubclass(ApplicationError, HTTPException)


def _register_application_errors(app: FastAPI) -> None:
    @app.exception_handler(ApplicationError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@pytest.fixture
async def command_environment():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        system_operation(
            session,
            operation_id="test.boundary.setup",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        session.add_all([
            UserModel(id=2, email="editor@example.com", password_hash="locked"),
            UserModel(id=5, email="viewer@example.com", password_hash="locked"),
            UserModel(id=6, email="disabled@example.com", password_hash="locked", is_active=False),
            UserModel(id=7, email="outsider@example.com", password_hash="locked"),
            UserLLMConfigModel(
                user_id=1,
                api_url="http://localhost:8000",
                encrypted_api_key=encrypt_llm_api_key("sk-testkey1234567890"),
                api_key_last4="890",
                model_name="gpt-4o",
            ),
        ])
        session.add_all([
            ProjectModel(id=1, public_id="project", name="Project", description="", user_requirements="", owner_user_id=1),
            ProjectModel(id=2, public_id="other", name="Other", description="", user_requirements="", owner_user_id=1),
            ProjectModel(id=3, public_id="unconfigured", name="Unconfigured", description="", user_requirements="", owner_user_id=2),
        ])
        await session.flush()
        session.add_all([
            RequirementBranchModel(id=1, public_id="main", project_id=1, name="main", is_default=True, is_protected=True, created_by_user_id=1, responsible_user_id=1),
            RequirementBranchModel(id=2, public_id="feature", project_id=1, name="feature", is_protected=False, created_by_user_id=1, responsible_user_id=1),
            RequirementBranchModel(id=3, public_id="side", project_id=1, name="side", is_protected=False, created_by_user_id=1, responsible_user_id=1),
            RequirementBranchModel(id=4, public_id="other-main", project_id=2, name="main", is_default=True, is_protected=True, created_by_user_id=1, responsible_user_id=1),
            RequirementBranchModel(id=7, public_id="unconfigured", project_id=3, name="work", is_protected=False, created_by_user_id=2, responsible_user_id=2),
            RequirementBranchModel(id=8, public_id="unconfigured-side", project_id=3, name="side", is_protected=False, created_by_user_id=2, responsible_user_id=2),
            BranchWorkspaceModel(id=1, project_id=1, branch_id=1),
            BranchWorkspaceModel(id=2, project_id=1, branch_id=2),
            BranchWorkspaceModel(id=3, project_id=1, branch_id=3),
            BranchWorkspaceModel(id=4, project_id=2, branch_id=4),
            BranchWorkspaceModel(id=7, project_id=3, branch_id=7),
            BranchWorkspaceModel(id=8, project_id=3, branch_id=8),
        ])
        await session.flush()
        session.add_all([
            # owner 成员由建项用例显式创建；这里补齐两个项目的 owner 行。
            ProjectMemberModel(project_id=1, user_id=1, role=ProjectMemberRole.OWNER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=2, user_id=1, role=ProjectMemberRole.OWNER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=3, user_id=2, role=ProjectMemberRole.OWNER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=1, user_id=2, role=ProjectMemberRole.EDITOR.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=1, user_id=5, role=ProjectMemberRole.VIEWER.value, status=ProjectMemberStatus.ACTIVE.value),
            ProjectMemberModel(project_id=1, user_id=6, role=ProjectMemberRole.VIEWER.value, status=ProjectMemberStatus.ACTIVE.value),
            FeatureModel(id=1, project_id=1, workspace_id=1, name="main-feature", description="", confirmation_status="ai_assumption"),
            FeatureModel(id=2, project_id=1, workspace_id=2, name="feature-feature", description="", confirmation_status="ai_assumption"),
            FeatureModel(id=3, project_id=2, workspace_id=4, name="other-feature", description="", confirmation_status="ai_assumption"),
            ChoiceGroupModel(id=1, project_id=1, workspace_id=2, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=2, project_id=1, workspace_id=2, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=3, project_id=1, workspace_id=3, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=4, project_id=2, workspace_id=4, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=5, project_id=1, workspace_id=2, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=6, project_id=1, workspace_id=3, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceGroupModel(id=9, project_id=3, workspace_id=7, status="open", selection_mode="single", source_type="issue_repair"),
            ChoiceModel(id=1, choice_group_id=1, title="patch", rationale="", status="candidate", patch={"addNodes": [{"kind": "actor", "temp_id": "a1", "name": "Actor"}]}, apply_mode="patch"),
            ChoiceModel(id=2, choice_group_id=1, title="sibling", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=3, choice_group_id=2, title="second", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=4, choice_group_id=3, title="cross-workspace", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=5, choice_group_id=4, title="cross-project", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=6, choice_group_id=5, title="reject", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=7, choice_group_id=6, title="discard", rationale="", status="candidate", patch={}, apply_mode="patch"),
            ChoiceModel(id=10, choice_group_id=9, title="unconfigured", rationale="", status="candidate", patch={}, apply_mode="patch"),
        ])
        await session.commit()

        current = {"user": SimpleNamespace(id=1, preferred_locale="zh-CN"), "user_id": 1}
        async def login(user_id: int) -> None:
            current["user_id"] = user_id
            current["user"] = SimpleNamespace(id=user_id, preferred_locale="zh-CN")

        app = FastAPI()
        _register_application_errors(app)
        app.include_router(node_status_router)
        app.include_router(choice_router)
        app.dependency_overrides[get_current_user] = lambda: current["user"]
        app.dependency_overrides[get_actor_context] = lambda: ActorContext.user(current["user_id"])
        app.dependency_overrides[get_session] = lambda: session

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield SimpleNamespace(
                app=app,
                client=client,
                session=session,
                session_factory=session_factory,
                current=current,
                login=login,
                node_commands=NodeStatusCommands(),
                choice_commands=ChoiceCommands(),
            )

    await engine.dispose()


@pytest.mark.asyncio
async def test_node_status_entry_and_http_share_authorization(command_environment):
    env = command_environment

    result = await ApplicationExecutor(env.session).execute(
        lambda: env.node_commands.update_status(
            env.session,
            Principal(user_id=1),
            "project",
            "feature",
            UpdateNodeStatusCommand(node_kind="feature", node_id=2, confirmation_status="confirmed"),
        )
    )
    assert result.confirmation_status == "confirmed"

    await env.login(1)
    response = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "feature"},
        json={"node_kind": "feature", "node_id": 2, "confirmation_status": "confirmed"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "success": True,
        "confirmation_status": "confirmed",
        "decision_task_id": None,
        "decision_task_ref": None,
    }

    await env.login(5)
    with pytest.raises(ApplicationError) as direct_viewer:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=5),
                "project",
                "feature",
                UpdateNodeStatusCommand(node_kind="feature", node_id=2, confirmation_status="needs_confirmation"),
            )
        )
    assert direct_viewer.value.status_code == 403
    assert direct_viewer.value.code == "insufficient_project_role"

    http_viewer = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "feature"},
        json={"node_kind": "feature", "node_id": 2, "confirmation_status": "needs_confirmation"},
    )
    assert http_viewer.status_code == 403
    assert http_viewer.json() == {"detail": direct_viewer.value.detail}

    await env.login(6)
    with pytest.raises(ApplicationError) as direct_disabled:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=6),
                "project",
                "feature",
                UpdateNodeStatusCommand(node_kind="feature", node_id=2, confirmation_status="confirmed"),
            )
        )
    assert direct_disabled.value.status_code == 401
    assert direct_disabled.value.code == "account_disabled"
    http_disabled = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "feature"},
        json={"node_kind": "feature", "node_id": 2, "confirmation_status": "confirmed"},
    )
    assert http_disabled.status_code == 401

    await env.login(7)
    with pytest.raises(ApplicationError) as direct_outsider:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=7),
                "project",
                "feature",
                UpdateNodeStatusCommand(node_kind="feature", node_id=2, confirmation_status="confirmed"),
            )
        )
    assert direct_outsider.value.status_code == 404
    http_outsider = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "feature"},
        json={"node_kind": "feature", "node_id": 2, "confirmation_status": "confirmed"},
    )
    assert http_outsider.status_code == 404

    await env.login(1)
    with pytest.raises(ApplicationError) as direct_protected:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=1),
                "project",
                "main",
                UpdateNodeStatusCommand(node_kind="feature", node_id=1, confirmation_status="confirmed"),
            )
        )
    assert direct_protected.value.status_code == 403
    assert direct_protected.value.code == "branch_read_only"
    http_protected = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "main"},
        json={"node_kind": "feature", "node_id": 1, "confirmation_status": "confirmed"},
    )
    assert http_protected.status_code == 403
    assert http_protected.json() == {"detail": direct_protected.value.detail}

    with pytest.raises(ApplicationError) as direct_cross_workspace:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=1),
                "project",
                "feature",
                UpdateNodeStatusCommand(node_kind="feature", node_id=3, confirmation_status="confirmed"),
            )
        )
    assert direct_cross_workspace.value.status_code == 404
    assert direct_cross_workspace.value.code == "node_not_found"
    http_cross_workspace = await env.client.patch(
        "/api/projects/project/node-status",
        params={"branch": "feature"},
        json={"node_kind": "feature", "node_id": 3, "confirmation_status": "confirmed"},
    )
    assert http_cross_workspace.status_code == 404
    assert http_cross_workspace.json() == {"detail": direct_cross_workspace.value.detail}

    with pytest.raises(ApplicationError) as invalid_status:
        await ApplicationExecutor(env.session).execute(
            lambda: env.node_commands.update_status(
                env.session,
                Principal(user_id=1),
                "project",
                "feature",
                UpdateNodeStatusCommand(node_kind="feature", node_id=2, confirmation_status="arbitrary"),
            )
        )
    assert invalid_status.value.status_code == 400
    assert invalid_status.value.code == "invalid_confirmation_status"


@pytest.mark.asyncio
async def test_choice_commands_entry_and_http_share_authorization(command_environment):
    env = command_environment

    await env.login(5)
    with pytest.raises(ApplicationError) as direct_viewer:
        await ApplicationExecutor(env.session).execute(
            lambda: env.choice_commands.accept_choice(
                env.session,
                Principal(user_id=5),
                AcceptChoiceRequest("project", "feature", 3),
            )
        )
    assert direct_viewer.value.status_code == 403
    assert direct_viewer.value.code == "insufficient_project_role"
    http_viewer = await env.client.post(
        "/api/projects/project/choices/3/accept",
        params={"branch": "feature"},
        json={},
    )
    assert http_viewer.status_code == 403
    assert http_viewer.json() == {"detail": direct_viewer.value.detail}

    await env.login(7)
    with pytest.raises(ApplicationError) as direct_outsider:
        await ApplicationExecutor(env.session).execute(
            lambda: env.choice_commands.accept_choice(
                env.session,
                Principal(user_id=7),
                AcceptChoiceRequest("project", "feature", 3),
            )
        )
    assert direct_outsider.value.status_code == 404
    http_outsider = await env.client.post(
        "/api/projects/project/choices/3/accept",
        params={"branch": "feature"},
        json={},
    )
    assert http_outsider.status_code == 404

    await env.login(6)
    with pytest.raises(ApplicationError) as direct_disabled:
        await ApplicationExecutor(env.session).execute(
            lambda: env.choice_commands.accept_choice(
                env.session,
                Principal(user_id=6),
                AcceptChoiceRequest("project", "feature", 3),
            )
        )
    assert direct_disabled.value.status_code == 401
    http_disabled = await env.client.post(
        "/api/projects/project/choices/3/accept",
        params={"branch": "feature"},
        json={},
    )
    assert http_disabled.status_code == 401

    await env.login(1)
    with pytest.raises(ApplicationError) as direct_protected:
        await ApplicationExecutor(env.session).execute(
            lambda: env.choice_commands.accept_choice(
                env.session,
                Principal(user_id=1),
                AcceptChoiceRequest("project", "main", 3),
            )
        )
    assert direct_protected.value.status_code == 403
    assert direct_protected.value.code == "branch_read_only"
    http_protected = await env.client.post(
        "/api/projects/project/choices/3/accept",
        params={"branch": "main"},
        json={},
    )
    assert http_protected.status_code == 403
    assert http_protected.json() == {"detail": direct_protected.value.detail}

    with pytest.raises(ApplicationError) as direct_cross_workspace:
        await ApplicationExecutor(env.session).execute(
            lambda: env.choice_commands.accept_choice(
                env.session,
                Principal(user_id=1),
                AcceptChoiceRequest("project", "feature", 4),
            )
        )
    assert direct_cross_workspace.value.status_code == 404
    assert direct_cross_workspace.value.code == "choice_not_found"
    http_cross_workspace = await env.client.post(
        "/api/projects/project/choices/4/accept",
        params={"branch": "feature"},
        json={},
    )
    assert http_cross_workspace.status_code == 404
    assert http_cross_workspace.json() == {"detail": direct_cross_workspace.value.detail}

    accepted = await ApplicationExecutor(env.session).execute(
        lambda: env.choice_commands.accept_choice(
            env.session,
            Principal(user_id=1),
            AcceptChoiceRequest("project", "feature", 1),
        )
    )
    assert accepted.status == "accepted"
    assert accepted.apply_behavior == "merge"

    http_accepted = await env.client.post(
        "/api/projects/project/choices/3/accept",
        params={"branch": "feature"},
        json={},
    )
    assert http_accepted.status_code == 200, http_accepted.text
    assert http_accepted.json()["choiceId"] == 3
    assert http_accepted.json()["status"] == "accepted"

    rejected = await ApplicationExecutor(env.session).execute(
        lambda: env.choice_commands.reject_choice(
            env.session,
            Principal(user_id=1),
            RejectChoiceRequest("project", "feature", 6),
        )
    )
    assert rejected.status == "rejected"

    discarded = await ApplicationExecutor(env.session).execute(
        lambda: env.choice_commands.discard_choice_group(
            env.session,
            Principal(user_id=1),
            DiscardChoiceGroupRequest("project", "side", 6),
        )
    )
    assert discarded.status == "discarded"


@pytest.mark.asyncio
async def test_accept_choice_http_error_matrix(command_environment):
    env = command_environment

    async def session_dependency():
        async with env.session_factory() as request_session:
            system_operation(
                request_session,
                operation_id="test.boundary.http",
                write_basis=WRITE_BASIS_INITIALIZATION,
                resource_scope="project=project",
            )
            try:
                yield request_session
                if request_session.in_transaction():
                    await request_session.commit()
            except Exception:
                await request_session.rollback()
                raise

    env.app.dependency_overrides[get_session] = session_dependency
    try:
        await env.login(1)
        accepted = await env.client.post(
            "/api/projects/project/choices/3/accept",
            params={"branch": "feature"},
            json={},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["choiceId"] == 3
        assert accepted.json()["status"] == "accepted"

        missing = await env.client.post(
            "/api/projects/project/choices/999/accept",
            params={"branch": "feature"},
            json={},
        )
        assert missing.status_code == 404
        assert missing.json() == {"detail": "choice_not_found"}

        cross_workspace = await env.client.post(
            "/api/projects/project/choices/4/accept",
            params={"branch": "feature"},
            json={},
        )
        assert cross_workspace.status_code == 404
        assert cross_workspace.json() == {"detail": "choice_not_found"}

        await env.login(2)
        missing_config = await env.client.post(
            "/api/projects/unconfigured/choices/10/accept",
            params={"branch": "unconfigured"},
            json={},
        )
        assert missing_config.status_code == 409
        assert missing_config.json() == {"detail": "llm_config_required"}

        missing_no_config = await env.client.post(
            "/api/projects/unconfigured/choices/999/accept",
            params={"branch": "unconfigured"},
            json={},
        )
        assert missing_no_config.status_code == 404
        assert missing_no_config.json() == {"detail": "choice_not_found"}

        cross_workspace_no_config = await env.client.post(
            "/api/projects/unconfigured/choices/10/accept",
            params={"branch": "unconfigured-side"},
            json={},
        )
        assert cross_workspace_no_config.status_code == 404
        assert cross_workspace_no_config.json() == {"detail": "choice_not_found"}

        await env.login(5)
        forbidden = await env.client.post(
            "/api/projects/project/choices/3/accept",
            params={"branch": "feature"},
            json={},
        )
        assert forbidden.status_code == 403
        assert forbidden.json() == {"detail": "insufficient_project_role"}
    finally:
        env.app.dependency_overrides[get_session] = lambda: env.session

    async with env.session_factory() as verifier:
        resolved_group = await verifier.get(ChoiceGroupModel, 2)
        assert resolved_group.status == "resolved"
        accepted_choice = await verifier.get(ChoiceModel, 3)
        assert accepted_choice.status == "accepted"
        accepted_audits = await verifier.execute(
            select(func.count(AuditLogModel.id)).where(
                AuditLogModel.action_type == "accept_choice",
                AuditLogModel.target_id == "3",
            )
        )
        assert accepted_audits.scalar_one() == 1

        untouched_group = await verifier.get(ChoiceGroupModel, 9)
        assert untouched_group.status == "open"
        untouched_choice = await verifier.get(ChoiceModel, 10)
        assert untouched_choice.status == "candidate"
        untouched_audits = await verifier.execute(
            select(func.count(AuditLogModel.id)).where(
                AuditLogModel.target_id.in_(["10", "999"])
            )
        )
        assert untouched_audits.scalar_one() == 0

