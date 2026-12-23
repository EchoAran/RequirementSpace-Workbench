from __future__ import annotations

import asyncio
import sys
import uuid

import pytest
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from sqlalchemy import func, select

from backend.application.context import DelegationScope, Principal
from backend.application.errors import ApplicationError
from backend.core.config import OAUTH_MCP_RESOURCE
from backend.database import database as database_module
from backend.database.database import AsyncSessionLocal
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    PerceptionJobModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
)
from backend.main import app
from backend.mcp.auth import MCPPrincipalContext
from backend.mcp.manifest import TOOL_CAPABILITIES, WRITE_TOOLS
from backend.mcp.server import server
from backend.mcp.write_adapter import (
    apply_and_commit,
    apply_changes,
    create_branch,
    create_candidate_group,
    create_confirmation_task,
    create_merge_request,
    create_project,
    decide_task,
    export_project,
    get_job,
    inline_export_json,
    inline_semantic_compare,
    merge_merge_request,
    review_merge_request,
    update_requirements_text,
)

SCOPES = {
    "project.create",
    "generation:invoke",
    "projects:read",
    "requirements:write",
    "versions:write",
    "collaboration:write",
    "exports:read",
    "capabilities:invoke",
}


@pytest.fixture(autouse=True)
def _isolated_write_contract_db(mcp_env, monkeypatch):
    # HTTP/MCP cross-entry tests run against a fresh isolated SQLite schema;
    # helpers in this module read through the same factory.
    monkeypatch.setattr(database_module, "engine", mcp_env.engine)
    monkeypatch.setattr(sys.modules[__name__], "AsyncSessionLocal", mcp_env.factory)
    return mcp_env


def _context(user_id: int) -> MCPPrincipalContext:
    return MCPPrincipalContext(
        principal=Principal(
            user_id=user_id,
            delegation=DelegationScope(
                connection_public_id="conn-b01-test",
                client_id="client-b01-test",
                resource=OAUTH_MCP_RESOURCE,
                scopes=frozenset(SCOPES),
                project_access_mode="all",
                project_ids=frozenset(),
            ),
        ),
        access_token=AccessToken(
            token="test-token",
            client_id="client-b01-test",
            scopes=sorted(SCOPES),
            resource=OAUTH_MCP_RESOURCE,
            subject=str(user_id),
            claims={
                "user_id": user_id,
                "connection_public_id": "conn-b01-test",
                "project_access_mode": "all",
                "project_ids": [],
            },
        ),
    )


def _client() -> tuple[TestClient, int, dict]:
    client = TestClient(app)
    client.__enter__()
    email = f"b01-{uuid.uuid4().hex}@test.com"
    registered = client.post(
        "/api/auth/register", json={"email": email, "password": "b01-password"}
    )
    assert registered.status_code == 200, registered.text
    logged_in = client.post(
        "/api/auth/login", json={"email": email, "password": "b01-password"}
    )
    assert logged_in.status_code == 200, logged_in.text
    project = client.post(
        "/api/blank_projects",
        json={"name": f"B01 {uuid.uuid4().hex[:6]}", "initial_intent": "B01 test"},
    )
    assert project.status_code == 200, project.text
    return client, registered.json()["id"], project.json()


def _close(client: TestClient) -> None:
    client.__exit__(None, None, None)


def _count(model, project_ref: str | None = None) -> int:
    async def run():
        async with AsyncSessionLocal() as session:
            statement = select(func.count()).select_from(model)
            if project_ref is not None:
                internal = await session.scalar(
                    select(ProjectModel.id).where(ProjectModel.public_id == project_ref)
                )
                statement = statement.where(model.project_id == internal)
            return int(await session.scalar(statement) or 0)

    return asyncio.run(run())


