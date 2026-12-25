"""A02 写入覆盖：空白建项、MR 合入、Shadow 提交与槽位确认接入共同协议。

所有用例绑定 ``tmp_path`` 下的独立 SQLite 文件库，通过真实 HTTP 入口与真实应用层
``prepare_application_operation`` 验证动作登记、资源范围、修订分类与回执。
"""

import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.application.actions import (
    MERGE_REQUEST_MERGE,
    PERCEPTION_SLOT_CONFIRM,
    PROJECT_BLANK_CREATE,
    SHADOW_DRAFT_COMMIT,
    action_for_route,
)
from backend.application.errors import ApplicationError
from backend.application.operations import (
    WRITE_BASIS_INITIALIZATION,
    WRITE_BASIS_SYSTEM,
    WRITE_BASIS_USER,
    OperationReplay,
    prepare_application_operation,
)
from backend.database import database as database_module
from backend.database.database import ProtocolAsyncSession
from backend.database.model import (
    ActorModel,
    Base,
    BranchWorkspaceModel,
    CollaborationTaskModel,
    GenerativeDraftModel,
    OperationReceiptModel,
    PreviewShadowDraftModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.main import app


@pytest.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'write_coverage.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        engine,
        autoflush=False,
        expire_on_commit=False,
        class_=ProtocolAsyncSession,
    )
    monkeypatch.setattr(database_module, "AsyncSessionLocal", session_factory)
    transport = ASGITransport(app=app)
    clients: list[AsyncClient] = []

    def make_client() -> AsyncClient:
        client = AsyncClient(transport=transport, base_url="http://a02.test")
        clients.append(client)
        return client

    yield SimpleNamespace(engine=engine, factory=session_factory, make_client=make_client)

    for client in clients:
        await client.aclose()
    await engine.dispose()


async def register(client: AsyncClient, email: str) -> int:
    response = await client.post(
        "/api/auth/register",
        json={"email": email, "password": "password123"},
    )
    assert response.status_code == 200, response.text
    return int(response.json()["id"])


