"""A02-02～A02-07：修订、幂等回执、活动事件与共享写入协议的真实隔离数据库证据。

所有用例都绑定到 ``tmp_path`` 下的独立 SQLite 文件库（引擎连接同样参与项目
全局的显式 BEGIN / WAL 配置），不使用 ``:memory:``，也不读写用户运行库。
"""

import asyncio
import json
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.application.capabilities import NODE_STATUS_UPDATE
from backend.application.errors import ApplicationError
from backend.application.executor import ApplicationExecutor
from backend.application.operations import (
    OperationReplay,
    OperationState,
    prepare_application_operation,
)
from backend.core.generators.actors_generator import ActorsGenerator, ActorsGeneratorInput
from backend.database import database as database_module
from backend.database.database import ProtocolAsyncSession
from backend.database.model import (
    ActivityEventModel,
    ActorModel,
    AuditLogModel,
    Base,
    BranchWorkspaceModel,
    FeatureModel,
    GenerativeDraftModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.main import app


@dataclass
class WorkspaceState:
    project_db_id: int
    project_public_id: str
    branch_public_id: str
    workspace_id: int
    model_revision: int
    activity_sequence: int
    head_commit_id: int | None


class _FakeLLMHandler:
    def __init__(self) -> None:
        self.calls = []

    async def call_llm(self, prompt, query="", print_log=True, protected_inputs=()):
        self.calls.append({"prompt": prompt, "query": query})
        return json.dumps({"actors": [{"name": "Hidden", "description": "generated"}]})


@pytest.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'a02.db'}",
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

    yield SimpleNamespace(
        engine=engine,
        factory=session_factory,
        make_client=make_client,
    )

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


async def create_branch(client: AsyncClient, project_public_id: str, name: str) -> dict:
    response = await client.post(
        f"/api/projects/{project_public_id}/branches",
        json={"name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def load_workspace(
    factory,
    project_public_id: str,
    branch_name: str,
) -> WorkspaceState:
    async with factory() as session:
        row = (
            await session.execute(
                select(ProjectModel, RequirementBranchModel, BranchWorkspaceModel)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.project_id == ProjectModel.id,
                )
                .join(
                    BranchWorkspaceModel,
                    BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
                )
                .where(
                    ProjectModel.public_id == project_public_id,
                    RequirementBranchModel.name == branch_name,
                )
            )
        ).one()
        project, branch, workspace = row
        return WorkspaceState(
            project_db_id=project.id,
            project_public_id=project.public_id,
            branch_public_id=branch.public_id,
            workspace_id=workspace.id,
            model_revision=workspace.model_revision,
            activity_sequence=workspace.activity_sequence,
            head_commit_id=branch.head_commit_id,
        )


async def add_feature(factory, state: WorkspaceState, name: str) -> int:
    async with factory() as session:
        feature = FeatureModel(
            project_id=state.project_db_id,
            workspace_id=state.workspace_id,
            name=name,
            description="",
        )
        session.add(feature)
        await session.commit()
        return feature.id


async def hydrate(client: AsyncClient, project_public_id: str, branch: str) -> dict:
    response = await client.get(
        f"/api/projects/{project_public_id}/hydrate",
        params={"branch": branch},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def count(factory, model) -> int:
    async with factory() as session:
        return (
            await session.execute(select(func.count()).select_from(model))
        ).scalar_one()


async def workspace_events(factory, workspace_id: int) -> list[ActivityEventModel]:
    async with factory() as session:
        return list(
            (
                await session.execute(
                    select(ActivityEventModel)
                    .where(
                        ActivityEventModel.scope_type == "workspace",
                        ActivityEventModel.scope_id == workspace_id,
                    )
                    .order_by(ActivityEventModel.sequence)
                )
            )
            .scalars()
            .all()
        )


async def _start(env, owner_id: int, project_public_id: str, branch: str):
    client = env.make_client()
    owner_id = await register(client, f"{project_public_id}-owner@example.com")
    project_public_id = await create_project(client, f"Project {project_public_id}")
    await create_branch(client, project_public_id, branch)
    state = await load_workspace(env.factory, project_public_id, branch)
    return client, owner_id, project_public_id, state


async def test_write_returns_revision_and_cursor_without_duplicate_counts(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "revision-count", "a02/feature"
    )
    assert state.model_revision == 1
    assert state.activity_sequence == 1

    first_feature = await add_feature(env.factory, state, "Feature one")
    second_feature = await add_feature(env.factory, state, "Feature two")

    before = await hydrate(client, project_public_id, "a02/feature")
    assert before["modelRevision"] == 1
    assert before["activityCursor"] == f"workspace:{state.branch_public_id}:1"
    assert before["headCommitPublicId"] is not None
    repeated_read = await hydrate(client, project_public_id, "a02/feature")
    assert repeated_read["modelRevision"] == before["modelRevision"]
    assert repeated_read["activityCursor"] == before["activityCursor"]

    batch = await client.patch(
        f"/api/projects/{project_public_id}/node-status/batch",
        params={"branch": "a02/feature"},
        headers={"X-Model-Revision": "1", "Idempotency-Key": "a02-batch"},
        json={
            "nodes": [
                {
                    "node_kind": "feature",
                    "node_id": first_feature,
                    "confirmation_status": "confirmed",
                },
                {
                    "node_kind": "feature",
                    "node_id": second_feature,
                    "confirmation_status": "confirmed",
                },
            ],
            "confirmation_status": "confirmed",
        },
    )
    assert batch.status_code == 200, batch.text
    assert batch.headers["X-Model-Revision"] == "2"

    after_batch = await load_workspace(env.factory, project_public_id, "a02/feature")
    assert after_batch.model_revision == 2
    assert after_batch.activity_sequence == 2

    events = await workspace_events(env.factory, state.workspace_id)
    assert [item.sequence for item in events] == [1, 2]
    assert events[1].requires_projection is True
    assert events[1].audit_log_id is not None
    assert events[1].resource_refs
    assert all(
        set(ref) <= {"table", "change", "id", "logical_uuid"}
        for ref in events[1].resource_refs
    )
    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert len(receipts) == 1
    # 资源范围使用不变的分支 public_id，分支名只是输入别名。
    assert receipts[0].resource_scope == (
        f"project={project_public_id};branch={state.branch_public_id}"
    )
    assert receipts[0].response_status == 200
    assert events[1].receipt_id == receipts[0].id

    single = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/feature"},
        headers={"X-Model-Revision": "2", "Idempotency-Key": "a02-single"},
        json={
            "node_kind": "feature",
            "node_id": first_feature,
            "confirmation_status": "ai_assumption",
        },
    )
    assert single.status_code == 200, single.text
    assert single.headers["X-Model-Revision"] == "3"

    after_single = await load_workspace(env.factory, project_public_id, "a02/feature")
    assert after_single.model_revision == 3
    assert after_single.activity_sequence == 3

    feed = await client.get(
        f"/api/projects/{project_public_id}/activity",
        params={"branch": "a02/feature", "after": before["activityCursor"]},
    )
    assert feed.status_code == 200, feed.text
    payload = feed.json()
    assert [item["sequence"] for item in payload["events"]] == [2, 3]
    assert payload["nextCursor"] == f"workspace:{state.branch_public_id}:3"
    assert payload["modelRevision"] == 3


