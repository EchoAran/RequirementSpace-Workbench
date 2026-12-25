"""B01 §12: 项目管理写入的共享角色、委托和冲突权限对照。"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActivityEventModel,
    AuditLogModel,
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
from backend.tests.mcp.test_capability_surface import _call


STRATEGY_PAYLOAD = {
    "enabled": True,
    "candidate_count": 2,
    "strategies": [
        {
            "id": "balanced",
            "label": "均衡版-管理测试",
            "description": "Desc 1",
            "instruction": "This is a long custom instruction for management permission tests.",
            "generation_types": ["actor"],
            "enabled": True,
            "order": 0,
        },
        {
            "id": "comprehensive",
            "label": "全面版-管理测试",
            "description": "Desc 2",
            "instruction": "This is another long custom instruction for management permission tests.",
            "generation_types": ["actor"],
            "enabled": True,
            "order": 1,
        },
    ],
}

ADMIN_MANAGEMENT_TOOLS = (
    "update_merge_policy",
    "update_project_configuration",
    "update_generation_strategies",
    "delete_generation_strategies",
    "update_project_knowledge_config",
)
PRIORITY_TOOLS = (
    "update_merge_policy",
    "update_project_configuration",
    "update_generation_strategies",
)


async def _register_user(mcp_env, prefix: str):
    client = mcp_env.make_client()
    email = f"{prefix}-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    return client, user_id, email


async def _email(mcp_env, user_id: int) -> str:
    async with mcp_env.factory() as session:
        email = await session.scalar(
            select(UserModel.email).where(UserModel.id == user_id)
        )
    assert email
    return email


async def _context(token: str):
    access = await AccessTokenVerifier().verify_token(token)
    assert access is not None
    return principal_from_access_token(access)


async def _tokens(client, scopes: list[str], **kwargs):
    api = await issue_token(
        client,
        scopes=scopes,
        resource=API_RESOURCE,
        **kwargs,
    )
    mcp = await issue_token(
        client,
        scopes=scopes,
        resource=MCP_RESOURCE,
        **kwargs,
    )
    return api, mcp, await _context(mcp["access_token"])


async def _snapshot(mcp_env, project_id: str) -> dict:
    async with mcp_env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        config = await session.scalar(
            select(ProjectGenerationStrategyConfigModel).where(
                ProjectGenerationStrategyConfigModel.project_id == project.id
            )
        )
        counts = {
            name: int(await session.scalar(select(func.count()).select_from(model)))
            for name, model in (
                ("audit", AuditLogModel),
                ("activity", ActivityEventModel),
                ("receipt", OperationReceiptModel),
            )
        }
        return {
            "name": project.name,
            "merge_policy": project.merge_policy,
            "policy_revision": int(project.policy_revision or 1),
            "content_locale": project.content_locale,
            "strategy_row": config is not None,
            "strategy_payload": config.strategies if config else None,
            "strategy_candidate_count": config.candidate_count if config else None,
            "knowledge_enabled": config.knowledge_enabled if config else None,
            **counts,
        }


def _tool_request(tool: str, project_id: str, policy_revision: int) -> tuple:
    if tool == "update_merge_policy":
        return (
            "merge-policy",
            "PUT",
            {"policy": "independent_review", "expected_policy_revision": policy_revision},
            {
                "project_ref": project_id,
                "policy": "independent_review",
                "expected_policy_revision": policy_revision,
            },
        )
    if tool == "update_project_configuration":
        return (
            "configuration",
            "PUT",
            {"content_locale": "en-US"},
            {"project_ref": project_id, "content_locale": "en-US"},
        )
    if tool == "update_generation_strategies":
        return (
            "configuration/generation-strategies",
            "PUT",
            STRATEGY_PAYLOAD,
            {"project_ref": project_id, "payload": STRATEGY_PAYLOAD},
        )
    if tool == "delete_generation_strategies":
        return (
            "configuration/generation-strategies",
            "DELETE",
            None,
            {"project_ref": project_id},
        )
    if tool == "update_project_knowledge_config":
        return (
            "configuration/knowledge",
            "PUT",
            {"enabled": False},
            {"project_ref": project_id, "enabled": False},
        )
    raise AssertionError(tool)


async def _http_call(
    mcp_env,
    *,
    client,
    token,
    transport: str,
    project_id: str,
    method: str,
    path: str,
    payload,
):
    if transport == "cookie":
        target = client
        headers = None
    else:
        target = mcp_env.make_client()
        headers = token["headers"]
    return await target.request(
        method,
        f"/api/projects/{project_id}/{path}",
        json=payload,
        headers=headers,
    )


async def _mcp_call(tool: str, arguments: dict, context) -> dict:
    with patch("backend.mcp.tools._context", return_value=context):
        raw = await server.call_tool(tool, arguments)
    payload = raw.structured_content or {}
    if raw.is_error:
        return {
            "ok": False,
            "status": payload["error"]["status"],
            "error": payload.get("error"),
        }
    return {"ok": True, "status": 200, "result": payload}


async def _run_tool(
    mcp_env,
    *,
    client,
    api_token,
    context,
    transport: str,
    project_id: str,
    tool: str,
    policy_revision: int,
):
    path, method, payload, arguments = _tool_request(
        tool, project_id, policy_revision
    )
    if transport in {"cookie", "api"}:
        response = await _http_call(
            mcp_env,
            client=client,
            token=api_token,
            transport=transport,
            project_id=project_id,
            method=method,
            path=path,
            payload=payload,
        )
        return {"transport": transport, "status": response.status_code, "body": response.text}
    result = await _mcp_call(tool, arguments, context)
    return {"transport": "mcp", **result}


@pytest.mark.asyncio
async def test_b01_management_role_matrix_all_transports(mcp_env):
    owner, owner_id, owner_email = await _register_user(mcp_env, "b01-mgmt-owner")
    created = await provision(owner, name="B01 management role matrix")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]

    role_clients = {"owner": owner}
    role_tokens = {}
    for role in ("admin", "editor", "reviewer", "viewer"):
        client, _user_id, email = await _register_user(mcp_env, f"b01-mgmt-{role}")
        added = await owner.post(
            f"/api/projects/{project_id}/members",
            json={"email": email, "role": role},
        )
        assert added.status_code == 200, added.text
        role_clients[role] = client
        role_tokens[role] = await _tokens(
            client, ["projects:manage", "versions:write"]
        )
    role_tokens["owner"] = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )

    for role in ("owner", "admin", "editor", "reviewer", "viewer"):
        allowed = role in {"owner", "admin"}
        client = role_clients[role]
        api_token, _mcp_token, context = role_tokens[role]
        for tool in ADMIN_MANAGEMENT_TOOLS:
            before = await _snapshot(mcp_env, project_id)
            for transport in ("cookie", "api", "mcp"):
                result = await _run_tool(
                    mcp_env,
                    client=client,
                    api_token=api_token,
                    context=context,
                    transport=transport,
                    project_id=project_id,
                    tool=tool,
                    policy_revision=before["policy_revision"],
                )
                if not allowed:
                    assert result["status"] == 403, (role, tool, transport, result)
                    if transport == "mcp":
                        assert result["ok"] is False
                    after = await _snapshot(mcp_env, project_id)
                    assert after == before, (role, tool, transport, before, after)
                    continue
                assert result["status"] == 200, (role, tool, transport, result)
                after = await _snapshot(mcp_env, project_id)
                if tool == "update_merge_policy":
                    assert after["merge_policy"] == "independent_review"
                    assert after["policy_revision"] == before["policy_revision"] + 1
                elif tool == "update_project_configuration":
                    assert after["content_locale"] == "en-US"
                elif tool == "update_generation_strategies":
                    assert after["strategy_row"] is True
                    assert after["strategy_candidate_count"] == 2
                    assert after["strategy_payload"] is not None
                elif tool == "delete_generation_strategies":
                    assert after["strategy_row"] is True
                    assert after["strategy_candidate_count"] == 2
                    assert after["strategy_payload"] is not None
                elif tool == "update_project_knowledge_config":
                    assert after["knowledge_enabled"] is False
                before = after

    # viewer retains only their own active-branch preference navigation.
    viewer = role_clients["viewer"]
    _viewer_api, _viewer_mcp, viewer_context = role_tokens["viewer"]
    preference = await viewer.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "main"},
    )
    assert preference.status_code == 200, preference.text
    mcp_preference = await _call(
        "set_active_branch",
        {"project_ref": project_id, "branch_name": "main"},
        viewer_context,
    )
    assert mcp_preference["result"]["active_branch"] == "main"


@pytest.mark.asyncio
async def test_b01_management_nonmember_delegation_and_scope_denied(mcp_env):
    owner, _owner_id, _owner_email = await _register_user(mcp_env, "b01-mgmt-owner2")
    created = await provision(owner, name="B01 management scope matrix")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]
    admin, admin_id, _admin_email = await _register_user(mcp_env, "b01-mgmt-admin2")
    nonmember, _nonmember_id, _nonmember_email = await _register_user(
        mcp_env, "b01-mgmt-nonmember"
    )
    added = await owner.post(
        f"/api/projects/{project_id}/members",
        json={"email": await _email(mcp_env, admin_id), "role": "admin"},
    )
    assert added.status_code == 200, added.text

    other = await provision(admin, name="B01 management other project")
    assert other.status_code == 200, other.text
    other_project_id = other.json()["projectId"]

    api_all, _mcp_all, admin_all_context = await _tokens(
        admin, ["projects:manage", "versions:write"]
    )
    restricted_api, _restricted_mcp, restricted_context = await _tokens(
        admin,
        ["projects:manage", "versions:write"],
        project_access_mode="selected",
        project_ids=[other_project_id],
    )
    read_api, _read_mcp, read_context = await _tokens(admin, ["projects:read"])
    nonmember_api, _nonmember_mcp, nonmember_context = await _tokens(
        nonmember, ["projects:manage", "versions:write"]
    )
    before = await _snapshot(mcp_env, project_id)

    for tool in PRIORITY_TOOLS:
        # Non-member: Cookie/API 404, MCP 404, no writes.
        for transport in ("cookie", "api", "mcp"):
            result = await _run_tool(
                mcp_env,
                client=nonmember,
                api_token=nonmember_api,
                context=nonmember_context,
                transport=transport,
                project_id=project_id,
                tool=tool,
                policy_revision=before["policy_revision"],
            )
            assert result["status"] == 404, ("nonmember", tool, transport, result)
            assert await _snapshot(mcp_env, project_id) == before

        # OAuth project restriction denies an otherwise authorized admin.
        for transport in ("api", "mcp"):
            result = await _run_tool(
                mcp_env,
                client=admin,
                api_token=restricted_api,
                context=restricted_context,
                transport=transport,
                project_id=project_id,
                tool=tool,
                policy_revision=before["policy_revision"],
            )
            assert result["status"] == 403, ("restricted", tool, transport, result)
            assert await _snapshot(mcp_env, project_id) == before

        # Missing required scope denies API and MCP before business writes.
        for transport in ("api", "mcp"):
            result = await _run_tool(
                mcp_env,
                client=admin,
                api_token=read_api,
                context=read_context,
                transport=transport,
                project_id=project_id,
                tool=tool,
                policy_revision=before["policy_revision"],
            )
            assert result["status"] == 403, ("scope", tool, transport, result)
            if transport == "mcp":
                assert result["error"]["code"] == "insufficient_scope"
            assert await _snapshot(mcp_env, project_id) == before

    # Sanity: the admin with full scope/delegation is still permitted.
    success = await _run_tool(
        mcp_env,
        client=admin,
        api_token=api_all,
        context=admin_all_context,
        transport="mcp",
        project_id=project_id,
        tool="update_project_configuration",
        policy_revision=before["policy_revision"],
    )
    assert success["status"] == 200, success


@pytest.mark.asyncio
async def test_b01_management_downgrade_and_stale_policy_conflict(mcp_env):
    owner, _owner_id, _owner_email = await _register_user(mcp_env, "b01-mgmt-owner3")
    created = await provision(owner, name="B01 management downgrade")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]
    admin, admin_id, _admin_email = await _register_user(mcp_env, "b01-mgmt-admin3")
    added = await owner.post(
        f"/api/projects/{project_id}/members",
        json={"email": await _email(mcp_env, admin_id), "role": "admin"},
    )
    assert added.status_code == 200, added.text
    member_id = added.json()["memberId"]
    admin_api, _admin_mcp, admin_context = await _tokens(
        admin, ["projects:manage", "versions:write"]
    )

    # Authorized admin can execute all three priority management writes.
    before = await _snapshot(mcp_env, project_id)
    for tool in PRIORITY_TOOLS:
        result = await _run_tool(
            mcp_env,
            client=admin,
            api_token=admin_api,
            context=admin_context,
            transport="mcp",
            project_id=project_id,
            tool=tool,
            policy_revision=before["policy_revision"],
        )
        assert result["status"] == 200, (tool, result)
        before = await _snapshot(mcp_env, project_id)

    # Existing connections/cookies immediately honor the downgraded role.
    downgraded = await owner.patch(
        f"/api/projects/{project_id}/members/{member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    before = await _snapshot(mcp_env, project_id)
    for tool in PRIORITY_TOOLS:
        for transport in ("cookie", "api", "mcp"):
            result = await _run_tool(
                mcp_env,
                client=admin,
                api_token=admin_api,
                context=admin_context,
                transport=transport,
                project_id=project_id,
                tool=tool,
                policy_revision=before["policy_revision"],
            )
            assert result["status"] == 403, ("downgraded", tool, transport, result)
            assert await _snapshot(mcp_env, project_id) == before

    # Stale policy revision is a clear 409 conflict across HTTP and MCP.
    owner_api, _owner_mcp, owner_context = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )
    stale_expected = before["policy_revision"] + 1
    for transport in ("cookie", "api", "mcp"):
        result = await _run_tool(
            mcp_env,
            client=owner,
            api_token=owner_api,
            context=owner_context,
            transport=transport,
            project_id=project_id,
            tool="update_merge_policy",
            policy_revision=stale_expected,
        )
        assert result["status"] == 409, ("stale", transport, result)
        if transport == "mcp":
            assert result["error"]["code"] == "policy_revision_changed"
        else:
            assert "policy_revision_changed" in result["body"]
        assert await _snapshot(mcp_env, project_id) == before


@pytest.mark.asyncio
async def test_b01_other_project_management_roles_match_http(mcp_env):
    owner, _owner_id, _owner_email = await _register_user(mcp_env, "b01-other-owner")
    created = await provision(owner, name="B01 other management roles")
    assert created.status_code == 200, created.text
    project_id = created.json()["projectId"]
    role_clients = {"owner": owner}
    role_tokens = {}
    for role in ("admin", "editor", "reviewer", "viewer"):
        client, _uid, email = await _register_user(mcp_env, f"b01-other-{role}")
        added = await owner.post(
            f"/api/projects/{project_id}/members",
            json={"email": email, "role": role},
        )
        assert added.status_code == 200, added.text
        role_clients[role] = client
        role_tokens[role] = await _tokens(
            client, ["projects:manage", "versions:write"]
        )
    role_tokens["owner"] = await _tokens(
        owner, ["projects:manage", "versions:write"]
    )

    async def update_project(role: str, transport: str, name: str) -> int:
        client = role_clients[role]
        api_token, _mcp_token, context = role_tokens[role]
        if transport == "mcp":
            result = await _mcp_call(
                "update_project",
                {"project_ref": project_id, "name": name, "description": "role test"},
                context,
            )
            return 200 if result["ok"] else result["status"]
        if transport == "cookie":
            response = await client.put(
                f"/api/projects/{project_id}",
                json={"name": name, "description": "role test"},
            )
            return response.status_code
        fresh = mcp_env.make_client()
        response = await fresh.put(
            f"/api/projects/{project_id}",
            json={"name": name, "description": "role test"},
            headers=api_token["headers"],
        )
        return response.status_code

    for role in ("owner", "admin", "editor", "reviewer", "viewer"):
        allowed = role in {"owner", "admin", "editor"}
        for transport in ("cookie", "api", "mcp"):
            before = await _snapshot(mcp_env, project_id)
            status = await update_project(
                role,
                transport,
                f"B01 name {role} {transport}",
            )
            after = await _snapshot(mcp_env, project_id)
            if allowed:
                assert status == 200, (role, transport, status)
                assert after["name"] == f"B01 name {role} {transport}"
            else:
                assert status == 403, (role, transport, status)
                assert after == before

    async def delete_project(role: str, transport: str, target: str) -> int:
        client = role_clients[role]
        api_token, _mcp_token, context = role_tokens[role]
        if transport == "mcp":
            result = await _mcp_call(
                "delete_project", {"project_ref": target}, context
            )
            return 200 if result["ok"] else result["status"]
        if transport == "cookie":
            response = await client.delete(f"/api/projects/{target}")
            return response.status_code
        fresh = mcp_env.make_client()
        response = await fresh.delete(
            f"/api/projects/{target}",
            headers=api_token["headers"],
        )
        return response.status_code

    for role in ("admin", "editor", "reviewer", "viewer"):
        for transport in ("cookie", "api", "mcp"):
            before = await _snapshot(mcp_env, project_id)
            status = await delete_project(role, transport, project_id)
            assert status == 403, (role, transport, status)
            assert await _snapshot(mcp_env, project_id) == before

    owner_api, _owner_mcp, owner_context = role_tokens["owner"]
    owner_api_token = owner_api
    for transport in ("cookie", "api", "mcp"):
        fresh_project = await provision(
            owner, name=f"B01 delete owner {transport}"
        )
        assert fresh_project.status_code == 200, fresh_project.text
        target_id = fresh_project.json()["projectId"]
        if transport == "cookie":
            response = await owner.delete(f"/api/projects/{target_id}")
            status = response.status_code
        elif transport == "api":
            fresh = mcp_env.make_client()
            response = await fresh.delete(
                f"/api/projects/{target_id}",
                headers=owner_api_token["headers"],
            )
            status = response.status_code
        else:
            result = await _mcp_call(
                "delete_project",
                {"project_ref": target_id},
                owner_context,
            )
            status = 200 if result["ok"] else result["status"]
        assert status == 200, (transport, status)
        async with mcp_env.factory() as session:
            assert (
                await session.scalar(
                    select(ProjectModel.id).where(
                        ProjectModel.public_id == target_id
                    )
                )
            ) is None

    async def add_member(role: str, transport: str, email: str) -> int:
        client = role_clients[role]
        api_token, _mcp_token, context = role_tokens[role]
        if transport == "mcp":
            result = await _mcp_call(
                "add_project_member",
                {
                    "project_ref": project_id,
                    "email": email,
                    "role": "viewer",
                },
                context,
            )
            return 200 if result["ok"] else result["status"]
        if transport == "cookie":
            response = await client.post(
                f"/api/projects/{project_id}/members",
                json={"email": email, "role": "viewer"},
            )
            return response.status_code
        fresh = mcp_env.make_client()
        response = await fresh.post(
            f"/api/projects/{project_id}/members",
            json={"email": email, "role": "viewer"},
            headers=api_token["headers"],
        )
        return response.status_code

    for role in ("owner", "admin"):
        for transport in ("cookie", "api", "mcp"):
            _target, _uid, email = await _register_user(
                mcp_env, f"b01-added-{role}-{transport}"
            )
            status = await add_member(role, transport, email)
            assert status == 200, (role, transport, status)
    _denied_target, denied_uid, denied_email = await _register_user(
        mcp_env, "b01-added-denied"
    )
    for role in ("editor", "reviewer", "viewer"):
        for transport in ("cookie", "api", "mcp"):
            status = await add_member(role, transport, denied_email)
            assert status == 403, (role, transport, status)
            async with mcp_env.factory() as session:
                member = await session.scalar(
                    select(ProjectMemberModel.id)
                    .join(ProjectModel, ProjectMemberModel.project_id == ProjectModel.id)
                    .where(
                        ProjectModel.public_id == project_id,
                        ProjectMemberModel.user_id == denied_uid,
                    )
                )
            assert member is None