async def create_project(client: AsyncClient, name: str) -> str:
    response = await client.post(
        "/api/blank_projects",
        json={
            "name": name,
            "initial_intent": f"{name} requirements",
            "description": f"{name} description",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["projectId"]


async def create_branch(client: AsyncClient, project: str, name: str) -> dict:
    response = await client.post(
        f"/api/projects/{project}/branches",
        json={"name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def load_workspace(factory, project: str, branch: str) -> SimpleNamespace:
    async with factory() as session:
        project_db_id, branch_public_id, workspace_id = (
            await session.execute(
                select(
                    ProjectModel.id,
                    RequirementBranchModel.public_id,
                    BranchWorkspaceModel.id,
                )
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.project_id == ProjectModel.id,
                )
                .join(
                    BranchWorkspaceModel,
                    BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
                )
                .where(
                    ProjectModel.public_id == project,
                    RequirementBranchModel.name == branch,
                )
            )
        ).one()
    return SimpleNamespace(
        project_db_id=int(project_db_id),
        branch_public_id=str(branch_public_id),
        workspace_id=int(workspace_id),
    )


async def workspace_revision(factory, workspace_id: int) -> int:
    async with factory() as session:
        return int(
            (
                await session.execute(
                    select(BranchWorkspaceModel.model_revision).where(
                        BranchWorkspaceModel.id == workspace_id
                    )
                )
            ).scalar_one()
        )


async def count(factory, model) -> int:
    async with factory() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def hydrate_revision(client: AsyncClient, project: str, branch: str) -> int:
    response = await client.get(f"/api/projects/{project}/hydrate", params={"branch": branch})
    assert response.status_code == 200, response.text
    return int(response.json()["modelRevision"])


async def branch_detail(client: AsyncClient, project: str, branch: str) -> dict:
    response = await client.get(f"/api/projects/{project}/branches/{branch}")
    assert response.status_code == 200, response.text
    return response.json()


async def _project_row(session, project_public_id: str) -> ProjectModel:
    return await session.scalar(
        select(ProjectModel).where(ProjectModel.public_id == project_public_id)
    )


def test_real_routes_map_to_registered_actions():
    assert action_for_route("create_blank_project").operation_id == PROJECT_BLANK_CREATE
    assert action_for_route("perform_mr_merge").operation_id == MERGE_REQUEST_MERGE
    assert action_for_route("commit_shadow_draft").operation_id == SHADOW_DRAFT_COMMIT
    assert action_for_route("confirm_slot_filling_draft").operation_id == PERCEPTION_SLOT_CONFIRM
    # 空白建项是初始化写入；其余三条写需求事实，按用户写入校验修订。
    assert action_for_route("create_blank_project").write_basis == WRITE_BASIS_INITIALIZATION
    for route_name in ("perform_mr_merge", "commit_shadow_draft", "confirm_slot_filling_draft"):
        assert action_for_route(route_name).write_basis == WRITE_BASIS_USER


_WRITE_ROUTE_ACTIONS = {
    # A：模型事实写
    "confirm_ai_add_draft": "requirement.ai_add.confirm",
    "confirm_repair_draft": "requirement.issue_repair.confirm",
    "create_confirm_node_task": "collaboration.task.confirm_node",
    "create_confirm_nodes_task": "collaboration.task.confirm_nodes",
    "confirm_actor_generation_draft": "requirement.actor_generation.confirm",
    "confirm_feature_generation_draft": "requirement.feature_generation.confirm",
    "confirm_flow_generation_draft": "requirement.flow_generation.confirm",
    "confirm_scenario_generation_draft": "requirement.scenario_generation.confirm",
    "confirm_acceptance_criteria_generation_draft": (
        "requirement.acceptance_criteria_generation.confirm"
    ),
    "confirm_scope_generation_draft": "requirement.scope_generation.confirm",
    "skip_kano": "requirement.scope.kano.skip",
    "reset_kano": "requirement.scope.kano.reset",
    # U 复核为模型事实写
    "decide_task_endpoint": "collaboration.task.decide",
    # B：初始化写入
    "confirm_project_creation_draft": "project.creation.confirm",
    "accept_project_creation_choice": "project.creation.choice.accept",
}


def test_remaining_write_routes_are_registered():
    """清单关闭条件：A/B 类入口逐个接入共同协议，动作码稳定且唯一。"""
    for route_name, operation_id in _WRITE_ROUTE_ACTIONS.items():
        action = action_for_route(route_name)
        assert action is not None, route_name
        assert action.operation_id == operation_id
    assert len(set(_WRITE_ROUTE_ACTIONS.values())) == len(_WRITE_ROUTE_ACTIONS)


async def test_blank_project_create_is_account_scoped_and_idempotent(env):
    client = env.make_client()
    await register(client, "blank-owner@example.com")
    headers = {"Idempotency-Key": "a02-blank-project"}
    payload = {
        "name": "Blank A",
        "initial_intent": "Blank baseline requirement",
        "description": "blank",
    }

    first = await client.post("/api/blank_projects", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    replay = await client.post("/api/blank_projects", headers=headers, json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    assert await count(env.factory, ProjectModel) == 1

    conflict = await client.post(
        "/api/blank_projects",
        headers=headers,
        json=dict(payload, name="Blank B"),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"
    assert await count(env.factory, ProjectModel) == 1

    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert len(receipts) == 1
    assert receipts[0].operation_id == PROJECT_BLANK_CREATE
    assert receipts[0].resource_scope == "account"


async def test_slot_filling_confirm_requires_revision_and_replays(env):
    client = env.make_client()
    owner_id = await register(client, "slot-owner@example.com")
    project = await create_project(client, "Slot project")
    await create_branch(client, project, "slot-branch")
    workspace = await load_workspace(env.factory, project, "slot-branch")
    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                owner_user_id=owner_id,
                project_id=workspace.project_db_id,
                draft_id="a02-slot-draft",
                draft_type="slot_filling",
                payload={
                    "filler_kind": "actor",
                    "project_id": workspace.project_db_id,
                    "branch_name": "slot-branch",
                    "head_commit_id": None,
                    "actors": [
                        {"actor_name": "Slot Actor", "actor_description": "from draft"}
                    ],
                },
            )
        )
        await session.commit()

    url = "/api/perception_slot_filling_drafts/a02-slot-draft/confirm"
    missing = await client.post(url, params={"branch": "slot-branch"})
    assert missing.status_code == 428, missing.text
    assert missing.json()["detail"]["code"] == "model_revision_required"
    assert await count(env.factory, GenerativeDraftModel) == 1

    revision = await workspace_revision(env.factory, workspace.workspace_id)
    headers = {"X-Model-Revision": str(revision), "Idempotency-Key": "a02-slot-confirm"}
    confirmed = await client.post(url, params={"branch": "slot-branch"}, headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    replayed = await client.post(url, params={"branch": "slot-branch"}, headers=headers)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == confirmed.json()

    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert await workspace_revision(env.factory, workspace.workspace_id) == revision + 1
    assert len(receipts) == 1
    assert receipts[0].operation_id == PERCEPTION_SLOT_CONFIRM
    assert receipts[0].resource_scope == (
        f"project={project};branch={workspace.branch_public_id};draft_id=a02-slot-draft"
    )

    # 换成另一条可写分支重试：不得拿到 A 分支的成功回执。
    other = await create_branch(client, project, "other-branch")
    other_workspace = await load_workspace(env.factory, project, "other-branch")
    other_revision = await workspace_revision(env.factory, other_workspace.workspace_id)
    switched = await client.post(
        url,
        params={"branch": "other-branch"},
        headers={"X-Model-Revision": str(other_revision), "Idempotency-Key": "a02-slot-confirm"},
    )
    assert switched.status_code == 404, switched.text
    assert switched.json()["detail"] == "generative_draft_not_found"
    assert other["name"] == "other-branch"
    assert await workspace_revision(env.factory, other_workspace.workspace_id) == other_revision
    assert await count(env.factory, OperationReceiptModel) == 1


async def test_shadow_commit_targets_draft_workspace(env):
    client = env.make_client()
    owner_id = await register(client, "shadow-owner@example.com")
    project = await create_project(client, "Shadow project")
    await create_branch(client, project, "shadow-branch")
    workspace = await load_workspace(env.factory, project, "shadow-branch")
    async with env.factory() as session:
        session.add(
            PreviewShadowDraftModel(
                project_id=workspace.project_db_id,
                workspace_id=workspace.workspace_id,
                draft_id="a02-shadow-draft",
                base_snapshot_hash="0" * 64,
                patch_json={"actors": {"create": []}},
            )
        )
        await session.commit()
        operation = await prepare_application_operation(
            session,
            action=SHADOW_DRAFT_COMMIT,
            actor_user_id=owner_id,
            project_public_id=project,
            resources={"draft_id": "a02-shadow-draft"},
            idempotency_key="a02-shadow-commit",
        )
        await session.rollback()

    assert operation.operation_id == SHADOW_DRAFT_COMMIT
    assert operation.target_workspace_id == workspace.workspace_id
    assert operation.write_basis == WRITE_BASIS_USER
    assert operation.resource_scope == (
        f"project={project};branch={workspace.branch_public_id}"
        ";draft_id=a02-shadow-draft"
    )


async def test_shadow_commit_missing_draft_is_business_404(env):
    client = env.make_client()
    owner_id = await register(client, "shadow-404@example.com")
    project = await create_project(client, "Shadow 404 project")
    async with env.factory() as session:
        with pytest.raises(ApplicationError) as missing:
            await prepare_application_operation(
                session,
                action=SHADOW_DRAFT_COMMIT,
                actor_user_id=owner_id,
                project_public_id=project,
                resources={"draft_id": "missing-draft"},
                idempotency_key="a02-shadow-missing",
            )
        await session.rollback()
    assert missing.value.code == "shadow_draft_not_found"
    assert missing.value.status_code == 404


async def test_blank_project_application_entry_uses_declared_basis(env):
    client = env.make_client()
    owner_id = await register(client, "blank-app@example.com")
    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action=PROJECT_BLANK_CREATE,
            actor_user_id=owner_id,
            payload={"user_requirements": "app entry", "project_name": "App blank"},
        )
        await session.rollback()

    # 非 HTTP 入口与 HTTP 一致：作用域与写入依据都由动作声明决定。
    assert operation.write_basis == WRITE_BASIS_INITIALIZATION
    assert operation.resource_scope == "account"

    async with env.factory() as session:
        with pytest.raises(ApplicationError) as mismatch:
            await prepare_application_operation(
                session,
                action=PROJECT_BLANK_CREATE,
                actor_user_id=owner_id,
                payload={"user_requirements": "x", "project_name": "y"},
                write_basis=WRITE_BASIS_SYSTEM,
            )
        await session.rollback()
    assert mismatch.value.code == "write_basis_mismatch"


async def test_mr_merge_requires_owner_admin_and_normalizes_reference(env):
    client = env.make_client()
    owner_id = await register(client, "merge-owner@example.com")
    project = await create_project(client, "Merge project")
    await create_branch(client, project, "merge-target")
    admin_id = await register(client, "merge-admin@example.com")
    async with env.factory() as session:
        project_row = await _project_row(session, project)
        session.add(
            ProjectMemberModel(
                project_id=project_row.id,
                user_id=admin_id,
                role="admin",
                status="active",
            )
        )
        await session.commit()
    async with env.factory() as session:
        from backend.api.modules.version_control.application.merge_service import (
            create_merge_request,
        )
        from backend.api.modules.version_control.schemas import MergeRequestCreateRequest

        project_row = await _project_row(session, project)
        branch_rows = {
            row.name: row
            for row in (
                await session.execute(
                    select(RequirementBranchModel).where(
                        RequirementBranchModel.project_id == project_row.id
                    )
                )
            )
            .scalars()
            .all()
        }
        mr = await session.run_sync(
            lambda db: create_merge_request(
                db,
                project_row.id,
                MergeRequestCreateRequest(
                    title="owned merge",
                    source_branch_public_id=branch_rows["merge-target"].public_id,
                    target_branch_public_id=branch_rows["main"].public_id,
                ),
                user_id=owner_id,
            )
        )
        mr_public_id, mr_numeric_id = mr.public_id, mr.id
        await session.commit()

    async with env.factory() as session:
        by_public = await prepare_application_operation(
            session,
            action=MERGE_REQUEST_MERGE,
            actor_user_id=admin_id,
            project_public_id=project,
            resources={"mr_ref": mr_public_id},
            idempotency_key="a02-mr-merge",
        )
        await session.rollback()
    async with env.factory() as session:
        by_numeric = await prepare_application_operation(
            session,
            action=MERGE_REQUEST_MERGE,
            actor_user_id=admin_id,
            project_public_id=project,
            resources={"mr_ref": str(mr_numeric_id)},
            idempotency_key="a02-mr-merge",
        )
        await session.rollback()

    # 数字引用与 public_id 归一到同一资源范围与摘要，因此同一 MR 只存在一个幂等域。
    assert "mr_ref=" + mr_public_id in by_public.resource_scope
    assert by_numeric.resource_scope == by_public.resource_scope
    assert by_numeric.request_hash == by_public.request_hash

    # 操作者由 admin 降为 editor：回放前复查 owner/admin，拒绝而不是返回旧成功结果。
    async with env.factory() as session:
        member = (
            await session.execute(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.user_id == admin_id
                )
            )
        ).scalars().first()
        member.role = "editor"
        await session.commit()

    async with env.factory() as session:
        with pytest.raises(ApplicationError) as denied:
            await prepare_application_operation(
                session,
                action=MERGE_REQUEST_MERGE,
                actor_user_id=admin_id,
                project_public_id=project,
                resources={"mr_ref": mr_public_id},
                idempotency_key="a02-mr-merge",
            )
        await session.rollback()
    assert denied.value.code == "insufficient_project_role"
    assert denied.value.status_code == 403


async def test_mr_merge_is_registered_and_project_scoped(env):
    client = env.make_client()
    owner_id = await register(client, "merge-scope@example.com")
    project = await create_project(client, "Merge scope project")
    async with env.factory() as session:
        with pytest.raises(ApplicationError) as missing:
            await prepare_application_operation(
                session,
                action=MERGE_REQUEST_MERGE,
                actor_user_id=owner_id,
                project_public_id=project,
                resources={"mr_ref": "does-not-exist"},
                idempotency_key="a02-mr-merge",
            )
        await session.rollback()
    # 已登记动作按项目范围解析：目标不存在是明确业务 404，不再是“不支持幂等”。
    assert missing.value.code == "merge_request_not_found"
    assert missing.value.status_code == 404


async def test_shadow_commit_http_maps_revision_errors_and_marks_committed(env):
    from unittest.mock import AsyncMock, MagicMock, patch

    from backend.api.modules.preview_convergence.application.shadow_convergence import (
        build_project_snapshot,
        calculate_stable_snapshot_hash,
    )

    client = env.make_client()
    await register(client, "shadow-http@example.com")
    project = await create_project(client, "Shadow http project")
    await create_branch(client, project, "shadow-http")
    workspace = await load_workspace(env.factory, project, "shadow-http")
    async with env.factory() as session:
        snapshot = await build_project_snapshot(
            workspace.project_db_id, workspace.workspace_id, session
        )
        session.add(
            PreviewShadowDraftModel(
                project_id=workspace.project_db_id,
                workspace_id=workspace.workspace_id,
                draft_id="a02-shadow-http",
                status="ready",
                base_snapshot_json=snapshot,
                base_snapshot_hash=calculate_stable_snapshot_hash(snapshot),
                patch_json={
                    "actors_added": [
                        {
                            "temp_id": "tmp_shadow_actor",
                            "name": "Shadow Actor",
                            "description": "from shadow patch",
                        }
                    ]
                },
            )
        )
        await session.commit()

    url = f"/api/projects/{project}/preview-shadow-drafts/a02-shadow-http/commit"
    revision = await workspace_revision(env.factory, workspace.workspace_id)

    # 缺修订必须 428（此前被路由宽泛异常处理包成 500）。
    missing = await client.post(url)
    assert missing.status_code == 428, missing.text
    assert missing.json()["detail"]["code"] == "model_revision_required"

    # 过期修订必须 409，且不产生部分写入。
    stale = await client.post(
        url,
        headers={
            "X-Model-Revision": str(revision + 5),
            "Idempotency-Key": "a02-shadow-http",
        },
    )
    assert stale.status_code == 409, stale.text
    assert await workspace_revision(env.factory, workspace.workspace_id) == revision
    async with env.factory() as session:
        assert await session.scalar(
            select(func.count())
            .select_from(ActorModel)
            .where(ActorModel.workspace_id == workspace.workspace_id)
        ) == 0

    prototype_service = MagicMock()
    prototype_service.generate_preview = AsyncMock()
    prototype_service._project_service.get_project_detail = AsyncMock(
        return_value=SimpleNamespace(model_dump=lambda **_: {"projectId": project})
    )
    headers = {"X-Model-Revision": str(revision), "Idempotency-Key": "a02-shadow-http"}
    with patch(
        "backend.api.modules.preview_convergence.ports.get_prototype_generation_service",
        return_value=prototype_service,
    ):
        committed = await client.post(url, headers=headers)
        assert committed.status_code == 200, committed.text
        replayed = await client.post(url, headers=headers)
        assert replayed.status_code == 200, replayed.text
        assert replayed.json() == committed.json()

    async with env.factory() as session:
        draft_status = await session.scalar(
            select(PreviewShadowDraftModel.status).where(
                PreviewShadowDraftModel.draft_id == "a02-shadow-http"
            )
        )
        actor_count = await session.scalar(
            select(func.count())
            .select_from(ActorModel)
            .where(ActorModel.workspace_id == workspace.workspace_id)
        )
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    # 草稿保留并标记 committed（不是删除），重放不产生第二个 actor。
    assert draft_status == "committed"
    assert actor_count == 1
    assert await workspace_revision(env.factory, workspace.workspace_id) == revision + 1
    assert len(receipts) == 1
    assert receipts[0].operation_id == SHADOW_DRAFT_COMMIT
    assert receipts[0].resource_alias == "a02-shadow-http"


async def test_mr_merge_uses_preview_target_revision_and_replays(env):
    """合入写目标分支：预览给出目标修订，合入用该修订，重放按同一 MR 身份返回原结果。"""
    owner_client = env.make_client()
    await register(owner_client, "mr-target-owner@example.com")
    admin_client = env.make_client()
    admin_id = await register(admin_client, "mr-target-admin@example.com")
    project = await create_project(owner_client, "MR target project")
    async with env.factory() as session:
        project_row = await _project_row(session, project)
        session.add(
            ProjectMemberModel(
                project_id=project_row.id,
                user_id=admin_id,
                role="admin",
                status="active",
            )
        )
        await session.commit()

    await create_branch(owner_client, project, "feature-mr")
    main = await branch_detail(owner_client, project, "main")
    feature = await branch_detail(owner_client, project, "feature-mr")

    # 源分支产生一次真实模型写入并提交，使 MR 有可合入的提交。
    feature_revision = await hydrate_revision(owner_client, project, "feature-mr")
    created = await owner_client.post(
        f"/api/projects/{project}/actors",
        params={"branch": "feature-mr"},
        headers={"X-Model-Revision": str(feature_revision)},
        json={"name": "Merge Actor", "description": "merge source"},
    )
    assert created.status_code == 200, created.text
    feature_head = await branch_detail(owner_client, project, "feature-mr")
    commit = await owner_client.post(
        f"/api/projects/{project}/commits",
        params={"branch": "feature-mr"},
        json={
            "message": "feature work",
            "expected_head_commit_id": feature_head["head_commit_id"],
            "expected_model_revision": await hydrate_revision(
                owner_client, project, "feature-mr"
            ),
        },
    )
    assert commit.status_code == 201, commit.text

    mr_response = await owner_client.post(
        f"/api/projects/{project}/merge-requests",
        json={
            "title": "merge feature",
            "source_branch_public_id": feature["public_id"],
            "target_branch_public_id": main["public_id"],
        },
    )
    assert mr_response.status_code == 201, mr_response.text
    mr_body = mr_response.json()
    mr_public_id, mr_numeric_id = mr_body["public_id"], mr_body["id"]

    approved = await admin_client.post(
        f"/api/projects/{project}/merge-requests/{mr_public_id}/review",
        json={"decision": "approved", "comment": "LGTM"},
    )
    assert approved.status_code in (200, 201), approved.text

    preview_response = await owner_client.get(
        f"/api/projects/{project}/merge-requests/{mr_public_id}/merge-preview"
    )
    assert preview_response.status_code == 200, preview_response.text
    preview = preview_response.json()
    target_revision = await workspace_revision(env.factory, main["workspace_id"])
    # 目标分支无需被客户端水合：预览返回的就是目标工作区当前修订。
    assert preview["target_model_revision"] == target_revision

    payload = {
        "resolutions": [],
        "merge_base_public_id": preview["merge_base_public_id"],
        "source_head_public_id": preview["source_head_public_id"],
        "target_head_public_id": preview["target_head_public_id"],
        "target_model_revision": preview["target_model_revision"],
        "policy_revision": preview["policy_revision"],
    }
    merge_url = f"/api/projects/{project}/merge-requests/{mr_public_id}/merge"
    headers = {
        "X-Model-Revision": str(preview["target_model_revision"]),
        "Idempotency-Key": "a02-mr-merge-target",
    }
    merged = await admin_client.post(merge_url, json=payload, headers=headers)
    assert merged.status_code == 200, merged.text
    assert merged.json()["status"] == "merged"
    assert await workspace_revision(env.factory, main["workspace_id"]) == target_revision + 1

    # 原请求重放：返回首次结果，不再写目标工作区。
    replayed = await admin_client.post(merge_url, json=payload, headers=headers)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == merged.json()
    assert await workspace_revision(env.factory, main["workspace_id"]) == target_revision + 1

    # 跨引用回放：同一 MR 的数字主键与 public_id 属于同一幂等域。
    numeric_replay = await admin_client.post(
        f"/api/projects/{project}/merge-requests/{mr_numeric_id}/merge",
        json=payload,
        headers=headers,
    )
    assert numeric_replay.status_code == 200, numeric_replay.text
    assert numeric_replay.json() == merged.json()

    detail = await owner_client.get(
        f"/api/projects/{project}/merge-requests/{mr_public_id}"
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "merged"

    # 回放前按当前角色重新授权：降为 editor 后不得再拿到旧成功结果。
    async with env.factory() as session:
        member = (
            await session.execute(
                select(ProjectMemberModel).where(ProjectMemberModel.user_id == admin_id)
            )
        ).scalars().first()
        member.role = "editor"
        await session.commit()

    denied = await admin_client.post(merge_url, json=payload, headers=headers)
    assert denied.status_code == 403, denied.text
    assert denied.json() == {"detail": "insufficient_project_role"}
    assert await count(env.factory, OperationReceiptModel) >= 1


async def _add_member(env, project: str, user_id: int, role: str) -> None:
    async with env.factory() as session:
        project_row = await _project_row(session, project)
        session.add(
            ProjectMemberModel(
                project_id=project_row.id,
                user_id=user_id,
                role=role,
                status="active",
            )
        )
        await session.commit()


async def _create_actor_node(
    client: AsyncClient,
    project: str,
    branch: str,
    name: str,
) -> int:
    revision = await hydrate_revision(client, project, branch)
    response = await client.post(
        f"/api/projects/{project}/actors",
        params={"branch": branch},
        headers={"X-Model-Revision": str(revision)},
        json={"name": name, "description": f"{name} description"},
    )
    assert response.status_code == 200, response.text
    return int(response.json()["actor_id"])


async def _post_confirm_task(
    client: AsyncClient,
    project: str,
    node_id: int,
    assignee_id: int,
    *,
    revision: int | None = None,
    key: str | None = None,
):
    headers: dict[str, str] = {}
    if revision is not None:
        headers["X-Model-Revision"] = str(revision)
    if key is not None:
        headers["Idempotency-Key"] = key
    return await client.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "nodeKind": "actor",
            "nodeId": node_id,
            "assignedToUserId": assignee_id,
        },
        headers=headers,
    )


async def test_task_decision_replay_checks_current_permission(env):
    """回放前按当前角色复查任务决策权限；仍有权限时合法回放不重复写入。"""
    owner = env.make_client()
    await register(owner, "task-role-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "task-role-assignee@example.com")
    admin = env.make_client()
    admin_id = await register(admin, "task-role-admin@example.com")
    project = await create_project(owner, "Task replay roles")
    await _add_member(env, project, assignee_id, "reviewer")
    await _add_member(env, project, admin_id, "admin")
    await create_branch(owner, project, "feature-tasks")
    feature = await branch_detail(owner, project, "feature-tasks")

    node_one = await _create_actor_node(owner, project, "feature-tasks", "Replay Node One")
    task_one = await _post_confirm_task(
        owner,
        project,
        node_one,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-tasks"),
    )
    assert task_one.status_code == 200, task_one.text
    decide_url = f"/api/projects/{project}/tasks/{task_one.json()['id']}/decision"
    decide_headers = {
        "X-Model-Revision": str(
            await workspace_revision(env.factory, feature["workspace_id"])
        ),
        "Idempotency-Key": "a02-task-role-assignee",
    }
    first = await assignee.patch(
        decide_url, json={"decision": "approve"}, headers=decide_headers
    )
    assert first.status_code == 200, first.text
    replay = await assignee.patch(
        decide_url, json={"decision": "approve"}, headers=decide_headers
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    node_two = await _create_actor_node(owner, project, "feature-tasks", "Replay Node Two")
    task_two = await _post_confirm_task(
        owner,
        project,
        node_two,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-tasks"),
    )
    assert task_two.status_code == 200, task_two.text
    admin_url = f"/api/projects/{project}/tasks/{task_two.json()['id']}/decision"
    admin_headers = {
        "X-Model-Revision": str(
            await workspace_revision(env.factory, feature["workspace_id"])
        ),
        "Idempotency-Key": "a02-task-role-admin",
    }
    approved = await admin.patch(
        admin_url, json={"decision": "approve"}, headers=admin_headers
    )
    assert approved.status_code == 200, approved.text
    revision_before_denied = await workspace_revision(
        env.factory, feature["workspace_id"]
    )

    async with env.factory() as session:
        member = (
            await session.execute(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.user_id == admin_id
                )
            )
        ).scalars().first()
        member.role = "editor"
        await session.commit()

    denied = await admin.patch(
        admin_url, json={"decision": "approve"}, headers=admin_headers
    )
    assert denied.status_code == 403, denied.text
    assert denied.json() == {"detail": "insufficient_project_role"}
    assert await workspace_revision(env.factory, feature["workspace_id"]) == (
        revision_before_denied
    )

    async with env.factory() as session:
        receipts = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id == "collaboration.task.decide"
                )
            )
        ).scalars().all()
        node_row = await session.get(ActorModel, node_two)
    # 两次成功决策各一条回执，失败的回放不新增回执、不改节点状态。
    assert len(receipts) == 2
    assert node_row.confirmation_status == "confirmed"