async def test_reads_and_candidate_save_do_not_bump_model_revision(env):
    client, owner_id, project_public_id, state = await _start(
        env, 0, "candidate-scope", "a02/candidate"
    )
    await hydrate(client, project_public_id, "a02/candidate")
    await hydrate(client, project_public_id, "a02/candidate")
    branches = await client.get(f"/api/projects/{project_public_id}/branches")
    assert branches.status_code == 200, branches.text

    async with env.factory() as session:
        operation = OperationState(
            method="POST",
            path=f"/api/projects/{project_public_id}/generative-drafts",
            operation_id="draft.save",
            scope_project_id=project_public_id,
            actor_user_id=owner_id,
        )
        session.info["operation"] = operation
        session.add(
            GenerativeDraftModel(
                owner_user_id=owner_id,
                project_id=state.project_db_id,
                draft_id="a02-candidate-draft",
                draft_type="actor",
                payload={"name": "candidate"},
            )
        )
        await session.commit()

    after = await load_workspace(env.factory, project_public_id, "a02/candidate")
    assert after.model_revision == state.model_revision == 1
    assert after.activity_sequence == state.activity_sequence == 1

    async with env.factory() as session:
        project = await session.get(ProjectModel, state.project_db_id)
        project_events = list(
            (
                await session.execute(
                    select(ActivityEventModel).where(
                        ActivityEventModel.scope_type == "project",
                        ActivityEventModel.scope_id == state.project_db_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert project.activity_sequence == 1
    assert len(project_events) == 1
    assert project_events[0].requires_projection is False
    assert project_events[0].event_type == "draft.save"

    hydration_after = await hydrate(client, project_public_id, "a02/candidate")
    assert hydration_after["modelRevision"] == 1
    assert hydration_after["activityCursor"] == f"workspace:{state.branch_public_id}:1"


async def test_head_commit_change_does_not_bump_model_revision(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "head-only", "a02/head"
    )
    before = await hydrate(client, project_public_id, "a02/head")
    head_public_id = before["headCommitPublicId"]
    assert head_public_id is not None

    commit = await client.post(
        f"/api/projects/{project_public_id}/commits",
        params={"branch": "a02/head"},
        json={
            "message": "snapshot without model change",
            "expected_head_commit_public_id": head_public_id,
            "expected_model_revision": 1,
        },
    )
    assert commit.status_code == 201, commit.text
    new_head_public_id = commit.json()["public_id"]
    assert new_head_public_id != head_public_id

    after = await load_workspace(env.factory, project_public_id, "a02/head")
    assert after.model_revision == 1
    assert after.activity_sequence == 1
    assert after.head_commit_id != state.head_commit_id

    hydration = await hydrate(client, project_public_id, "a02/head")
    assert hydration["modelRevision"] == 1
    assert hydration["headCommitPublicId"] == new_head_public_id

    async with env.factory() as session:
        project = await session.get(ProjectModel, state.project_db_id)
        events = list(
            (
                await session.execute(
                    select(ActivityEventModel).where(
                        ActivityEventModel.scope_type == "project",
                        ActivityEventModel.scope_id == state.project_db_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert project.activity_sequence == 1
    assert len(events) == 1
    assert events[0].event_type == "version.commit.create"
    assert events[0].requires_projection is False
    assert events[0].workspace_id is None


def test_initialization_context_is_scoped_to_one_action():
    from backend.tests.support.operations import initialization_write

    class _Session:
        def __init__(self):
            self.info = {}

    db = _Session()
    with initialization_write(db, operation_id="branch.create"):
        assert db.info.get("operation") is not None
        assert db.info["operation"].write_basis == "initialization"
    # 动作结束后不残留，下一用户命令不能复用初始化依据。
    assert db.info.get("operation") is None


def test_branch_target_resolution_follows_each_action_input_contract():
    from backend.application.actions import _branch_ref

    inputs = {"body": {"branch_ref": "feature-a"}, "query": {"branch": "query-b"}}
    # 未声明正文 branch_ref 的 CRUD：被 DTO 忽略的字段不得改变目标。
    assert _branch_ref(inputs) == "query-b"
    # revert 的命令合同确以正文优先。
    assert _branch_ref(inputs, body_supported=True) == "feature-a"
    assert _branch_ref({"body": {}, "query": {"branch": "query-b"}}) == "query-b"
    assert _branch_ref({"body": {}, "query": {}}) is None


async def test_same_base_revision_http_conflict_contract(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "stale-revision", "a02/stale"
    )
    first_feature = await add_feature(env.factory, state, "Feature one")
    second_feature = await add_feature(env.factory, state, "Feature two")

    accepted = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/stale"},
        headers={"X-Model-Revision": "1"},
        json={
            "node_kind": "feature",
            "node_id": first_feature,
            "confirmation_status": "confirmed",
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.headers["X-Model-Revision"] == "2"

    rejected = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/stale"},
        headers={"X-Model-Revision": "1"},
        json={
            "node_kind": "feature",
            "node_id": second_feature,
            "confirmation_status": "confirmed",
        },
    )
    assert rejected.status_code == 409, rejected.text
    detail = rejected.json()["detail"]
    assert detail["code"] == "revision_conflict"
    assert detail["workspace_id"] == state.workspace_id
    assert detail["current_model_revision"] == 2

    after = await load_workspace(env.factory, project_public_id, "a02/stale")
    assert after.model_revision == 2
    async with env.factory() as session:
        untouched = await session.get(FeatureModel, second_feature)
        assert untouched.confirmation_status == "ai_assumption"


async def test_concurrent_writes_on_same_revision_serialized_by_database(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "concurrent", "a02/concurrent"
    )

    async def attempt(name: str):
        async with env.factory() as session:
            operation = OperationState(
                method="PATCH",
                path=f"/api/projects/{project_public_id}/node-status",
                operation_id="patch.update_node_status",
                scope_project_id=project_public_id,
                branch_ref="a02/concurrent",
                expected_model_revision=1,
                actor_user_id=owner_id,
            )
            session.info["operation"] = operation
            session.add(
                FeatureModel(
                    project_id=state.project_db_id,
                    workspace_id=state.workspace_id,
                    name=name,
                    description="",
                )
            )
            try:
                await session.commit()
                return {"outcome": "ok", "revision": operation.model_revision}
            except ApplicationError as error:
                await session.rollback()
                return {
                    "outcome": "conflict",
                    "code": error.code,
                    "detail": error.detail,
                }

    results = await asyncio.gather(attempt("Concurrent A"), attempt("Concurrent B"))
    winners = [item for item in results if item["outcome"] == "ok"]
    conflicts = [item for item in results if item["outcome"] == "conflict"]
    assert len(winners) == 1
    assert len(conflicts) == 1
    assert winners[0]["revision"] == 2
    assert conflicts[0]["code"] == "revision_conflict"
    assert conflicts[0]["detail"]["current_model_revision"] == 2
    assert conflicts[0]["detail"]["workspace_id"] == state.workspace_id

    async with env.factory() as session:
        features = list(
            (
                await session.execute(
                    select(FeatureModel).where(
                        FeatureModel.workspace_id == state.workspace_id,
                        FeatureModel.name.in_(["Concurrent A", "Concurrent B"]),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(features) == 1

    after = await load_workspace(env.factory, project_public_id, "a02/concurrent")
    assert after.model_revision == 2
    events = await workspace_events(env.factory, state.workspace_id)
    assert [item.sequence for item in events] == [1, 2]
    assert events[1].requires_projection is True


async def test_mid_commit_failure_rolls_back_all_artifacts(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "mid-failure", "a02/failure"
    )
    baseline_events = await count(env.factory, ActivityEventModel)
    baseline_audits = await count(env.factory, AuditLogModel)
    baseline_receipts = await count(env.factory, OperationReceiptModel)

    def _fail_commit(_session):
        raise RuntimeError("injected commit failure")

    async def write(session, name: str) -> None:
        operation = OperationState(
            method="POST",
            path=f"/api/projects/{project_public_id}/node-status",
            operation_id="post.write",
            scope_project_id=project_public_id,
            branch_ref="a02/failure",
            idempotency_key="a02-mid-failure",
            request_hash="a02-mid-failure-hash",
            expected_model_revision=1,
            actor_user_id=owner_id,
        )
        operation.response_status = 200
        operation.response_media_type = "application/json"
        operation.response_body = '{"success":true}'
        session.info["operation"] = operation
        session.add(
            FeatureModel(
                project_id=state.project_db_id,
                workspace_id=state.workspace_id,
                name=name,
                description="",
            )
        )
        session.add(
            AuditLogModel(
                project_id=state.project_db_id,
                action_type="a02.mid_failure",
                summary=name,
                actor_user_id=owner_id,
            )
        )

    event.listen(Session, "before_commit", _fail_commit)
    try:
        async with env.factory() as session:
            await write(session, "Failed write")
            with pytest.raises(RuntimeError):
                await session.commit()
            await session.rollback()
    finally:
        event.remove(Session, "before_commit", _fail_commit)

    after_failure = await load_workspace(env.factory, project_public_id, "a02/failure")
    assert after_failure.model_revision == 1
    assert after_failure.activity_sequence == 1
    assert await count(env.factory, ActivityEventModel) == baseline_events
    assert await count(env.factory, AuditLogModel) == baseline_audits
    assert await count(env.factory, OperationReceiptModel) == baseline_receipts
    async with env.factory() as session:
        assert (
            await session.execute(
                select(FeatureModel).where(FeatureModel.name == "Failed write")
            )
        ).scalar_one_or_none() is None

    async with env.factory() as session:
        await write(session, "Retried write")
        await session.commit()

    after_retry = await load_workspace(env.factory, project_public_id, "a02/failure")
    assert after_retry.model_revision == 2
    assert after_retry.activity_sequence == 2
    events = await workspace_events(env.factory, state.workspace_id)
    assert [item.sequence for item in events] == [1, 2]
    assert events[1].requires_projection is True
    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert len(receipts) == 1
    assert events[1].receipt_id == receipts[0].id


async def test_idempotent_replay_and_payload_conflict(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "idempotent", "a02/idempotent"
    )
    feature_id = await add_feature(env.factory, state, "Feature")

    headers = {"X-Model-Revision": "1", "Idempotency-Key": "a02-replay"}
    payload = {
        "node_kind": "feature",
        "node_id": feature_id,
        "confirmation_status": "confirmed",
    }
    first = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/idempotent"},
        headers=headers,
        json=payload,
    )
    assert first.status_code == 200, first.text
    assert first.headers["X-Model-Revision"] == "2"
    audits_after_first = await count(env.factory, AuditLogModel)

    replay = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/idempotent"},
        headers=headers,
        json=payload,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    assert await count(env.factory, AuditLogModel) == audits_after_first
    assert await count(env.factory, OperationReceiptModel) == 1
    after_replay = await load_workspace(env.factory, project_public_id, "a02/idempotent")
    assert after_replay.model_revision == 2
    assert after_replay.activity_sequence == 2

    conflict = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/idempotent"},
        headers=headers,
        json={
            "node_kind": "feature",
            "node_id": feature_id,
            "confirmation_status": "ai_assumption",
        },
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"
    async with env.factory() as session:
        stored = await session.get(FeatureModel, feature_id)
        assert stored.confirmation_status == "confirmed"
    unchanged = await load_workspace(env.factory, project_public_id, "a02/idempotent")
    assert unchanged.model_revision == 2
    assert unchanged.activity_sequence == 2


async def test_same_key_is_scoped_per_resource(env):
    owner = env.make_client()
    owner_id = await register(owner, "scope-owner@example.com")
    member = env.make_client()
    await register(member, "scope-member@example.com")
    first_project = await create_project(owner, "Scope one")
    second_project = await create_project(owner, "Scope two")

    headers = {"Idempotency-Key": "shared-key"}
    payload = {"email": "scope-member@example.com", "role": "editor"}
    first = await owner.post(
        f"/api/projects/{first_project}/members", headers=headers, json=payload
    )
    assert first.status_code == 200, first.text
    second = await owner.post(
        f"/api/projects/{second_project}/members", headers=headers, json=payload
    )
    assert second.status_code == 200, second.text

    async with env.factory() as session:
        receipts = list(
            (
                await session.execute(
                    select(OperationReceiptModel).order_by(OperationReceiptModel.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(receipts) == 2
    assert {receipt.idempotency_key for receipt in receipts} == {"shared-key"}
    assert {receipt.resource_scope for receipt in receipts} == {
        f"project={first_project}",
        f"project={second_project}",
    }

    first_namespace = OperationState(
        method="POST",
        path="/members",
        operation_id="member.add",
        resource_scope=f"project={first_project}",
        idempotency_key="shared-key",
        actor_user_id=owner_id,
    ).namespace_hash
    second_namespace = OperationState(
        method="POST",
        path="/members",
        operation_id="member.add",
        resource_scope=f"project={second_project}",
        idempotency_key="shared-key",
        actor_user_id=owner_id,
    ).namespace_hash
    assert first_namespace != second_namespace


async def test_replay_rechecks_current_permission(env):
    owner = env.make_client()
    await register(owner, "permission-owner@example.com")
    admin = env.make_client()
    await register(admin, "permission-admin@example.com")
    project_public_id = await create_project(owner, "Permission project")
    await create_branch(owner, project_public_id, "a02/permission")
    state = await load_workspace(env.factory, project_public_id, "a02/permission")
    feature_id = await add_feature(env.factory, state, "Feature")

    added = await owner.post(
        f"/api/projects/{project_public_id}/members",
        json={"email": "permission-admin@example.com", "role": "admin"},
    )
    assert added.status_code == 200, added.text
    member_id = added.json()["memberId"]

    headers = {"X-Model-Revision": "1", "Idempotency-Key": "a02-permission"}
    payload = {
        "node_kind": "feature",
        "node_id": feature_id,
        "confirmation_status": "confirmed",
    }
    accepted = await admin.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/permission"},
        headers=headers,
        json=payload,
    )
    assert accepted.status_code == 200, accepted.text

    removed = await owner.delete(
        f"/api/projects/{project_public_id}/members/{member_id}"
    )
    assert removed.status_code == 200, removed.text

    replay = await admin.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/permission"},
        headers=headers,
        json=payload,
    )
    assert replay.status_code == 404, replay.text

    after = await load_workspace(env.factory, project_public_id, "a02/permission")
    assert after.model_revision == 2
    assert after.activity_sequence == 2
    assert await count(env.factory, OperationReceiptModel) == 1


async def test_standalone_generation_creates_no_hidden_resources(env):
    models = [
        ProjectModel,
        RequirementBranchModel,
        BranchWorkspaceModel,
        OperationReceiptModel,
        ActivityEventModel,
        AuditLogModel,
        ActorModel,
        GenerativeDraftModel,
    ]
    baseline = {model.__tablename__: await count(env.factory, model) for model in models}

    generator = ActorsGenerator()
    generator._llm_handler = _FakeLLMHandler()
    result = await generator.generate(
        ActorsGeneratorInput(user_requirements="Standalone requirement")
    )

    assert result["actors"][0]["name"] == "Hidden"
    assert {
        model.__tablename__: await count(env.factory, model) for model in models
    } == baseline


async def test_model_write_without_expected_revision_is_rejected(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "revision-required", "a02/required"
    )
    feature_id = await add_feature(env.factory, state, "Feature")

    rejected = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/required"},
        headers={"Idempotency-Key": "a02-required"},
        json={
            "node_kind": "feature",
            "node_id": feature_id,
            "confirmation_status": "confirmed",
        },
    )
    assert rejected.status_code == 428, rejected.text
    assert rejected.json()["detail"]["code"] == "model_revision_required"

    after = await load_workspace(env.factory, project_public_id, "a02/required")
    assert after.model_revision == 1
    assert after.activity_sequence == 1
    assert await count(env.factory, OperationReceiptModel) == 0
    async with env.factory() as session:
        stored = await session.get(FeatureModel, feature_id)
        assert stored.confirmation_status == "ai_assumption"
        audit_types = list(
            (await session.execute(select(AuditLogModel.action_type))).scalars()
        )
    # A03 起建项本身也写审计：provisioned 在前，随后是分支创建。
    assert audit_types == ["project_provisioned", "create_branch"]


async def prepare_node_status(
    session,
    *,
    actor_user_id: int,
    project_public_id: str,
    branch_ref: str,
    feature_id: int,
    status: str = "confirmed",
    expected: int | None = 1,
    idempotency_key: str | None = None,
):
    return await prepare_application_operation(
        session,
        action=NODE_STATUS_UPDATE,
        actor_user_id=actor_user_id,
        project_public_id=project_public_id,
        branch_ref=branch_ref,
        payload={
            "node_kind": "feature",
            "node_id": feature_id,
            "confirmation_status": status,
        },
        expected_model_revision=expected,
        idempotency_key=idempotency_key,
    )


async def apply_node_status(session, feature_id: int, status: str = "confirmed") -> None:
    feature = await session.get(FeatureModel, feature_id)
    feature.confirmation_status = status


async def test_application_operation_records_receipt_without_http(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "app-receipt", "a02/app"
    )
    feature_id = await add_feature(env.factory, state, "Application feature")
    scope = f"project={project_public_id};branch={state.branch_public_id}"

    async with env.factory() as session:
        operation = await prepare_node_status(
            session,
            actor_user_id=owner_id,
            project_public_id=project_public_id,
            branch_ref="a02/app",
            feature_id=feature_id,
            idempotency_key="a02-app-key",
        )
        await apply_node_status(session, feature_id)
        session.add(
            AuditLogModel(
                project_id=state.project_db_id,
                action_type="node_status.update",
                summary="Application feature",
                actor_user_id=owner_id,
            )
        )
        operation.record_result({"saved": True})
        await session.commit()

    assert operation.model_revision == 2
    assert operation.activity_cursor == f"workspace:{state.branch_public_id}:2"
    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert len(receipts) == 1
    assert receipts[0].resource_scope == scope
    assert receipts[0].operation_id == NODE_STATUS_UPDATE
    assert receipts[0].model_revision == 2
    assert json.loads(receipts[0].response_body) == {"saved": True}

    # 重放在业务执行之前命中：不写模型、不重复审计，并保留首次提交的版本元数据。
    async with env.factory() as session:
        with pytest.raises(OperationReplay) as replay:
            await prepare_node_status(
                session,
                actor_user_id=owner_id,
                project_public_id=project_public_id,
                branch_ref="a02/app",
                feature_id=feature_id,
                idempotency_key="a02-app-key",
            )
        await session.rollback()
    assert replay.value.status_code == 200
    assert replay.value.model_revision == 2
    assert json.loads(replay.value.body) == {"saved": True}

    async with env.factory() as session:
        with pytest.raises(ApplicationError) as conflict:
            await prepare_node_status(
                session,
                actor_user_id=owner_id,
                project_public_id=project_public_id,
                branch_ref="a02/app",
                feature_id=feature_id,
                status="rejected",
                idempotency_key="a02-app-key",
            )
        await session.rollback()
    assert conflict.value.code == "idempotency_conflict"

    async with env.factory() as session:
        stored = await session.get(FeatureModel, feature_id)
        audit_types = list(
            (await session.execute(select(AuditLogModel.action_type))).scalars()
        )
    assert stored.confirmation_status == "confirmed"
    assert audit_types.count("node_status.update") == 1
    after = await load_workspace(env.factory, project_public_id, "a02/app")
    assert after.model_revision == 2
    assert after.activity_sequence == 2
    assert await count(env.factory, OperationReceiptModel) == 1


async def test_same_idempotency_key_concurrent_writes_converge(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "same-key", "a02/same-key"
    )
    feature_id = await add_feature(env.factory, state, "Shared feature")
    audits_before = await count(env.factory, AuditLogModel)

    async def attempt():
        async with env.factory() as session:
            try:
                operation = await prepare_node_status(
                    session,
                    actor_user_id=owner_id,
                    project_public_id=project_public_id,
                    branch_ref="a02/same-key",
                    feature_id=feature_id,
                    idempotency_key="shared-app-key",
                )
            except OperationReplay as replay:
                await session.rollback()
                return {"outcome": "replay", "body": json.loads(replay.body)}
            await apply_node_status(session, feature_id)
            session.add(
                AuditLogModel(
                    project_id=state.project_db_id,
                    action_type="node_status.update",
                    summary="Shared feature",
                    actor_user_id=owner_id,
                )
            )
            operation.record_result({"name": "Shared"})
            try:
                await session.commit()
                return {"outcome": "ok", "body": {"name": "Shared"}}
            except OperationReplay as replay:
                await session.rollback()
                return {"outcome": "replay", "body": json.loads(replay.body)}
            except ApplicationError as error:
                await session.rollback()
                return {"outcome": "conflict", "code": error.code}

    results = await asyncio.gather(attempt(), attempt())
    assert [item["outcome"] for item in results].count("ok") == 1
    assert all(item.get("body") == {"name": "Shared"} for item in results)
    assert await count(env.factory, OperationReceiptModel) == 1
    assert await count(env.factory, AuditLogModel) == audits_before + 1
    after = await load_workspace(env.factory, project_public_id, "a02/same-key")
    assert after.model_revision == 2
    assert after.activity_sequence == 2


async def test_one_outer_operation_across_flushes_counts_once(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "flush-once", "a02/flush"
    )
    feature_id = await add_feature(env.factory, state, "Batch feature")
    async with env.factory() as session:
        operation = await prepare_node_status(
            session,
            actor_user_id=owner_id,
            project_public_id=project_public_id,
            branch_ref="a02/flush",
            feature_id=feature_id,
        )
        await apply_node_status(session, feature_id)
        await session.flush()
        session.add(
            FeatureModel(
                project_id=state.project_db_id,
                workspace_id=state.workspace_id,
                name="Second",
                description="",
            )
        )
        await session.flush()
        await session.commit()

    assert operation.model_revision == 2
    after = await load_workspace(env.factory, project_public_id, "a02/flush")
    assert after.model_revision == 2
    assert after.activity_sequence == 2
    events = await workspace_events(env.factory, state.workspace_id)
    assert [item.sequence for item in events] == [1, 2]


async def test_session_reuse_and_rollback_leave_no_protocol_state(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "session-reuse", "a02/reuse"
    )

    first_id = await add_feature(env.factory, state, "First feature")
    rolled_back_id = await add_feature(env.factory, state, "Rolled back feature")
    second_id = await add_feature(env.factory, state, "Second feature")

    async def start(session, expected: int, feature_id: int, status: str):
        return await prepare_node_status(
            session,
            actor_user_id=owner_id,
            project_public_id=project_public_id,
            branch_ref="a02/reuse",
            feature_id=feature_id,
            status=status,
            expected=expected,
        )

    async with env.factory() as session:
        await start(session, 1, first_id, "confirmed")
        await apply_node_status(session, first_id, "confirmed")
        await session.commit()

        rolled_back = await start(session, 2, rolled_back_id, "confirmed")
        await apply_node_status(session, rolled_back_id, "confirmed")
        await session.flush()
        await session.rollback()

        await start(session, 2, second_id, "confirmed")
        await apply_node_status(session, second_id, "confirmed")
        await session.commit()

    after = await load_workspace(env.factory, project_public_id, "a02/reuse")
    assert after.model_revision == 3
    assert after.activity_sequence == 3
    events = await workspace_events(env.factory, state.workspace_id)
    assert [item.sequence for item in events] == [1, 2, 3]
    async with env.factory() as session:
        names = list(
            (
                await session.execute(
                    select(FeatureModel.name)
                    .where(FeatureModel.workspace_id == state.workspace_id)
                    .order_by(FeatureModel.id)
                )
            ).scalars()
        )
    assert names == ["First feature", "Rolled back feature", "Second feature"]
    assert rolled_back.model_revision is None


async def test_staged_commits_do_not_duplicate_revision_or_receipt(env):
    _client, owner_id, project_public_id, state = await _start(
        env, 0, "staged", "a02/staged"
    )
    feature_id = await add_feature(env.factory, state, "Staged feature")
    async with env.factory() as session:
        operation = await prepare_node_status(
            session,
            actor_user_id=owner_id,
            project_public_id=project_public_id,
            branch_ref="a02/staged",
            feature_id=feature_id,
            idempotency_key="a02-staged-key",
        )
        executor = ApplicationExecutor(session)
        for index in range(3):
            session.add(
                GenerativeDraftModel(
                    owner_user_id=owner_id,
                    project_id=state.project_db_id,
                    draft_id=f"a02-stage-{index}",
                    draft_type="scope",
                    payload={"stage": index},
                )
            )
            await executor.commit_stage()
        # 阶段提交只能保存草稿/进度，不能提前落成功回执。
        assert await count(env.factory, OperationReceiptModel) == 0
        operation.record_result({"stages": 3})
        await session.commit()

    after = await load_workspace(env.factory, project_public_id, "a02/staged")
    assert after.model_revision == 1
    async with env.factory() as session:
        project_sequence = (
            await session.execute(
                select(ProjectModel.activity_sequence).where(
                    ProjectModel.id == state.project_db_id
                )
            )
        ).scalar_one()
        project_events = (
            await session.execute(
                select(ActivityEventModel).where(
                    ActivityEventModel.scope_type == "project",
                    ActivityEventModel.scope_id == state.project_db_id,
                )
            )
        ).scalars().all()
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert project_sequence == 3
    assert [item.sequence for item in project_events] == [1, 2, 3]
    assert all(item.requires_projection is False for item in project_events)
    assert len(receipts) == 1
    assert json.loads(receipts[0].response_body) == {"stages": 3}


async def test_branch_public_id_and_name_share_idempotency_namespace(env):
    client, _owner_id, project_public_id, state = await _start(
        env, 0, "branch-ref", "a02/branch-ref"
    )
    feature_id = await add_feature(env.factory, state, "Feature")
    payload = {
        "node_kind": "feature",
        "node_id": feature_id,
        "confirmation_status": "confirmed",
    }
    headers = {"X-Model-Revision": "1", "Idempotency-Key": "a02-branch-ref"}

    first = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": state.branch_public_id},
        headers=headers,
        json=payload,
    )
    assert first.status_code == 200, first.text

    replay = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/branch-ref"},
        headers=headers,
        json=payload,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    after = await load_workspace(env.factory, project_public_id, "a02/branch-ref")
    assert after.model_revision == 2
    assert after.activity_sequence == 2
    async with env.factory() as session:
        receipts = list(
            (await session.execute(select(OperationReceiptModel))).scalars().all()
        )
    assert len(receipts) == 1
    assert receipts[0].resource_scope == (
        f"project={project_public_id};branch={state.branch_public_id}"
    )
    assert receipts[0].operation_id == "node_status.update"

    # 分支改名只是别名变化：命名空间仍绑定不变的 public_id。
    renamed = await client.patch(
        f"/api/projects/{project_public_id}/branches/{state.branch_public_id}",
        json={"name": "a02/branch-renamed"},
    )
    assert renamed.status_code == 200, renamed.text

    replay_after_rename = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/branch-renamed"},
        headers=headers,
        json=payload,
    )
    assert replay_after_rename.status_code == 200, replay_after_rename.text
    assert replay_after_rename.json() == first.json()

    changed_payload = dict(payload, confirmation_status="ai_assumption")
    same_key_new_payload = await client.patch(
        f"/api/projects/{project_public_id}/node-status",
        params={"branch": "a02/branch-renamed"},
        headers=headers,
        json=changed_payload,
    )
    assert same_key_new_payload.status_code == 409, same_key_new_payload.text
    assert (
        same_key_new_payload.json()["detail"]["code"] == "idempotency_conflict"
    )
    after_rename = await load_workspace(
        env.factory, project_public_id, "a02/branch-renamed"
    )
    assert after_rename.model_revision == 2
    assert await count(env.factory, OperationReceiptModel) == 1


async def test_lifecycle_replay_recovers_identity_after_object_disappears(env):
    client, owner_id, project_public_id, state = await _start(
        env, 0, "lifecycle-identity", "lifecycle-branch"
    )

    rename_url = f"/api/projects/{project_public_id}/branches/lifecycle-branch"
    rename_headers = {"Idempotency-Key": "a02-lifecycle-rename"}
    rename_body = {"name": "lifecycle-renamed"}
    renamed = await client.patch(rename_url, headers=rename_headers, json=rename_body)
    assert renamed.status_code == 200, renamed.text

    # 名字别名已不存在：按回执中的规范身份恢复目标后重放，而不是 404。
    replayed_rename = await client.patch(
        rename_url, headers=rename_headers, json=rename_body
    )
    assert replayed_rename.status_code == 200, replayed_rename.text
    assert replayed_rename.json() == renamed.json()

    delete_url = f"/api/projects/{project_public_id}/branches/lifecycle-renamed"
    delete_headers = {"Idempotency-Key": "a02-lifecycle-delete"}
    deleted = await client.delete(delete_url, headers=delete_headers)
    assert deleted.status_code == 200, deleted.text

    # 对象彻底消失后，同一请求仍命中回执，不重新执行删除。
    replayed_delete = await client.delete(delete_url, headers=delete_headers)
    assert replayed_delete.status_code == 200, replayed_delete.text
    assert replayed_delete.json() == deleted.json()

    other_project = await create_project(client, "Other project for lifecycle replay")
    for method, alias, headers, payload in (
        ("PATCH", "lifecycle-branch", rename_headers, rename_body),
        ("DELETE", "lifecycle-renamed", delete_headers, None),
    ):
        unrelated = await client.request(
            method,
            f"/api/projects/{other_project}/branches/{alias}",
            headers=headers,
            json=payload,
        )
        assert unrelated.status_code == 404, unrelated.text

    async with env.factory() as session:
        receipts = list(
            (
                await session.execute(
                    select(OperationReceiptModel).order_by(OperationReceiptModel.id)
                )
            )
            .scalars()
            .all()
        )
        delete_audits = (
            await session.execute(
                select(func.count())
                .select_from(AuditLogModel)
                .where(AuditLogModel.action_type == "delete_branch")
            )
        ).scalar_one()
        remaining = (
            await session.execute(
                select(RequirementBranchModel.status).where(
                    RequirementBranchModel.public_id == state.branch_public_id
                )
            )
        ).scalar_one()

    assert len(receipts) == 2
    assert delete_audits == 1
    assert remaining == "deleted"
    # 回执保存请求别名与当时的归属事实；规范资源范围仍是不可变的 public_id。
    assert [receipt.resource_alias for receipt in receipts] == [
        "lifecycle-branch",
        "lifecycle-renamed",
    ]
    assert all(
        receipt.resource_owner_user_id == owner_id for receipt in receipts
    )
    assert receipts[0].resource_scope == (
        f"project={project_public_id};branch={state.branch_public_id}"
    )

    # A06 生命周期删除保留稳定名称与历史，新分支使用新名称。
    recreated = await create_branch(client, project_public_id, "lifecycle-recreated")
    assert recreated["public_id"] != state.branch_public_id
    recreated_url = (
        f"/api/projects/{project_public_id}/branches/{recreated['public_id']}"
    )
    deleted_again = await client.delete(
        recreated_url, headers={"Idempotency-Key": "a02-lifecycle-recreated"}
    )
    assert deleted_again.status_code == 200, deleted_again.text
    assert await count(env.factory, OperationReceiptModel) == 3


@pytest.mark.parametrize("branch_creator", [True, False])
async def test_deleted_branch_public_id_replay_checks_current_role(env, branch_creator):
    owner, _, project, _ = await _start(env, 0, "deleted-branch", "seed-branch")
    member = env.make_client()
    member_id = await register(member, "deleted-branch-admin@example.com")
    members_url = f"/api/projects/{project}/members"
    added = await owner.post(
        members_url,
        json={"email": "deleted-branch-admin@example.com", "role": "admin"},
    )
    assert added.status_code == 200, added.text
    branch = await create_branch(member if branch_creator else owner, project, "deleted")
    branch_id = branch["public_id"]
    url = f"/api/projects/{project}/branches/{branch_id}"
    key = "a02-deleted-public-id"
    headers = {"Idempotency-Key": key}
    deleted = await member.delete(url, headers=headers)
    assert deleted.status_code == 200, deleted.text
    demoted = await owner.patch(
        f"{members_url}/{added.json()['memberId']}",
        json={"role": "editor", "status": "active"},
    )
    assert demoted.status_code == 200, demoted.text
    event_count = await count(env.factory, ActivityEventModel)
    audit_count = await count(env.factory, AuditLogModel)

    replayed = await member.delete(url, headers=headers)
    async with env.factory() as session:
        expected_error = OperationReplay if branch_creator else ApplicationError
        with pytest.raises(expected_error) as direct:
            await prepare_application_operation(
                session,
                action="branch.delete",
                actor_user_id=member_id,
                project_public_id=project,
                resources={"branch_ref": branch_id.upper()},
                idempotency_key=key,
            )
    if branch_creator:
        assert replayed.status_code == 200, replayed.text
        assert replayed.json() == deleted.json()
        assert json.loads(direct.value.body) == deleted.json()
    else:
        assert replayed.status_code == 403, replayed.text
        assert direct.value.code == "branch_action_forbidden"
    missing = await member.delete(url, headers={"Idempotency-Key": "new-key"})
    # A06 lifecycle deletion keeps the row; non-responsible current role is denied
    # before resolving the deleted public id.
    assert missing.status_code == (404 if branch_creator else 403), missing.text
    assert await count(env.factory, ActivityEventModel) == event_count
    assert await count(env.factory, AuditLogModel) == audit_count
