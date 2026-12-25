"""B01 §16: cross-entry receipt shapes, canonical HTTP results and branch input.

The six shared write actions are exercised through the same formal HTTP response
models, status codes and receipt replay paths.  MCP first/replay stay on the
same stable summary fields; HTTP first/replay use the public response model.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import func, select

from backend.application.actions import ACTIONS
from backend.application.actions import ROUTE_ACTIONS
from backend.database.model import (
    ActivityEventModel,
    AuditLogModel,
    BranchWorkspaceModel,
    CollaborationTaskModel,
    MergeRequestModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
)
from backend.tests.project_lifecycle.helpers import provision
from backend.tests.mcp.test_capability_surface import ALL_SCOPES
from backend.tests.mcp.test_operation_protocol import (
    _mcp_call,
    _register_user,
    _tokens,
)

from backend.main import app


async def _http(
    mcp_env,
    ctx,
    method: str,
    path: str,
    *,
    json_body=None,
    headers=None,
):
    client = mcp_env.make_client()
    request_headers = dict(ctx["admin_api"]["headers"])
    request_headers.update(headers or {})
    return await client.request(
        method,
        path,
        params=None,
        json=json_body,
        headers=request_headers,
    )


async def _snapshot(mcp_env, project_id: str) -> dict:
    async with mcp_env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        assert project is not None
        workspaces = (
            await session.execute(
                select(BranchWorkspaceModel).where(
                    BranchWorkspaceModel.project_id == project.id
                )
            )
        ).scalars().all()
        counts = {}
        for name, model in (
            ("branches", RequirementBranchModel),
            ("workspaces", BranchWorkspaceModel),
            ("tasks", CollaborationTaskModel),
            ("mrs", MergeRequestModel),
            ("commits", RequirementCommitModel),
            ("audits", AuditLogModel),
            ("activities", ActivityEventModel),
        ):
            counts[name] = int(
                await session.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.project_id == project.id)
                )
            )
        counts["receipts"] = int(
            await session.scalar(select(func.count()).select_from(OperationReceiptModel))
        )
        return {
            **counts,
            "project_activity_sequence": int(project.activity_sequence or 0),
            "workspace_revision_sum": sum(
                int(ws.model_revision or 0) for ws in workspaces
            ),
            "workspace_activity_sum": sum(
                int(ws.activity_sequence or 0) for ws in workspaces
            ),
        }


def _delta(before: dict, after: dict) -> dict:
    return {key: after[key] - before[key] for key in before}


async def _base_project(mcp_env, ctx, name: str):
    response = await provision(ctx["owner"], name=name)
    assert response.status_code == 200, response.text
    body = response.json()
    project_id = body["projectId"]
    added = await ctx["owner"].post(
        f"/api/projects/{project_id}/members",
        json={"email": ctx["admin_email"], "role": "admin"},
    )
    assert added.status_code == 200, added.text
    return {
        "project_id": project_id,
        "editable": body["editableBranchId"],
        "main": body["mainBranchId"],
        "member_id": added.json()["memberId"],
    }


async def _revision(client, project_id: str, branch: str) -> int:
    response = await client.get(
        f"/api/projects/{project_id}/hydrate", params={"branch": branch}
    )
    assert response.status_code == 200, response.text
    return int(response.json()["modelRevision"])


async def _write_node(client, project_id: str, branch: str, kind: str, name: str):
    revision = await _revision(client, project_id, branch)
    response = await client.post(
        f"/api/projects/{project_id}/{kind}",
        params={"branch": branch},
        json={"name": name, "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code in {200, 201}, response.text
    return response.json()


async def _branch(client, project_id: str, name: str, source: str) -> str:
    response = await client.post(
        f"/api/projects/{project_id}/branches",
        json={"name": name, "source_branch_public_id": source},
    )
    assert response.status_code == 201, response.text
    return response.json()["public_id"]


async def _branch_detail(client, project_id: str, branch: str) -> dict:
    response = await client.get(
        f"/api/projects/{project_id}/branches/{branch}"
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _commit(client, project_id: str, branch: str, message: str):
    detail = await _branch_detail(client, project_id, branch)
    revision = await _revision(client, project_id, branch)
    response = await client.post(
        f"/api/projects/{project_id}/commits",
        params={"branch": branch},
        json={
            "message": message,
            "expected_head_commit_public_id": detail["head_commit_public_id"],
            "expected_model_revision": revision,
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code == 201, response.text


async def _mr_preview(client, project_id: str, mr_ref: str) -> dict:
    response = await client.get(
        f"/api/projects/{project_id}/merge-requests/{mr_ref}/merge-preview"
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _setup_task_single(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    actor = await _write_node(
        ctx["owner"], base["project_id"], base["editable"], "actors", "R5 single buyer"
    )
    payload = {
        "node_kind": "actor",
        "node_id": actor["actor_id"],
        "assigned_to_user_id": ctx["admin_id"],
        "title": "R5 single task",
    }
    alt_payload = {**payload, "title": "R5 single task changed"}
    mcp_args = {
        "project_ref": base["project_id"],
        "branch_ref": base["editable"],
        **payload,
        "description": None,
    }
    alt_mcp = {**mcp_args, "title": "R5 single task changed"}

    def expected(http_body: dict) -> dict:
        return {
            "task_ref": http_body.get("publicRef"),
            "task_id": http_body.get("id"),
            "status": http_body.get("status"),
            "node_kind": http_body.get("targetType"),
        }

    return {
        **base,
        "action": "collaboration.task.confirm_node",
        "tool": "create_confirmation_task",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/tasks/confirm-node",
            payload,
            {},
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/tasks/confirm-node",
            alt_payload,
            {},
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-task-single-{uuid.uuid4().hex}",
    }


async def _setup_task_batch(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    actor = await _write_node(
        ctx["owner"], base["project_id"], base["editable"], "actors", "R5 batch buyer"
    )
    feature = await _write_node(
        ctx["owner"], base["project_id"], base["editable"], "features", "R5 batch feature"
    )
    targets = [
        {"node_kind": "actor", "node_id": actor["actor_id"]},
        {"node_kind": "feature", "node_id": feature["feature_id"]},
    ]
    payload = {
        "targets": targets,
        "assigned_to_user_id": ctx["admin_id"],
        "title": "R5 batch task",
    }
    alt_payload = {**payload, "title": "R5 batch task changed"}
    mcp_args = {
        "project_ref": base["project_id"],
        "branch_ref": base["editable"],
        **payload,
    }
    alt_mcp = {**mcp_args, "title": "R5 batch task changed"}

    def expected(http_body: dict) -> dict:
        return {
            "task_ref": http_body.get("publicRef"),
            "task_id": http_body.get("id"),
            "status": http_body.get("status"),
            "target_count": len(http_body.get("targets") or []),
        }

    return {
        **base,
        "action": "collaboration.task.confirm_nodes",
        "tool": "create_confirmation_tasks_batch",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/tasks/confirm-nodes",
            payload,
            {},
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/tasks/confirm-nodes",
            alt_payload,
            {},
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-task-batch-{uuid.uuid4().hex}",
    }


async def _setup_branch(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    branch_name = f"r5-branch-{uuid.uuid4().hex[:8]}"
    payload = {
        "name": branch_name,
        "description": "r5 branch",
        "source_branch_public_id": base["editable"],
    }
    alt_payload = {
        "name": branch_name,
        "description": "r5 branch",
        "source_branch_public_id": base["main"],
    }
    mcp_args = {
        "project_ref": base["project_id"],
        **payload,
    }
    alt_mcp = {
        "project_ref": base["project_id"],
        **alt_payload,
    }

    def expected(http_body: dict) -> dict:
        ref = http_body.get("public_id")
        return {
            "branch_ref": ref,
            "name": http_body.get("name"),
            "read_ref": {
                "kind": "branch",
                "read_kind": "branch_head",
                "branch_ref": ref,
                "branch_head_public_id": http_body.get("head_commit_public_id"),
            },
        }

    return {
        **base,
        "action": "branch.create",
        "tool": "create_branch",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/branches",
            payload,
            {},
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/branches",
            alt_payload,
            {},
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-branch-{uuid.uuid4().hex}",
    }


async def _source_for_mr(mcp_env, ctx, base: dict) -> str:
    source = await _branch(
        ctx["owner"],
        base["project_id"],
        f"r5-source-{uuid.uuid4().hex[:8]}",
        base["editable"],
    )
    await _write_node(
        ctx["owner"], base["project_id"], source, "actors", "R5 MR buyer"
    )
    await _commit(ctx["owner"], base["project_id"], source, "R5 source commit")
    return source


async def _setup_mr_create(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    source = await _source_for_mr(mcp_env, ctx, base)
    payload = {
        "title": "R5 MR create",
        "description": "r5 mr",
        "source_branch_public_id": source,
        "target_branch_public_id": base["main"],
    }
    alt_payload = {**payload, "title": "R5 MR create changed"}
    mcp_args = {"project_ref": base["project_id"], **payload}
    alt_mcp = {"project_ref": base["project_id"], **alt_payload}

    def expected(http_body: dict) -> dict:
        return {
            "merge_request": http_body,
            "mr_ref": http_body.get("public_id"),
        }

    return {
        **base,
        "action": "version.merge_request.create",
        "tool": "create_merge_request",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/merge-requests",
            payload,
            {},
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/merge-requests",
            alt_payload,
            {},
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-mr-create-{uuid.uuid4().hex}",
    }


async def _setup_mr_merge(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    source = await _source_for_mr(mcp_env, ctx, base)
    mr_response = await ctx["owner"].post(
        f"/api/projects/{base['project_id']}/merge-requests",
        json={
            "title": "R5 MR merge",
            "description": "r5 merge",
            "source_branch_public_id": source,
            "target_branch_public_id": base["main"],
        },
    )
    assert mr_response.status_code == 201, mr_response.text
    mr_ref = mr_response.json()["public_id"]
    reviewed = await ctx["owner"].post(
        f"/api/projects/{base['project_id']}/merge-requests/{mr_ref}/review",
        json={"decision": "approved", "comment": "ok"},
    )
    assert reviewed.status_code == 200, reviewed.text
    preview = await _mr_preview(ctx["owner"], base["project_id"], mr_ref)
    payload = {
        "resolutions": [],
        "merge_base_public_id": preview["merge_base_public_id"],
        "source_head_public_id": preview["source_head_public_id"],
        "target_head_public_id": preview["target_head_public_id"],
        "target_model_revision": preview["target_model_revision"],
        "policy_revision": preview["policy_revision"],
    }
    alt_payload = {
        **payload,
        "target_model_revision": preview["target_model_revision"] + 1,
    }
    headers = {"X-Model-Revision": str(preview["target_model_revision"])}
    alt_headers = {
        "X-Model-Revision": str(preview["target_model_revision"] + 1)
    }
    mcp_args = {
        "project_ref": base["project_id"],
        "mr_ref": mr_ref,
        "payload": payload,
    }
    alt_mcp = {
        "project_ref": base["project_id"],
        "mr_ref": mr_ref,
        "payload": alt_payload,
    }

    def expected(http_body: dict) -> dict:
        return {"merge": http_body, "mr_ref": mr_ref}

    return {
        **base,
        "action": "version.merge_request.merge",
        "tool": "merge_merge_request",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/merge-requests/{mr_ref}/merge",
            payload,
            headers,
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/merge-requests/{mr_ref}/merge",
            alt_payload,
            alt_headers,
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-mr-merge-{uuid.uuid4().hex}",
        "mr_ref": mr_ref,
    }


async def _setup_apply_commit(mcp_env, ctx, name: str) -> dict:
    base = await _base_project(mcp_env, ctx, name)
    detail = await _branch_detail(ctx["owner"], base["project_id"], base["editable"])
    revision = await _revision(ctx["owner"], base["project_id"], base["editable"])
    payload = {
        "operations": [
            {
                "op": "create",
                "kind": "actor",
                "client_ref": "r5-apply",
                "fields": {"name": "R5 Apply Buyer", "description": ""},
            }
        ],
        "message": "R5 apply and commit",
        "expected_head_commit_public_id": detail["head_commit_public_id"],
        "expected_model_revision": revision,
    }
    alt_payload = {**payload, "message": "R5 apply and commit changed"}
    headers = {"X-Model-Revision": str(revision)}
    mcp_args = {
        "project_ref": base["project_id"],
        "branch_ref": base["editable"],
        **payload,
    }
    alt_mcp = {**mcp_args, "message": "R5 apply and commit changed"}

    def expected(http_body: dict) -> dict:
        commit = http_body.get("commit") or {}
        return {
            "commit": http_body.get("commit"),
            "refs": http_body.get("refs"),
            "affected": http_body.get("affected"),
            "link_effects": http_body.get("links"),
            "model_revision": http_body.get("model_revision"),
            "read_ref": {
                "kind": "commit",
                "read_kind": "commit",
                "public_id": commit.get("public_id"),
            },
        }

    return {
        **base,
        "action": "version_control.apply_and_commit",
        "tool": "apply_and_commit",
        "http": (
            "POST",
            f"/api/projects/{base['project_id']}/commits/apply?branch={base['editable']}",
            payload,
            headers,
        ),
        "alt_http": (
            "POST",
            f"/api/projects/{base['project_id']}/commits/apply?branch={base['editable']}",
            alt_payload,
            headers,
        ),
        "mcp": (mcp_args,),
        "alt_mcp": (alt_mcp,),
        "expected_mcp": expected,
        "key": f"r5-apply-{uuid.uuid4().hex}",
    }


SCENARIOS = (
    _setup_task_single,
    _setup_task_batch,
    _setup_branch,
    _setup_mr_create,
    _setup_mr_merge,
    _setup_apply_commit,
)


def _strip_envelope(payload: dict, *, replay: bool) -> dict:
    result = {
        key: value
        for key, value in payload.items()
        if key not in {"ok", "tool", "error", "replayed"}
    }
    if replay:
        assert payload.get("replayed") is True
    return result


def _project(payload: dict, expected: dict) -> dict:
    return {key: payload.get(key) for key in expected}


def _validate_http(action: str, response) -> dict:
    spec = ACTIONS[action]
    assert spec.response_model is not None, action
    assert response.status_code == spec.success_status, (action, response.text)
    spec.response_model.model_validate(response.json())
    return response.json()


def test_b01_action_response_contracts_match_http_routes():
    six = {
        "collaboration.task.confirm_node": ("TaskResponse", 200),
        "collaboration.task.confirm_nodes": ("TaskResponse", 200),
        "branch.create": ("BranchDetailResponse", 201),
        "version.merge_request.create": ("MergeRequestDetailResponse", 201),
        "version.merge_request.merge": ("MergeResponse", 200),
        "version_control.apply_and_commit": ("ApplyAndCommitResponse", 201),
        "branch.rename": ("BranchDetailResponse", 200),
        "branch.responsible.transfer": ("BranchDetailResponse", 200),
        "version.commit.create": ("CommitDetailResponse", 201),
        "version.commit.revert": ("CommitDetailResponse", 201),
        "member.add": ("ProjectMemberResponse", 200),
        "member.update": ("ProjectMemberResponse", 200),
    }
    for operation_id, (model_name, success_status) in six.items():
        spec = ACTIONS[operation_id]
        assert spec.response_model is not None, operation_id
        assert spec.response_model.__name__ == model_name, operation_id
        assert spec.success_status == success_status, operation_id
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        spec = ROUTE_ACTIONS.get(route.name)
        if spec is None or spec.response_model is None:
            continue
        assert route.response_model is not None, spec.operation_id
        assert route.response_model.__name__ == spec.response_model.__name__
        assert spec.success_status == (route.status_code or 200), spec.operation_id


@pytest.mark.asyncio
async def test_b01_six_shared_actions_cross_entry_receipts(mcp_env):
    ctx = {}
    owner, _owner_id, _owner_email = await _register_user(mcp_env, "r5-owner")
    admin, admin_id, admin_email = await _register_user(mcp_env, "r5-admin")
    admin_api, admin_context = await _tokens(admin, sorted(ALL_SCOPES))
    ctx.update(
        {
            "owner": owner,
            "admin": admin,
            "admin_id": admin_id,
            "admin_email": admin_email,
            "admin_api": admin_api,
            "admin_context": admin_context,
        }
    )

    for setup in SCENARIOS:
        action_name = setup.__name__
        first_deltas = {}

        for direction in ("http_first", "mcp_first"):
            scenario = await setup(mcp_env, ctx, f"R5 {action_name} {direction}")
            action = scenario["action"]
            key = scenario["key"]
            before = await _snapshot(mcp_env, scenario["project_id"])

            if direction == "http_first":
                method, path, body, headers = scenario["http"]
                first_response = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                first_body = _validate_http(action, first_response)
                first_payload = first_body
                mcp_args, = scenario["mcp"]
                replay_args = {**mcp_args, "idempotency_key": key}
            else:
                mcp_args, = scenario["mcp"]
                first_payload = await _mcp_call(
                    scenario["tool"],
                    {**mcp_args, "idempotency_key": key},
                    admin_context,
                )
                assert first_payload.get("ok") is True, first_payload
                replay_args = {**mcp_args, "idempotency_key": key}
                method, path, body, headers = scenario["http"]
                replay_response = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                replay_body = _validate_http(action, replay_response)

            after_first = await _snapshot(mcp_env, scenario["project_id"])
            first_deltas[direction] = _delta(before, after_first)

            if direction == "http_first":
                # HTTP first -> HTTP replay, then MCP replay.
                replay_http = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                assert _validate_http(action, replay_http) == first_body
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first

                replay_mcp = await _mcp_call(
                    scenario["tool"],
                    replay_args,
                    admin_context,
                )
                assert replay_mcp.get("ok") is True
                expected = scenario["expected_mcp"](first_body)
                assert _project(
                    _strip_envelope(replay_mcp, replay=True), expected
                ) == expected
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first

                # Same key, different business input conflicts on both entries.
                alt_method, alt_path, alt_body, alt_headers = scenario["alt_http"]
                conflict_http = await _http(
                    mcp_env,
                    ctx,
                    alt_method,
                    alt_path,
                    json_body=alt_body,
                    headers={**alt_headers, "Idempotency-Key": key},
                )
                assert conflict_http.status_code == 409, conflict_http.text
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first
                alt_mcp, = scenario["alt_mcp"]
                conflict_mcp = await _mcp_call(
                    scenario["tool"],
                    {**alt_mcp, "idempotency_key": key},
                    admin_context,
                    expect_error=True,
                )
                assert conflict_mcp["error"]["status"] == 409
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first

                # Downgrade and removal both re-check current access before replay.
                downgraded = await owner.patch(
                    f"/api/projects/{scenario['project_id']}/members/{scenario['member_id']}",
                    json={"role": "viewer", "status": "active"},
                )
                assert downgraded.status_code == 200, downgraded.text
                after_downgrade = await _snapshot(mcp_env, scenario["project_id"])
                denied_http = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                assert denied_http.status_code in {403, 404}, denied_http.text
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_downgrade
                denied_mcp = await _mcp_call(
                    scenario["tool"],
                    replay_args,
                    admin_context,
                    expect_error=True,
                )
                assert denied_mcp["error"]["status"] in {403, 404}
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_downgrade

                removed = await owner.delete(
                    f"/api/projects/{scenario['project_id']}/members/{scenario['member_id']}"
                )
                assert removed.status_code in {200, 204}, removed.text
                after_removed = await _snapshot(mcp_env, scenario["project_id"])
                removed_http = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                assert removed_http.status_code in {403, 404}, removed_http.text
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_removed
                removed_mcp = await _mcp_call(
                    scenario["tool"],
                    replay_args,
                    admin_context,
                    expect_error=True,
                )
                assert removed_mcp["error"]["status"] in {403, 404}
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_removed
            else:
                # MCP first -> MCP replay, then HTTP replay.
                replay_mcp = await _mcp_call(
                    scenario["tool"],
                    replay_args,
                    admin_context,
                )
                assert replay_mcp.get("replayed") is True
                assert _strip_envelope(replay_mcp, replay=True) == _strip_envelope(
                    first_payload, replay=False
                )
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first

                replay_http = await _http(
                    mcp_env,
                    ctx,
                    method,
                    path,
                    json_body=body,
                    headers={**headers, "Idempotency-Key": key},
                )
                replay_body = _validate_http(action, replay_http)
                expected = scenario["expected_mcp"](replay_body)
                assert _project(
                    _strip_envelope(first_payload, replay=False), expected
                ) == expected
                assert await _snapshot(mcp_env, scenario["project_id"]) == after_first

        assert first_deltas["http_first"] == first_deltas["mcp_first"], (
            action_name,
            first_deltas,
        )
        assert first_deltas["http_first"]["receipts"] == 1


@pytest.mark.asyncio
async def test_b01_branch_create_source_commit_and_audit_equivalence(mcp_env):
    owner, _owner_id, _owner_email = await _register_user(mcp_env, "r5-branch-owner")
    admin, admin_id, admin_email = await _register_user(mcp_env, "r5-branch-admin")
    admin_api, admin_context = await _tokens(admin, sorted(ALL_SCOPES))
    ctx = {
        "owner": owner,
        "admin": admin,
        "admin_id": admin_id,
        "admin_email": admin_email,
        "admin_api": admin_api,
        "admin_context": admin_context,
    }
    base = await _base_project(mcp_env, ctx, "R5 branch source commit")
    main_detail = await _branch_detail(
        owner, base["project_id"], base["main"]
    )
    source_commit = main_detail["head_commit_public_id"]
    name = f"r5-source-commit-{uuid.uuid4().hex[:8]}"
    payload = {
        "name": name,
        "description": "r5 source commit branch",
        "source_branch_public_id": base["main"],
        "source_commit_public_id": source_commit,
        "source_mode": "commit",
    }
    key = f"r5-branch-source-commit-{uuid.uuid4().hex}"
    before = await _snapshot(mcp_env, base["project_id"])
    http_first = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{base['project_id']}/branches",
        json_body=payload,
        headers={"Idempotency-Key": key},
    )
    body = _validate_http("branch.create", http_first)
    assert body["source_commit_public_id"] == source_commit, body
    after_first = await _snapshot(mcp_env, base["project_id"])
    assert after_first["branches"] == before["branches"] + 1
    assert after_first["workspaces"] == before["workspaces"] + 1
    assert after_first["audits"] == before["audits"] + 1
    assert after_first["activities"] == before["activities"] + 1
    assert after_first["receipts"] == before["receipts"] + 1
    async with mcp_env.factory() as session:
        audit_types = (
            await session.execute(
                select(AuditLogModel.action_type).where(
                    AuditLogModel.project_id
                    == select(ProjectModel.id).where(
                        ProjectModel.public_id == base["project_id"]
                    ).scalar_subquery(),
                    AuditLogModel.action_type == "create_branch",
                )
            )
        ).scalars().all()
    assert len(audit_types) == 1

    # MCP replay with the same normalized source commit input reuses the receipt.
    mcp_replay = await _mcp_call(
        "create_branch",
        {
            "project_ref": base["project_id"],
            **payload,
            "idempotency_key": key,
        },
        admin_context,
    )
    assert mcp_replay.get("replayed") is True
    expected = {
        "branch_ref": body["public_id"],
        "name": name,
        "read_ref": {
            "kind": "branch",
            "read_kind": "branch_head",
            "branch_ref": body["public_id"],
            "branch_head_public_id": body["head_commit_public_id"],
        },
    }
    assert _project(_strip_envelope(mcp_replay, replay=True), expected) == expected
    assert await _snapshot(mcp_env, base["project_id"]) == after_first

    # Changing only the source commit under the same key conflicts on both entries.
    alt_payload = {
        **payload,
        "source_commit_public_id": (
            body["source_commit_public_id"]
            if body["source_commit_public_id"] != source_commit
            else "00000000-0000-0000-0000-000000000000"
        ),
    }
    # Use another real commit when one is available; otherwise a different
    # contract-valid identifier must still conflict before execution.
    editable_detail = await _branch_detail(
        owner, base["project_id"], base["editable"]
    )
    if editable_detail["head_commit_public_id"] != source_commit:
        alt_payload["source_commit_public_id"] = editable_detail[
            "head_commit_public_id"
        ]
    conflict_http = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{base['project_id']}/branches",
        json_body=alt_payload,
        headers={"Idempotency-Key": key},
    )
    assert conflict_http.status_code == 409, conflict_http.text
    assert await _snapshot(mcp_env, base["project_id"]) == after_first
    conflict_mcp = await _mcp_call(
        "create_branch",
        {
            "project_ref": base["project_id"],
            **alt_payload,
            "idempotency_key": key,
        },
        admin_context,
        expect_error=True,
    )
    assert conflict_mcp["error"]["status"] == 409
    assert await _snapshot(mcp_env, base["project_id"]) == after_first