async def test_confirm_task_scope_includes_resolved_workspace(env):
    """同键跨工作区互不覆盖；同工作区重复回放一致；跨工作区批量明确报歧义。"""
    owner = env.make_client()
    await register(owner, "task-scope-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "task-scope-assignee@example.com")
    project = await create_project(owner, "Task workspace scope")
    await _add_member(env, project, assignee_id, "reviewer")
    await create_branch(owner, project, "feature-one")
    await create_branch(owner, project, "feature-two")
    first_ws = await branch_detail(owner, project, "feature-one")

    node_one = await _create_actor_node(owner, project, "feature-one", "Scope Node One")
    node_two = await _create_actor_node(owner, project, "feature-two", "Scope Node Two")

    shared_key = "a02-task-scope-shared"
    created_one = await _post_confirm_task(
        owner,
        project,
        node_one,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-one"),
        key=shared_key,
    )
    assert created_one.status_code == 200, created_one.text
    created_two = await _post_confirm_task(
        owner,
        project,
        node_two,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-two"),
        key=shared_key,
    )
    assert created_two.status_code == 200, created_two.text
    assert created_one.json()["id"] != created_two.json()["id"]

    node_three = await _create_actor_node(
        owner, project, "feature-one", "Scope Node Three"
    )
    replay_key = "a02-task-scope-replay"
    replay_revision = await hydrate_revision(owner, project, "feature-one")
    first = await _post_confirm_task(
        owner,
        project,
        node_three,
        assignee_id,
        revision=replay_revision,
        key=replay_key,
    )
    assert first.status_code == 200, first.text
    replay = await _post_confirm_task(
        owner,
        project,
        node_three,
        assignee_id,
        revision=replay_revision,
        key=replay_key,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]
    async with env.factory() as session:
        tasks = (
            await session.execute(
                select(CollaborationTaskModel).where(
                    CollaborationTaskModel.target_id == str(node_three)
                )
            )
        ).scalars().all()
    assert len(tasks) == 1

    ambiguous = await owner.post(
        f"/api/projects/{project}/tasks/confirm-nodes",
        json={
            "targets": [
                {"nodeKind": "actor", "nodeId": node_one},
                {"nodeKind": "actor", "nodeId": node_two},
            ],
            "assignedToUserId": assignee_id,
        },
        headers={
            "X-Model-Revision": str(
                await workspace_revision(env.factory, first_ws["workspace_id"])
            )
        },
    )
    assert ambiguous.status_code == 409, ambiguous.text
    assert ambiguous.json()["detail"]["code"] == "model_revision_scope_ambiguous"


async def test_task_read_exposes_workspace_revision_for_decision(env):
    """任务读取返回真实工作区与读取时修订；决策用该修订提交，冷缓存缺修订返回 428。"""
    owner = env.make_client()
    await register(owner, "task-read-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "task-read-assignee@example.com")
    project = await create_project(owner, "Task read revision")
    await _add_member(env, project, assignee_id, "reviewer")
    await create_branch(owner, project, "feature-tasks")
    feature = await branch_detail(owner, project, "feature-tasks")

    node = await _create_actor_node(owner, project, "feature-tasks", "Read Node")
    task = await _post_confirm_task(
        owner,
        project,
        node,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-tasks"),
    )
    assert task.status_code == 200, task.text
    task_id = task.json()["id"]

    detail = await owner.get(f"/api/projects/{project}/tasks/{task_id}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["workspaceBranch"] == "feature-tasks"
    assert detail_body["modelRevision"] == await workspace_revision(
        env.factory, feature["workspace_id"]
    )

    decide_url = f"/api/projects/{project}/tasks/{task_id}/decision"
    missing = await assignee.patch(
        decide_url,
        json={"decision": "approve"},
        params={"branch": "main"},
    )
    assert missing.status_code == 428, missing.text
    assert missing.json()["detail"]["code"] == "model_revision_required"

    approved = await assignee.patch(
        decide_url,
        json={"decision": "approve"},
        params={"branch": "main"},
        headers={"X-Model-Revision": str(detail_body["modelRevision"])},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"

    # 目标在读取之后推进：仍用读取时的修订提交会得到 409，而不是被接受。
    second_task = await _post_confirm_task(
        owner,
        project,
        node,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-tasks"),
    )
    assert second_task.status_code == 200, second_task.text
    stale = await assignee.patch(
        f"/api/projects/{project}/tasks/{second_task.json()['id']}/decision",
        json={"decision": "approve"},
        headers={"X-Model-Revision": str(detail_body["modelRevision"])},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "revision_conflict"


async def test_task_actions_share_authorization_with_non_http_entry(env):
    """非 HTTP 入口复用同一授权与工作区归一，不依赖 HTTP 依赖链。"""
    owner = env.make_client()
    await register(owner, "task-app-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "task-app-assignee@example.com")
    admin = env.make_client()
    admin_id = await register(admin, "task-app-admin@example.com")
    viewer = env.make_client()
    viewer_id = await register(viewer, "task-app-viewer@example.com")
    project = await create_project(owner, "Task shared entry")
    await _add_member(env, project, assignee_id, "reviewer")
    await _add_member(env, project, admin_id, "admin")
    await _add_member(env, project, viewer_id, "viewer")
    await create_branch(owner, project, "feature-app")
    feature = await branch_detail(owner, project, "feature-app")

    node = await _create_actor_node(owner, project, "feature-app", "App Node")
    task = await _post_confirm_task(
        owner,
        project,
        node,
        assignee_id,
        revision=await hydrate_revision(owner, project, "feature-app"),
    )
    assert task.status_code == 200, task.text
    task_id = task.json()["id"]

    # admin 未受派，仍可按 admin 登记决策，且目标工作区来自任务节点。
    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action="collaboration.task.decide",
            actor_user_id=admin_id,
            project_public_id=project,
            resources={"task_id": str(task_id)},
            payload={"decision": "approve"},
        )
        await session.rollback()
    assert operation.target_workspace_id == feature["workspace_id"]

    # viewer 不能创建确认任务：同一授权先于任何写入。
    async with env.factory() as session:
        with pytest.raises(ApplicationError) as denied_create:
            await prepare_application_operation(
                session,
                action="collaboration.task.confirm_node",
                actor_user_id=viewer_id,
                project_public_id=project,
                payload={
                    "node_kind": "actor",
                    "node_id": node,
                    "assigned_to_user_id": assignee_id,
                },
            )
        await session.rollback()
    assert denied_create.value.code == "insufficient_project_role"

    async with env.factory() as session:
        member = (
            await session.execute(
                select(ProjectMemberModel).where(
                    ProjectMemberModel.user_id == admin_id
                )
            )
        ).scalars().first()
        member.role = "editor"
        await session.commit()

    # 降权后同一入口直接拒绝，与 HTTP 回放路径一致。
    async with env.factory() as session:
        with pytest.raises(ApplicationError) as denied_decide:
            await prepare_application_operation(
                session,
                action="collaboration.task.decide",
                actor_user_id=admin_id,
                project_public_id=project,
                resources={"task_id": str(task_id)},
                payload={"decision": "approve"},
            )
        await session.rollback()
    assert denied_decide.value.code == "insufficient_project_role"


async def test_single_confirm_task_scope_follows_command_contract(env):
    """单条命令忽略 targets：执行、修订与回执只认 nodeKind/nodeId 的真实工作区。"""
    owner = env.make_client()
    await register(owner, "single-target-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "single-target-assignee@example.com")
    project = await create_project(owner, "Single target contract")
    await _add_member(env, project, assignee_id, "reviewer")
    await create_branch(owner, project, "feature-a")
    await create_branch(owner, project, "feature-b")
    branch_a = await branch_detail(owner, project, "feature-a")
    branch_b = await branch_detail(owner, project, "feature-b")

    node_a = await _create_actor_node(owner, project, "feature-a", "Contract Target A")
    node_b = await _create_actor_node(owner, project, "feature-b", "Contract Target B")
    # 先确认 A 节点，使后续建任务确实改模型（needs_confirmation），可观察到修订推进。
    confirmed = await owner.patch(
        f"/api/projects/{project}/node-status",
        params={"branch": "feature-a"},
        json={
            "node_kind": "actor",
            "node_id": node_a,
            "confirmation_status": "confirmed",
        },
        headers={
            "X-Model-Revision": str(
                await workspace_revision(env.factory, branch_a["workspace_id"])
            )
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    revision_a = await workspace_revision(env.factory, branch_a["workspace_id"])
    revision_b = await workspace_revision(env.factory, branch_b["workspace_id"])

    created = await owner.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "nodeKind": "actor",
            "nodeId": node_a,
            "assignedToUserId": assignee_id,
            # 单条 DTO 忽略该字段：不得把作用域带到分支 B。
            "targets": [{"nodeKind": "actor", "nodeId": node_b}],
        },
        headers={
            "X-Model-Revision": str(revision_a),
            "Idempotency-Key": "a02-single-target",
        },
    )
    assert created.status_code == 200, created.text
    assert await workspace_revision(env.factory, branch_a["workspace_id"]) == revision_a + 1
    assert await workspace_revision(env.factory, branch_b["workspace_id"]) == revision_b

    async with env.factory() as session:
        receipt = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id
                    == "collaboration.task.confirm_node"
                )
            )
        ).scalars().first()
        node_a_row = await session.get(ActorModel, node_a)
    assert f"branch={branch_a['public_id']}" in receipt.resource_scope
    assert branch_b["public_id"] not in receipt.resource_scope
    assert node_a_row.confirmation_status == "needs_confirmation"

    # 旧修订：409 且不写入实际工作区，也不产生回执。
    node_c = await _create_actor_node(owner, project, "feature-a", "Contract Target C")
    revision_before_stale = await workspace_revision(
        env.factory, branch_a["workspace_id"]
    )
    confirmed_c = await owner.patch(
        f"/api/projects/{project}/node-status",
        params={"branch": "feature-a"},
        json={
            "node_kind": "actor",
            "node_id": node_c,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision_before_stale)},
    )
    assert confirmed_c.status_code == 200, confirmed_c.text
    async with env.factory() as session:
        node_c_row = await session.get(ActorModel, node_c)
        status_before = node_c_row.confirmation_status
    stale = await owner.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "nodeKind": "actor",
            "nodeId": node_c,
            "assignedToUserId": assignee_id,
        },
        headers={
            "X-Model-Revision": str(revision_before_stale),
            "Idempotency-Key": "a02-single-target-stale",
        },
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "revision_conflict"
    async with env.factory() as session:
        node_c_row = await session.get(ActorModel, node_c)
        receipts = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id
                    == "collaboration.task.confirm_node"
                )
            )
        ).scalars().all()
    assert node_c_row.confirmation_status == status_before
    assert len(receipts) == 1
    assert await workspace_revision(
        env.factory, branch_a["workspace_id"]
    ) == revision_before_stale + 1


