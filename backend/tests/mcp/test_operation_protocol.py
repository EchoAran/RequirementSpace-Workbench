"""B01 §14: shared write protocol, field presence and task references."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from mcp.server.mcpserver import Context
from mcp.types import CallToolRequestParams
from sqlalchemy import func, select

from backend.database.model import (
    ActivityEventModel,
    AuditLogModel,
    CollaborationTaskModel,
    OperationReceiptModel,
    ProjectGenerationStrategyConfigModel,
    ProjectMemberModel,
    ProjectModel,
    UserModel,
)
from backend.mcp.auth import AccessTokenVerifier, principal_from_access_token
from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, provision, register
from backend.tests.oauth_delegation.helpers import API_RESOURCE, MCP_RESOURCE, issue_token
from backend.tests.mcp.test_capability_surface import ALL_SCOPES, _write

STRATEGY_PAYLOAD = {
    "enabled": True,
    "candidate_count": 2,
    "strategies": [
        {
            "id": "balanced",
            "label": "均衡版-协议测试",
            "description": "Desc 1",
            "instruction": "This is a long custom instruction for operation protocol tests.",
            "generation_types": ["actor"],
            "enabled": True,
            "order": 0,
        },
        {
            "id": "comprehensive",
            "label": "全面版-协议测试",
            "description": "Desc 2",
            "instruction": "This is another long custom instruction for operation protocol tests.",
            "generation_types": ["actor"],
            "enabled": True,
            "order": 1,
        },
    ],
}


async def _register_user(mcp_env, prefix: str):
    client = mcp_env.make_client()
    email = f"{prefix}-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    return client, user_id, email


async def _tokens(client, scopes: list[str]):
    api = await issue_token(client, scopes=scopes, resource=API_RESOURCE)
    mcp = await issue_token(client, scopes=scopes, resource=MCP_RESOURCE)
    access = await AccessTokenVerifier().verify_token(mcp["access_token"])
    assert access is not None
    return api, principal_from_access_token(access)


async def _mcp_call(
    tool: str, arguments: dict, context, *, expect_error: bool = False
) -> dict:
    with patch("backend.mcp.tools._context", return_value=context):
        request_context = Context(
            mcp_server=server,
            input_params=CallToolRequestParams(name=tool, arguments=arguments),
        )
        result = await server.call_tool(tool, arguments, context=request_context)
    payload = result.structured_content or {}
    assert bool(result.is_error) is expect_error, (tool, payload)
    return payload


def _mcp_status(payload: dict) -> int | None:
    error = payload.get("error") or {}
    return error.get("status")


async def _snapshot(mcp_env, project_id: str) -> dict:
    async with mcp_env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        assert project is not None
        config = await session.scalar(
            select(ProjectGenerationStrategyConfigModel).where(
                ProjectGenerationStrategyConfigModel.project_id == project.id
            )
        )
        events = (
            await session.execute(
                select(ActivityEventModel)
                .where(ActivityEventModel.project_id == project.id)
                .order_by(ActivityEventModel.id)
            )
        ).scalars().all()
        audit_count = await session.scalar(
            select(func.count())
            .select_from(AuditLogModel)
            .where(AuditLogModel.project_id == project.id)
        )
        receipts = await session.scalar(
            select(func.count()).select_from(OperationReceiptModel)
        )
        tasks = (
            await session.execute(
                select(CollaborationTaskModel).where(
                    CollaborationTaskModel.project_id == project.id
                )
            )
        ).scalars().all()
        return {
            "project_id": project_id,
            "name": project.name,
            "content_locale": project.content_locale,
            "merge_policy": project.merge_policy,
            "policy_revision": int(project.policy_revision or 1),
            "activity_sequence": int(project.activity_sequence or 0),
            "strategy_candidate_count": config.candidate_count if config else None,
            "strategy_strategies": config.strategies if config else None,
            "knowledge_enabled": config.knowledge_enabled if config else None,
            "audit": int(audit_count),
            "activity": len(events),
            "receipt": int(receipts),
            "events": [
                (event.scope_type, event.sequence, event.event_type)
                for event in events
            ],
            "tasks": {
                task.stable_public_ref: task.status for task in tasks
            },
        }


def _deltas(before: dict, after: dict) -> dict:
    return {
        "locale": after["content_locale"],
        "policy": after["merge_policy"],
        "policy_revision": after["policy_revision"],
        "strategy_candidate_count": after["strategy_candidate_count"],
        "knowledge_enabled": after["knowledge_enabled"],
        "audit_delta": after["audit"] - before["audit"],
        "activity_delta": after["activity"] - before["activity"],
        "cursor_delta": after["activity_sequence"] - before["activity_sequence"],
        "receipt_delta": after["receipt"] - before["receipt"],
        "new_events": after["events"][len(before["events"]):],
    }


async def _http_json(
    mcp_env,
    *,
    client=None,
    token=None,
    method: str,
    path: str,
    json_body=None,
    headers=None,
):
    request_headers = dict(headers or {})
    if token is not None:
        request_headers.update(token["headers"])
        target = mcp_env.make_client()
    else:
        target = client
    response = await target.request(method, path, json=json_body, headers=request_headers)
    return response


@pytest.mark.asyncio
async def test_b01_management_protocol_matches_across_three_transports(mcp_env):
    owner, _owner_id, _email = await _register_user(mcp_env, "b01-protocol-owner")
    api_token, owner_context = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )
    observations = {}
    for transport in ("cookie", "api", "mcp"):
        created = await provision(owner, name=f"B01 protocol {transport}")
        assert created.status_code == 200, created.text
        project_id = created.json()["projectId"]
        before = await _snapshot(mcp_env, project_id)
        steps = {}

        config_key = f"b01-r4-{transport}-config"
        if transport == "mcp":
            result = await _mcp_call(
                "update_project_configuration",
                {
                    "project_ref": project_id,
                    "content_locale": "en-US",
                    "idempotency_key": config_key,
                },
                owner_context,
            )
            assert result["ok"] is True, result
        else:
            response = await _http_json(
                mcp_env,
                client=owner if transport == "cookie" else None,
                token=None if transport == "cookie" else api_token,
                method="PUT",
                path=f"/api/projects/{project_id}/configuration",
                json_body={"content_locale": "en-US"},
                headers={"Idempotency-Key": config_key},
            )
            assert response.status_code == 200, response.text
        after = await _snapshot(mcp_env, project_id)
        steps["config"] = _deltas(before, after)
        before = after

        policy_key = f"b01-r4-{transport}-policy"
        if transport == "mcp":
            result = await _mcp_call(
                "update_merge_policy",
                {
                    "project_ref": project_id,
                    "policy": "independent_review",
                    "expected_policy_revision": 1,
                    "idempotency_key": policy_key,
                },
                owner_context,
            )
            assert result["ok"] is True, result
        else:
            response = await _http_json(
                mcp_env,
                client=owner if transport == "cookie" else None,
                token=None if transport == "cookie" else api_token,
                method="PUT",
                path=f"/api/projects/{project_id}/merge-policy",
                json_body={
                    "policy": "independent_review",
                    "expected_policy_revision": 1,
                },
                headers={"Idempotency-Key": policy_key},
            )
            assert response.status_code == 200, response.text
        after = await _snapshot(mcp_env, project_id)
        steps["policy"] = _deltas(before, after)
        before = after

        strategy_key = f"b01-r4-{transport}-strategy"
        if transport == "mcp":
            result = await _mcp_call(
                "update_generation_strategies",
                {
                    "project_ref": project_id,
                    "payload": STRATEGY_PAYLOAD,
                    "idempotency_key": strategy_key,
                },
                owner_context,
            )
            assert result["ok"] is True, result
        else:
            response = await _http_json(
                mcp_env,
                client=owner if transport == "cookie" else None,
                token=None if transport == "cookie" else api_token,
                method="PUT",
                path=f"/api/projects/{project_id}/configuration/generation-strategies",
                json_body=STRATEGY_PAYLOAD,
                headers={"Idempotency-Key": strategy_key},
            )
            assert response.status_code == 200, response.text
        after = await _snapshot(mcp_env, project_id)
        steps["strategy"] = _deltas(before, after)
        observations[transport] = steps

    assert observations["cookie"] == observations["api"] == observations["mcp"]
    for transport, steps in observations.items():
        assert steps["config"]["locale"] == "en-US"
        assert steps["config"]["audit_delta"] == 1
        assert steps["config"]["activity_delta"] == 1
        assert steps["config"]["cursor_delta"] == 1
        assert steps["config"]["receipt_delta"] == 1
        assert steps["config"]["new_events"][-1][2] == "project.configuration.update"
        assert steps["policy"]["policy"] == "independent_review"
        assert steps["policy"]["policy_revision"] == 2
        assert steps["policy"]["new_events"][-1][2] == "project.merge_policy.update"
        assert steps["strategy"]["strategy_candidate_count"] == 2
        assert (
            steps["strategy"]["new_events"][-1][2]
            == "project.generation_strategy.update"
        )


@pytest.mark.asyncio
async def test_b01_management_idempotency_replay_conflict_and_rollback(mcp_env):
    owner, _owner_id, _email = await _register_user(mcp_env, "b01-replay-owner")
    api_token, owner_context = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )
    created = await provision(owner, name="B01 management replay")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]

    key = f"b01-r4-replay-{uuid.uuid4().hex}"
    first = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "en-US",
            "idempotency_key": key,
        },
        owner_context,
    )
    assert first["ok"] is True
    after_first = await _snapshot(mcp_env, project_id)
    assert after_first["content_locale"] == "en-US"

    replay_mcp = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "en-US",
            "idempotency_key": key,
        },
        owner_context,
    )
    assert replay_mcp.get("replayed") is True
    assert await _snapshot(mcp_env, project_id) == after_first

    replay_api = await _http_json(
        mcp_env,
        token=api_token,
        method="PUT",
        path=f"/api/projects/{project_id}/configuration",
        json_body={"content_locale": "en-US"},
        headers={"Idempotency-Key": key},
    )
    assert replay_api.status_code == 200, replay_api.text
    assert await _snapshot(mcp_env, project_id) == after_first

    replay_cookie = await _http_json(
        mcp_env,
        client=owner,
        method="PUT",
        path=f"/api/projects/{project_id}/configuration",
        json_body={"content_locale": "en-US"},
        headers={"Idempotency-Key": key},
    )
    assert replay_cookie.status_code == 200, replay_cookie.text
    assert await _snapshot(mcp_env, project_id) == after_first

    conflict_api = await _http_json(
        mcp_env,
        token=api_token,
        method="PUT",
        path=f"/api/projects/{project_id}/configuration",
        json_body={"content_locale": "zh-CN"},
        headers={"Idempotency-Key": key},
    )
    assert conflict_api.status_code == 409, conflict_api.text
    assert await _snapshot(mcp_env, project_id) == after_first

    conflict_mcp = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "zh-CN",
            "idempotency_key": key,
        },
        owner_context,
        expect_error=True,
    )
    assert _mcp_status(conflict_mcp) == 409
    assert await _snapshot(mcp_env, project_id) == after_first

    # HTTP first, MCP restores with the same key.
    policy_key = f"b01-r4-policy-{uuid.uuid4().hex}"
    policy_before = await _snapshot(mcp_env, project_id)
    policy_http = await _http_json(
        mcp_env,
        token=api_token,
        method="PUT",
        path=f"/api/projects/{project_id}/merge-policy",
        json_body={
            "policy": "independent_review",
            "expected_policy_revision": policy_before["policy_revision"],
        },
        headers={"Idempotency-Key": policy_key},
    )
    assert policy_http.status_code == 200, policy_http.text
    policy_after = await _snapshot(mcp_env, project_id)
    assert policy_after["policy_revision"] == policy_before["policy_revision"] + 1

    policy_replay = await _mcp_call(
        "update_merge_policy",
        {
            "project_ref": project_id,
            "policy": "independent_review",
            "expected_policy_revision": policy_before["policy_revision"],
            "idempotency_key": policy_key,
        },
        owner_context,
    )
    assert policy_replay.get("replayed") is True
    assert await _snapshot(mcp_env, project_id) == policy_after

    # Strategy MCP first, HTTP restores.
    strategy_key = f"b01-r4-strategy-{uuid.uuid4().hex}"
    strategy_before = await _snapshot(mcp_env, project_id)
    strategy_mcp = await _mcp_call(
        "update_generation_strategies",
        {
            "project_ref": project_id,
            "payload": STRATEGY_PAYLOAD,
            "idempotency_key": strategy_key,
        },
        owner_context,
    )
    assert strategy_mcp["ok"] is True
    strategy_after = await _snapshot(mcp_env, project_id)
    strategy_replay = await _http_json(
        mcp_env,
        token=api_token,
        method="PUT",
        path=f"/api/projects/{project_id}/configuration/generation-strategies",
        json_body=STRATEGY_PAYLOAD,
        headers={"Idempotency-Key": strategy_key},
    )
    assert strategy_replay.status_code == 200, strategy_replay.text
    assert await _snapshot(mcp_env, project_id) == strategy_after
    assert strategy_before["strategy_candidate_count"] != 2

    # Failed stale revision must not persist a receipt or any side effect.
    fail_key = f"b01-r4-stale-{uuid.uuid4().hex}"
    before_failure = await _snapshot(mcp_env, project_id)
    stale_mcp = await _mcp_call(
        "update_merge_policy",
        {
            "project_ref": project_id,
            "policy": "owner_managed",
            "expected_policy_revision": before_failure["policy_revision"] + 1,
            "idempotency_key": fail_key,
        },
        owner_context,
        expect_error=True,
    )
    assert _mcp_status(stale_mcp) == 409
    assert await _snapshot(mcp_env, project_id) == before_failure

    stale_http = await _http_json(
        mcp_env,
        token=api_token,
        method="PUT",
        path=f"/api/projects/{project_id}/merge-policy",
        json_body={
            "policy": "owner_managed",
            "expected_policy_revision": before_failure["policy_revision"] + 1,
        },
        headers={"Idempotency-Key": fail_key + "-http"},
    )
    assert stale_http.status_code == 409, stale_http.text
    assert await _snapshot(mcp_env, project_id) == before_failure


@pytest.mark.asyncio
async def test_b01_management_downgraded_key_replay_denied(mcp_env):
    owner, _owner_id, _email = await _register_user(mcp_env, "b01-down-owner")
    admin, admin_id, _admin_email = await _register_user(mcp_env, "b01-down-admin")
    created = await provision(owner, name="B01 downgrade replay")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]
    added = await owner.post(
        f"/api/projects/{project_id}/members",
        json={"email": _admin_email, "role": "admin"},
    )
    assert added.status_code == 200, added.text
    member_id = added.json()["memberId"]
    admin_api, admin_context = await _tokens(
        admin, ["projects:manage", "versions:write"]
    )
    key = f"b01-r4-down-{uuid.uuid4().hex}"
    first = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "en-US",
            "idempotency_key": key,
        },
        admin_context,
    )
    assert first["ok"] is True
    after_first = await _snapshot(mcp_env, project_id)

    downgraded = await owner.patch(
        f"/api/projects/{project_id}/members/{member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    after_downgrade = await _snapshot(mcp_env, project_id)

    for transport in ("mcp", "api", "cookie"):
        if transport == "mcp":
            replay = await _mcp_call(
                "update_project_configuration",
                {
                    "project_ref": project_id,
                    "content_locale": "en-US",
                    "idempotency_key": key,
                },
                admin_context,
                expect_error=True,
            )
            assert _mcp_status(replay) == 403
        else:
            response = await _http_json(
                mcp_env,
                client=admin if transport == "cookie" else None,
                token=None if transport == "cookie" else admin_api,
                method="PUT",
                path=f"/api/projects/{project_id}/configuration",
                json_body={"content_locale": "en-US"},
                headers={"Idempotency-Key": key},
            )
            assert response.status_code == 403, response.text
        assert await _snapshot(mcp_env, project_id) == after_downgrade


@pytest.mark.asyncio
async def test_b01_configuration_field_presence_across_three_transports(mcp_env):
    owner, _owner_id, _email = await _register_user(mcp_env, "b01-locale-owner")
    api_token, owner_context = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )
    observations = {}
    for transport in ("cookie", "api", "mcp"):
        created = await provision(owner, name=f"B01 locale {transport}")
        assert created.status_code == 200, created.text
        project_id = created.json()["projectId"]
        async with mcp_env.factory() as session:
            project = await session.scalar(
                select(ProjectModel).where(ProjectModel.public_id == project_id)
            )
            project.content_locale = "en-US"
            await session.commit()
        before = await _snapshot(mcp_env, project_id)
        result = {}

        async def call(body: dict, *, present: bool) -> None:
            if transport == "mcp":
                arguments = {"project_ref": project_id}
                if present:
                    arguments["content_locale"] = body.get("content_locale")
                payload = await _mcp_call(
                    "update_project_configuration", arguments, owner_context
                )
                assert payload["ok"] is True, payload
            else:
                response = await _http_json(
                    mcp_env,
                    client=owner if transport == "cookie" else None,
                    token=None if transport == "cookie" else api_token,
                    method="PUT",
                    path=f"/api/projects/{project_id}/configuration",
                    json_body=body,
                )
                assert response.status_code == 200, response.text

        await call({}, present=False)
        after_omitted = await _snapshot(mcp_env, project_id)
        assert after_omitted == before
        result["omitted"] = "preserved"

        await call({"content_locale": None}, present=True)
        after_null = await _snapshot(mcp_env, project_id)
        assert after_null["content_locale"] is None
        assert after_null["audit"] == before["audit"] + 1
        assert after_null["activity"] == before["activity"] + 1
        result["null"] = "cleared"

        await call({"content_locale": "zh-CN"}, present=True)
        after_new = await _snapshot(mcp_env, project_id)
        assert after_new["content_locale"] == "zh-CN"
        assert after_new["audit"] == after_null["audit"] + 1
        assert after_new["activity"] == after_null["activity"] + 1
        result["new"] = "updated"

        await call({"content_locale": "zh-CN"}, present=True)
        after_same = await _snapshot(mcp_env, project_id)
        assert after_same == after_new
        result["same"] = "no_change"

        result["snapshot"] = {
            key: value
            for key, value in after_same.items()
            if key not in {"project_id", "name", "events"}
        }
        result["audit_delta"] = after_same["audit"] - before["audit"]
        result["activity_delta"] = after_same["activity"] - before["activity"]
        result["cursor_delta"] = (
            after_same["activity_sequence"] - before["activity_sequence"]
        )
        observations[transport] = result

    assert observations["cookie"] == observations["api"] == observations["mcp"]
    for result in observations.values():
        assert result["omitted"] == "preserved"
        assert result["null"] == "cleared"
        assert result["new"] == "updated"
        assert result["same"] == "no_change"
        assert result["audit_delta"] == 2
        assert result["activity_delta"] == 2
        assert result["cursor_delta"] == 2
        assert result["snapshot"]["content_locale"] == "zh-CN"


@pytest.mark.asyncio
async def test_b01_task_references_cancel_and_decide_protocol(mcp_env):
    owner, user_id, _email = await _register_user(mcp_env, "b01-task-owner")
    _api_token, owner_context = await _tokens(
        owner, ["collaboration:read", "collaboration:write", "requirements:write"]
    )
    created = await provision(owner, name="B01 task protocol")
    assert created.status_code == 200, created.text
    project_body = created.json()
    project_id = project_body["projectId"]
    branch_id = project_body["editableBranchId"]
    revision = int(project_body["modelRevision"])
    actor = await _write(
        owner,
        "post",
        f"/api/projects/{project_id}/actors",
        branch_id,
        revision,
        {"name": "Buyer", "description": ""},
    )

    async def create_task(key: str):
        payload = await _mcp_call(
            "create_confirmation_task",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "node_kind": "actor",
                "node_id": actor["actor_id"],
                "assigned_to_user_id": user_id,
                "title": f"Task {key}",
                "idempotency_key": key,
            },
            owner_context,
        )
        assert payload["ok"] is True, payload
        return payload

    task1 = await create_task(f"b01-r4-task1-{uuid.uuid4().hex}")
    task_ref = task1["task_ref"]
    assert not str(task_ref).isdigit()

    stable_get = await _mcp_call(
        "get_task",
        {"project_ref": project_id, "task_ref": task_ref},
        owner_context,
    )
    assert stable_get["ok"] is True
    assert stable_get["object"]["task_ref"] == task_ref

    created_other = await provision(owner, name="B01 task protocol other")
    assert created_other.status_code == 200, created_other.text
    other_project = created_other.json()["projectId"]

    before_invalid = await _snapshot(mcp_env, project_id)
    for tool in ("get_task", "cancel_task", "decide_task"):
        for ref in (str(task1["task_id"]), "task_unknown", "task_unknown"):
            arguments = {"project_ref": project_id, "task_ref": ref}
            if tool == "decide_task":
                arguments.update(
                    {"decision": "approve", "expected_model_revision": revision}
                )
            payload = await _mcp_call(tool, arguments, owner_context, expect_error=True)
            if ref.isdigit():
                assert _mcp_status(payload) == 400, (tool, payload)
            else:
                assert _mcp_status(payload) == 404, (tool, payload)
        cross = await _mcp_call(
            tool,
            {
                "project_ref": other_project,
                "task_ref": task_ref,
                **(
                    {"decision": "approve", "expected_model_revision": revision}
                    if tool == "decide_task"
                    else {}
                ),
            },
            owner_context,
            expect_error=True,
        )
        assert _mcp_status(cross) == 404, (tool, cross)
    assert await _snapshot(mcp_env, project_id) == before_invalid

    cancel_key = f"b01-r4-cancel-{uuid.uuid4().hex}"
    before_cancel = await _snapshot(mcp_env, project_id)
    cancelled = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": cancel_key,
        },
        owner_context,
    )
    assert cancelled["task"]["status"] == "cancelled"
    after_cancel = await _snapshot(mcp_env, project_id)
    assert after_cancel["tasks"][task_ref] == "cancelled"
    assert after_cancel["audit"] == before_cancel["audit"] + 1
    assert after_cancel["activity"] == before_cancel["activity"] + 1
    assert after_cancel["receipt"] == before_cancel["receipt"] + 1

    replay = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": cancel_key,
        },
        owner_context,
    )
    assert replay.get("replayed") is True
    assert await _snapshot(mcp_env, project_id) == after_cancel

    # HTTP replay with the same key returns the original success body.
    replay_http = await _http_json(
        mcp_env,
        client=owner,
        method="PATCH",
        path=f"/api/projects/{project_id}/tasks/{task_ref}/cancel",
        headers={"Idempotency-Key": cancel_key},
    )
    assert replay_http.status_code == 200, replay_http.text
    assert replay_http.json()["status"] == "cancelled"
    assert await _snapshot(mcp_env, project_id) == after_cancel

    # A different key must still obey the real cancelled task state.
    duplicate = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": cancel_key + "-other",
        },
        owner_context,
        expect_error=True,
    )
    assert _mcp_status(duplicate) == 400
    assert await _snapshot(mcp_env, project_id) == after_cancel

    # HTTP first cancel, MCP restores with the same key.
    task2 = await create_task(f"b01-r4-task2-{uuid.uuid4().hex}")
    task2_ref = task2["task_ref"]
    http_cancel_key = f"b01-r4-http-cancel-{uuid.uuid4().hex}"
    before_http_cancel = await _snapshot(mcp_env, project_id)
    http_first = await _http_json(
        mcp_env,
        client=owner,
        method="PATCH",
        path=f"/api/projects/{project_id}/tasks/{task2_ref}/cancel",
        headers={"Idempotency-Key": http_cancel_key},
    )
    assert http_first.status_code == 200, http_first.text
    after_http_cancel = await _snapshot(mcp_env, project_id)
    assert after_http_cancel["tasks"][task2_ref] == "cancelled"
    assert after_http_cancel["audit"] == before_http_cancel["audit"] + 1
    assert after_http_cancel["activity"] == before_http_cancel["activity"] + 1
    assert after_http_cancel["receipt"] == before_http_cancel["receipt"] + 1

    http_then_mcp = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task2_ref,
            "idempotency_key": http_cancel_key,
        },
        owner_context,
    )
    assert http_then_mcp.get("replayed") is True
    assert http_then_mcp["task"]["status"] == "cancelled"
    assert await _snapshot(mcp_env, project_id) == after_http_cancel

    # Decide accepts the stable reference and keeps the task action protocol.
    task3 = await create_task(f"b01-r4-task3-{uuid.uuid4().hex}")
    decision = await _mcp_call(
        "decide_task",
        {
            "project_ref": project_id,
            "task_ref": task3["task_ref"],
            "decision": "approve",
            "expected_model_revision": revision + 1,
            "idempotency_key": f"b01-r4-decide-{uuid.uuid4().hex}",
        },
        owner_context,
    )
    assert decision["ok"] is True
    assert decision["task"]["status"] in {
        "approved",
        "completed",
        "decided",
        "done",
    }


@pytest.mark.asyncio
async def test_b01_cancel_replay_after_downgrade_and_removal(mcp_env):
    owner, owner_id, _email = await _register_user(mcp_env, "b01-task-admin-owner")
    admin, admin_id, admin_email = await _register_user(mcp_env, "b01-task-admin")
    created = await provision(owner, name="B01 task downgrade")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    branch_id = body["editableBranchId"]
    revision = int(body["modelRevision"])
    added = await owner.post(
        f"/api/projects/{project_id}/members",
        json={"email": admin_email, "role": "admin"},
    )
    assert added.status_code == 200, added.text
    member_id = added.json()["memberId"]
    _admin_api, admin_context = await _tokens(
        admin,
        ["collaboration:read", "collaboration:write", "requirements:write"],
    )
    _owner_api, owner_context = await _tokens(
        owner,
        ["collaboration:read", "collaboration:write", "requirements:write"],
    )
    actor = await _write(
        owner,
        "post",
        f"/api/projects/{project_id}/actors",
        branch_id,
        revision,
        {"name": "Buyer2", "description": ""},
    )
    task = await _mcp_call(
        "create_confirmation_task",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "node_kind": "actor",
            "node_id": actor["actor_id"],
            "assigned_to_user_id": owner_id,
            "title": "Admin cancels owner task",
            "idempotency_key": f"b01-r4-admin-task-{uuid.uuid4().hex}",
        },
        owner_context,
    )
    assert task["ok"] is True, task
    task_ref = task["task_ref"]
    key = f"b01-r4-admin-cancel-{uuid.uuid4().hex}"
    cancelled = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": key,
        },
        admin_context,
    )
    assert cancelled["task"]["status"] == "cancelled"
    after_cancel = await _snapshot(mcp_env, project_id)

    downgraded = await owner.patch(
        f"/api/projects/{project_id}/members/{member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    after_downgrade = await _snapshot(mcp_env, project_id)
    denied = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": key,
        },
        admin_context,
        expect_error=True,
    )
    assert _mcp_status(denied) == 403
    assert await _snapshot(mcp_env, project_id) == after_downgrade

    removed = await owner.delete(
        f"/api/projects/{project_id}/members/{member_id}"
    )
    assert removed.status_code in {200, 204}, removed.text
    after_removal = await _snapshot(mcp_env, project_id)
    removed_replay = await _mcp_call(
        "cancel_task",
        {
            "project_ref": project_id,
            "task_ref": task_ref,
            "idempotency_key": key,
        },
        admin_context,
        expect_error=True,
    )
    assert _mcp_status(removed_replay) == 404
    assert await _snapshot(mcp_env, project_id) == after_removal


@pytest.mark.asyncio
async def test_b01_mcp_workspace_write_activity_readable_by_http_activity(
    mcp_env,
):
    owner, _owner_id, _email = await _register_user(mcp_env, "b01-activity-owner")
    _owner_api, owner_context = await _tokens(
        owner,
        ["requirements:read", "requirements:write", "versions:write"],
    )
    created = await provision(owner, name="B01 MCP activity entry")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    branch_id = body["editableBranchId"]
    revision = int(body["modelRevision"])

    before = await owner.get(
        f"/api/projects/{project_id}/activity",
        params={"branch": branch_id},
    )
    assert before.status_code == 200, before.text
    start_cursor = before.json()["nextCursor"]

    applied = await _mcp_call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "mcp-activity-actor",
                    "fields": {"name": "Activity Buyer", "description": ""},
                }
            ],
            "expected_model_revision": revision,
            "idempotency_key": f"b01-r4-activity-{uuid.uuid4().hex}",
        },
        owner_context,
    )
    assert applied["ok"] is True, applied

    after = await owner.get(
        f"/api/projects/{project_id}/activity",
        params={"branch": branch_id, "after": start_cursor},
    )
    assert after.status_code == 200, after.text
    payload = after.json()
    assert payload["events"], payload
    assert any(
        event["eventType"] == "requirement.actor.create"
        or event["eventType"].startswith("requirement.")
        for event in payload["events"]
    ), payload["events"]
    assert payload["nextCursor"] != start_cursor