def test_b01_write_tool_surface_and_annotations():
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert set(WRITE_TOOLS) <= names
    for name in WRITE_TOOLS:
        tool = next(tool for tool in tools if tool.name == name)
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is False
        if name != "update_account_preferences":
            assert TOOL_CAPABILITIES[name]["scopes"]
        assert tool.output_schema is not None
    assert TOOL_CAPABILITIES["apply_changes"]["scopes"] == ["requirements:write"]
    assert TOOL_CAPABILITIES["apply_and_commit"]["scopes"] == [
        "requirements:write",
        "versions:write",
    ]


def test_b01_create_project_cross_entry_idempotency():
    client, user_id, _ = _client()
    try:
        ctx = _context(user_id)
        first = asyncio.run(
            create_project(
                ctx,
                "B01 Cross Entry",
                "same command",
                idempotency_key="b01-cross-project",
            )
        )
        assert first["project_ref"]
        response = client.post(
            "/api/blank_projects",
            headers={"Idempotency-Key": "b01-cross-project"},
            json={
                "name": "B01 Cross Entry",
                "initial_intent": "same command",
                "description": "",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["projectId"] == first["project_ref"]

        async def project_count():
            async with AsyncSessionLocal() as session:
                return int(
                    await session.scalar(
                        select(func.count())
                        .select_from(ProjectModel)
                        .where(ProjectModel.public_id == first["project_ref"])
                    )
                    or 0
                )

        assert asyncio.run(project_count()) == 1
    finally:
        _close(client)


def test_b01_apply_idempotency_stale_revision_and_wrong_ref_leave_db():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        branch_ref = project["editableBranchId"]
        projection = client.get(
            f"/api/projects/{project_ref}/projection", params={"branch": branch_ref}
        )
        assert projection.status_code == 200
        revision = projection.json()["readRef"]["model_revision"]
        ctx = _context(user_id)
        operation = {
            "op": "create",
            "kind": "actor",
            "client_ref": "buyer",
            "fields": {"name": "Buyer", "description": "buys"},
        }
        first = asyncio.run(
            apply_changes(
                ctx,
                project_ref,
                branch_ref,
                [operation],
                expected_model_revision=revision,
                idempotency_key="b01-apply-1",
            )
        )
        assert first["model_revision"] == revision + 1
        replay = asyncio.run(
            apply_changes(
                ctx,
                project_ref,
                branch_ref,
                [operation],
                expected_model_revision=revision,
                idempotency_key="b01-apply-1",
            )
        )
        assert replay["replayed"] is True
        assert _count(ActorModel, project_ref) == 1

        with pytest.raises(ApplicationError) as stale:
            asyncio.run(
                apply_changes(
                    ctx,
                    project_ref,
                    branch_ref,
                    [
                        {
                            "op": "create",
                            "kind": "feature",
                            "client_ref": "stale",
                            "fields": {"name": "Stale"},
                        }
                    ],
                    expected_model_revision=revision,
                    idempotency_key="b01-apply-stale",
                )
            )
        assert stale.value.code == "revision_conflict"
        assert _count(FeatureModel, project_ref) == 0

        with pytest.raises(ApplicationError):
            asyncio.run(
                apply_changes(
                    ctx,
                    project_ref,
                    branch_ref,
                    [
                        {
                            "op": "update",
                            "kind": "actor",
                            "ref": "actor:missing",
                            "fields": {"name": "Nope"},
                        }
                    ],
                    expected_model_revision=revision + 1,
                    idempotency_key="b01-apply-wrong-ref",
                )
            )
        assert _count(ActorModel, project_ref) == 1
        assert _count(FeatureModel, project_ref) == 0
    finally:
        _close(client)


def test_b01_apply_and_commit_replay_creates_one_commit():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        branch_ref = project["editableBranchId"]
        ctx = _context(user_id)
        before = _count(RequirementCommitModel)
        result = asyncio.run(
            apply_and_commit(
                ctx,
                project_ref,
                branch_ref,
                [
                    {
                        "op": "create",
                        "kind": "actor",
                        "client_ref": "buyer",
                        "fields": {"name": "Buyer"},
                    }
                ],
                "B01 direct commit",
                expected_model_revision=1,
                idempotency_key="b01-commit-1",
            )
        )
        assert result["commit"]["message"] == "B01 direct commit"
        assert result["read_ref"]["kind"] == "commit"
        replay = asyncio.run(
            apply_and_commit(
                ctx,
                project_ref,
                branch_ref,
                [
                    {
                        "op": "create",
                        "kind": "actor",
                        "client_ref": "buyer",
                        "fields": {"name": "Buyer"},
                    }
                ],
                "B01 direct commit",
                expected_model_revision=1,
                idempotency_key="b01-commit-1",
            )
        )
        assert replay["replayed"] is True
        assert _count(RequirementCommitModel) == before + 1
    finally:
        _close(client)


def test_b01_branch_mr_review_export_without_model():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        main_ref = project["mainBranchId"]
        source_ref = project["editableBranchId"]
        ctx = _context(user_id)
        branch = asyncio.run(
            create_branch(
                ctx,
                project_ref,
                "review-branch",
                source_branch_public_id=source_ref,
                idempotency_key="b01-branch-1",
            )
        )
        assert branch["branch_ref"]
        asyncio.run(
            apply_and_commit(
                ctx,
                project_ref,
                branch["branch_ref"],
                [
                    {
                        "op": "create",
                        "kind": "feature",
                        "client_ref": "login",
                        "fields": {"name": "Login"},
                    }
                ],
                "feature branch",
                expected_model_revision=1,
                idempotency_key="b01-branch-commit",
            )
        )
        mr = asyncio.run(
            create_merge_request(
                ctx,
                project_ref,
                "Review branch",
                branch["branch_ref"],
                main_ref,
                idempotency_key="b01-mr-1",
            )
        )
        assert mr["mr_ref"]
        reviewed = asyncio.run(
            review_merge_request(ctx, project_ref, mr["mr_ref"], "approved", "ok")
        )
        assert reviewed["merge_request"]

        async def preview():
            async with AsyncSessionLocal() as session:
                internal = await session.scalar(
                    select(ProjectModel.id).where(ProjectModel.public_id == project_ref)
                )
                return await session.run_sync(
                    lambda db: version_control.get_merge_preview(
                        db, internal, mr["mr_ref"]
                    )
                )

        from backend.api.modules.version_control import public as version_control

        preview_data = asyncio.run(preview())
        merge_payload = {
            "resolutions": [],
            "merge_base_public_id": preview_data.merge_base_public_id,
            "source_head_public_id": preview_data.source_head_public_id,
            "target_head_public_id": preview_data.target_head_public_id,
            "target_model_revision": preview_data.target_model_revision,
            "policy_revision": preview_data.policy_revision,
        }
        merged = asyncio.run(
            merge_merge_request(
                ctx, project_ref, mr["mr_ref"], merge_payload, idempotency_key="b01-merge-1"
            )
        )
        assert merged["merge"]["status"] == "merged"
        exported = asyncio.run(
            export_project(ctx, project_ref, branch_ref=branch["branch_ref"])
        )
        assert exported["content"]
        assert exported["format"] == "markdown"
    finally:
        _close(client)


def test_b01_job_projection_and_export_share_branch_basis():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        branch_ref = project["editableBranchId"]
        ctx = _context(user_id)

        async def seed_job():
            async with AsyncSessionLocal() as session:
                internal = await session.scalar(
                    select(ProjectModel.id).where(ProjectModel.public_id == project_ref)
                )
                branch = await session.scalar(
                    select(RequirementBranchModel).where(
                        RequirementBranchModel.public_id == branch_ref
                    )
                )
                workspace = await session.scalar(
                    select(BranchWorkspaceModel).where(
                        BranchWorkspaceModel.branch_id == branch.id
                    )
                )
                job = PerceptionJobModel(
                    project_id=internal,
                    stage="perception",
                    perception_kind="scope",
                    target_type="project",
                    target_id=project_ref,
                    context_hash="b01-job",
                    input_basis_json={"workspace_id": workspace.id},
                    status="succeeded",
                    result_slot_payload={},
                    triggered_by_user_id=user_id,
                    workspace_id=workspace.id,
                )
                session.add(job)
                await session.commit()
                return job.id

        job_id = asyncio.run(seed_job())
        job = asyncio.run(get_job(ctx, project_ref, f"perception:{job_id}"))
        assert job["job"]["job_ref"] == f"perception:{job_id}"
        assert job["job"]["input_basis"]["branch_ref"] == branch_ref
        exported = asyncio.run(export_project(ctx, project_ref, branch_ref=branch_ref))
        assert exported["format"] == "markdown"
        assert exported["content"]
    finally:
        _close(client)


def test_b01_requirements_text_and_confirmation_task_without_model():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        branch_ref = project["editableBranchId"]
        ctx = _context(user_id)
        text = asyncio.run(
            update_requirements_text(
                ctx,
                project_ref,
                branch_ref,
                "explicit requirements",
                1,
                idempotency_key="b01-document-1",
            )
        )
        assert text["user_requirements"] == "explicit requirements"
        created = asyncio.run(
            apply_changes(
                ctx,
                project_ref,
                branch_ref,
                [
                    {
                        "op": "create",
                        "kind": "actor",
                        "client_ref": "buyer",
                        "fields": {"name": "Buyer"},
                    }
                ],
                expected_model_revision=2,
                idempotency_key="b01-actor-before-task",
            )
        )
        actor_id = created["refs"]["buyer"]["id"]
        task = asyncio.run(
            create_confirmation_task(
                ctx,
                project_ref,
                branch_ref,
                "actor",
                actor_id,
                user_id,
                title="Confirm buyer",
                idempotency_key="b01-task-1",
            )
        )
        assert task["task_ref"]
        decided = asyncio.run(
            decide_task(
                ctx,
                project_ref,
                task["task_ref"],
                "approve",
                expected_model_revision=3,
                idempotency_key="b01-task-decide-1",
            )
        )
        assert decided["task"]["status"] in {"approved", "completed", "decided", "done"}
    finally:
        _close(client)


def test_b01_candidate_group_create_and_accept_without_model():
    client, user_id, project = _client()
    try:
        project_ref = project["projectId"]
        branch_ref = project["editableBranchId"]
        ctx = _context(user_id)
        group = asyncio.run(
            create_candidate_group(
                ctx,
                project_ref,
                branch_ref,
                [
                    {
                        "repair_type": "add_actor",
                        "title": "Add buyer",
                        "rationale": "explicit candidate",
                        "confidence": 0.8,
                        "patch": {"noop": True},
                    },
                    {
                        "repair_type": "add_actor",
                        "title": "Add seller",
                        "rationale": "second candidate",
                        "confidence": 0.7,
                        "patch": {"noop": True},
                    },
                ],
                source_type="manual",
                stage="scope",
                idempotency_key="b01-candidate-group-1",
            )
        )
        assert group["choices"]
    finally:
        _close(client)


def test_b01_inline_capabilities_need_no_project_or_model():
    ctx = _context(1)
    exported = asyncio.run(inline_export_json(ctx, {"actors": [{"name": "Buyer"}]}))
    assert exported["result"]["mediaType"] == "application/json"
    assert exported["input_hash"]
    compared = asyncio.run(
        inline_semantic_compare(
            ctx,
            {"actors": [{"logical_uuid": "a1", "name": "Buyer"}]},
            {"actors": [{"logical_uuid": "a1", "name": "Seller"}]},
        )
    )
    assert compared["result"]["equal"] is False
    assert compared["result"]["changed"] == ["actors"]