async def _seed_conflict_task(
    env,
    project: str,
    owner_id: int,
    assignee_id: int,
    workspace_id: int,
    actor_name: str,
) -> int:
    async with env.factory() as session:
        project_row = await _project_row(session, project)
        task = CollaborationTaskModel(
            project_id=project_row.id,
            task_type="resolve_conflict",
            title=f"Resolve {actor_name}",
            status="open",
            priority="normal",
            created_by_user_id=owner_id,
            assigned_to_user_id=assignee_id,
            payload={
                "target_type": "actor",
                "stale_ai_result": {
                    "name": actor_name,
                    "description": f"{actor_name} stale result",
                },
                "workspace_id": workspace_id,
                "draft_id": f"draft-{actor_name}",
            },
        )
        session.add(task)
        await session.flush()
        task_id = task.id
        await session.commit()
    return task_id


async def test_conflict_task_uses_recorded_workspace_for_read_and_decision(env):
    """冲突任务按 payload.workspace_id 解析工作区，读取、决策与回执共用同一分支。"""
    owner = env.make_client()
    owner_id = await register(owner, "conflict-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "conflict-assignee@example.com")
    project = await create_project(owner, "Conflict task workspace")
    await _add_member(env, project, assignee_id, "reviewer")
    await create_branch(owner, project, "feature-conflict")
    branch = await branch_detail(owner, project, "feature-conflict")

    task_id = await _seed_conflict_task(
        env, project, owner_id, assignee_id, branch["workspace_id"], "Conflict Actor One"
    )
    detail = await owner.get(f"/api/projects/{project}/tasks/{task_id}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    assert detail_body["workspaceBranch"] == "feature-conflict"
    assert detail_body["modelRevision"] == await workspace_revision(
        env.factory, branch["workspace_id"]
    )

    mine = await assignee.get("/api/me/tasks")
    assert mine.status_code == 200, mine.text
    mine_task = next(
        item["task"] for item in mine.json() if item["task"]["id"] == task_id
    )
    assert mine_task["workspaceBranch"] == "feature-conflict"
    assert mine_task["modelRevision"] == detail_body["modelRevision"]

    decide_url = f"/api/projects/{project}/tasks/{task_id}/decision"
    approve_headers = {
        "X-Model-Revision": str(mine_task["modelRevision"]),
        "Idempotency-Key": "a02-conflict-approve",
    }
    approved = await assignee.patch(
        decide_url, json={"decision": "approve"}, headers=approve_headers
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"
    revision_after_approve = await workspace_revision(
        env.factory, branch["workspace_id"]
    )
    assert revision_after_approve == mine_task["modelRevision"] + 1
    async with env.factory() as session:
        actors = (
            await session.execute(
                select(ActorModel)
                .where(ActorModel.workspace_id == branch["workspace_id"])
                .where(ActorModel.name == "Conflict Actor One")
            )
        ).scalars().all()
        receipt = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id == "collaboration.task.decide"
                )
            )
        ).scalars().first()
    assert len(actors) == 1
    assert f"branch={branch['public_id']}" in receipt.resource_scope

    replay = await assignee.patch(
        decide_url, json={"decision": "approve"}, headers=approve_headers
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == approved.json()
    assert await workspace_revision(
        env.factory, branch["workspace_id"]
    ) == revision_after_approve

    # 过期修订：批准被拒且不写模型。
    second_id = await _seed_conflict_task(
        env, project, owner_id, assignee_id, branch["workspace_id"], "Conflict Actor Two"
    )
    stale_revision = await workspace_revision(env.factory, branch["workspace_id"])
    await _create_actor_node(owner, project, "feature-conflict", "Conflict Bump Actor")
    stale = await assignee.patch(
        f"/api/projects/{project}/tasks/{second_id}/decision",
        json={"decision": "approve"},
        headers={"X-Model-Revision": str(stale_revision)},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "revision_conflict"
    async with env.factory() as session:
        stale_actors = (
            await session.execute(
                select(ActorModel).where(ActorModel.name == "Conflict Actor Two")
            )
        ).scalars().all()
    assert stale_actors == []

    # 拒绝不改模型修订。
    third_id = await _seed_conflict_task(
        env, project, owner_id, assignee_id, branch["workspace_id"], "Conflict Actor Three"
    )
    revision_before_reject = await workspace_revision(
        env.factory, branch["workspace_id"]
    )
    rejected = await assignee.patch(
        f"/api/projects/{project}/tasks/{third_id}/decision",
        json={"decision": "reject"},
        headers={"X-Model-Revision": str(revision_before_reject)},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert await workspace_revision(
        env.factory, branch["workspace_id"]
    ) == revision_before_reject
    async with env.factory() as session:
        rejected_actors = (
            await session.execute(
                select(ActorModel).where(ActorModel.name == "Conflict Actor Three")
            )
        ).scalars().all()
    assert rejected_actors == []


async def test_task_command_payload_is_normalized_for_idempotency(env):
    """等价任务命令（camel/snake、多带被忽略字段、跨入口）命中同一回执，改业务参数才冲突。"""
    owner = env.make_client()
    owner_id = await register(owner, "norm-owner@example.com")
    assignee = env.make_client()
    assignee_id = await register(assignee, "norm-assignee@example.com")
    project = await create_project(owner, "Task payload normalization")
    await _add_member(env, project, assignee_id, "reviewer")
    await create_branch(owner, project, "feature-norm")
    branch = await branch_detail(owner, project, "feature-norm")
    workspace_id = branch["workspace_id"]

    node_a = await _create_actor_node(owner, project, "feature-norm", "Norm Node A")
    node_b = await _create_actor_node(owner, project, "feature-norm", "Norm Node B")

    # 单条确认：HTTP camelCase 携带被忽略的 targets。
    single_key = "a02-norm-single"
    single_revision = await workspace_revision(env.factory, workspace_id)
    single_headers = {
        "X-Model-Revision": str(single_revision),
        "Idempotency-Key": single_key,
    }
    single = await owner.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "nodeKind": "actor",
            "nodeId": node_a,
            "assignedToUserId": assignee_id,
            "targets": [{"nodeKind": "actor", "nodeId": node_b}],
        },
        headers=single_headers,
    )
    assert single.status_code == 200, single.text

    # 等价命令：snake_case 且去掉被忽略字段 → 返回原回执。
    replay = await owner.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "node_kind": "actor",
            "node_id": node_a,
            "assigned_to_user_id": assignee_id,
        },
        headers=single_headers,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == single.json()

    # 非 HTTP 入口提交等价命令 → 同一回执，不重复执行。
    async with env.factory() as session:
        with pytest.raises(OperationReplay) as non_http:
            await prepare_application_operation(
                session,
                action="collaboration.task.confirm_node",
                actor_user_id=owner_id,
                project_public_id=project,
                payload={
                    "node_kind": "actor",
                    "node_id": node_a,
                    "assigned_to_user_id": assignee_id,
                },
                expected_model_revision=single_revision,
                idempotency_key=single_key,
            )
        await session.rollback()
    assert non_http.value.status_code == 200
    assert json.loads(non_http.value.body) == single.json()

    # 真正改变业务参数（换成另一个节点）→ 冲突。
    changed = await owner.post(
        f"/api/projects/{project}/tasks/confirm-node",
        json={
            "node_kind": "actor",
            "node_id": node_b,
            "assigned_to_user_id": assignee_id,
        },
        headers=single_headers,
    )
    assert changed.status_code == 409, changed.text
    assert changed.json()["detail"]["code"] == "idempotency_conflict"

    # 批量确认：camelCase 首次、snake_case 重放同一回执。
    node_c = await _create_actor_node(owner, project, "feature-norm", "Norm Node C")
    node_d = await _create_actor_node(owner, project, "feature-norm", "Norm Node D")
    batch_key = "a02-norm-batch"
    batch_revision = await workspace_revision(env.factory, workspace_id)
    batch_headers = {
        "X-Model-Revision": str(batch_revision),
        "Idempotency-Key": batch_key,
    }
    batch = await owner.post(
        f"/api/projects/{project}/tasks/confirm-nodes",
        json={
            "targets": [
                {"nodeKind": "actor", "nodeId": node_c},
                {"nodeKind": "actor", "nodeId": node_d},
            ],
            "assignedToUserId": assignee_id,
        },
        headers=batch_headers,
    )
    assert batch.status_code == 200, batch.text
    batch_replay = await owner.post(
        f"/api/projects/{project}/tasks/confirm-nodes",
        json={
            "targets": [
                {"node_kind": "actor", "node_id": node_c},
                {"node_kind": "actor", "node_id": node_d},
            ],
            "assigned_to_user_id": assignee_id,
        },
        headers=batch_headers,
    )
    assert batch_replay.status_code == 200, batch_replay.text
    assert batch_replay.json() == batch.json()

    # 任务决策：camelCase 首次、snake_case 与跨入口重放同一回执。
    task_id = single.json()["id"]
    decide_key = "a02-norm-decide"
    decide_revision = await workspace_revision(env.factory, workspace_id)
    decide_headers = {
        "X-Model-Revision": str(decide_revision),
        "Idempotency-Key": decide_key,
    }
    decide_url = f"/api/projects/{project}/tasks/{task_id}/decision"
    decided = await assignee.patch(
        decide_url,
        json={"decision": "approve", "decisionNote": "looks good"},
        headers=decide_headers,
    )
    assert decided.status_code == 200, decided.text
    decided_replay = await assignee.patch(
        decide_url,
        json={"decision": "approve", "decision_note": "looks good"},
        headers=decide_headers,
    )
    assert decided_replay.status_code == 200, decided_replay.text
    assert decided_replay.json() == decided.json()

    async with env.factory() as session:
        with pytest.raises(OperationReplay) as decide_non_http:
            await prepare_application_operation(
                session,
                action="collaboration.task.decide",
                actor_user_id=assignee_id,
                project_public_id=project,
                resources={"task_id": str(task_id)},
                payload={"decision": "approve", "decision_note": "looks good"},
                expected_model_revision=decide_revision,
                idempotency_key=decide_key,
            )
        await session.rollback()
    assert decide_non_http.value.status_code == 200
    assert json.loads(decide_non_http.value.body) == decided.json()

    changed_decision = await assignee.patch(
        decide_url,
        json={"decision": "reject"},
        headers=decide_headers,
    )
    assert changed_decision.status_code == 409, changed_decision.text
    assert changed_decision.json()["detail"]["code"] == "idempotency_conflict"

    async with env.factory() as session:
        project_row = await _project_row(session, project)
        tasks = (
            await session.execute(
                select(CollaborationTaskModel).where(
                    CollaborationTaskModel.project_id == project_row.id
                )
            )
        ).scalars().all()
        receipts = (
            await session.execute(
                select(OperationReceiptModel).where(
                    OperationReceiptModel.operation_id.in_(
                        [
                            "collaboration.task.confirm_node",
                            "collaboration.task.confirm_nodes",
                            "collaboration.task.decide",
                        ]
                    )
                )
            )
        ).scalars().all()
    # 单条与批量各建一条任务，决策不再建任务；三次动作各一条回执，重放与冲突都不新增。
    assert len(tasks) == 2
    assert len(receipts) == 3
