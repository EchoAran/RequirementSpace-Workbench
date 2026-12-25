"""A08 复验修复：audience 绑定实际受保护入口（默认与自定义 canonical path）。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from backend.api.modules.auth_account import public as auth_public
from backend.core import config as core_config
from backend.core.config import _validate_oauth_resources
from backend.database.model import ActorModel
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.confirmation.test_workflows import _revision
from backend.tests.oauth_delegation.helpers import (
    API_RESOURCE,
    MCP_RESOURCE,
    approve_authorization,
    authorization_params,
    exchange_code,
    issue_token,
    parse_redirect,
    pkce_pair,
    register_oauth_client,
)


async def _owner(env, email: str):
    client = env.make_client()
    await register(client, email)
    return client


@pytest.mark.asyncio
async def test_default_audience_binds_api_routes_and_rejects_other_audience(env):
    owner = await _owner(env, "a08-audience-default@test.local")
    workspace = await provision_workspace(owner, name="A08 audience default")
    project_id = workspace["project_id"]
    branch = workspace["branch"]

    assert auth_public.resource_for_path("/api/projects") == API_RESOURCE
    assert auth_public.resource_for_path("/mcp") == MCP_RESOURCE
    assert auth_public.resource_for_path("/api/oauth/connections") == API_RESOURCE

    bare = env.make_client()
    missing = await bare.get(f"/api/projects/{project_id}")
    assert missing.status_code == 401
    assert f'resource_metadata="{core_config.PUBLIC_BASE_URL}/.well-known/oauth-protected-resource/api"' in missing.headers[
        "www-authenticate"
    ]

    wrong = await issue_token(
        owner, scopes=["requirements:write", "projects:read"], resource=MCP_RESOURCE
    )
    revision = await _revision(env, project_id, branch)
    denied = await bare.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "不应写入", "description": ""},
        headers={**wrong["headers"], "X-Model-Revision": str(revision)},
    )
    assert denied.status_code == 401
    assert "audience_mismatch" in denied.headers["www-authenticate"]
    async with env.factory() as session:
        count = await session.scalar(select(func.count()).select_from(ActorModel))
        assert count == 0
    assert await _revision(env, project_id, branch) == revision


@pytest.mark.asyncio
async def test_custom_api_canonical_path_binds_actual_api_routes(env, monkeypatch):
    custom_api = "https://workbench.example.test/workbench-api"
    custom_mcp = "https://workbench.example.test/workbench-mcp"
    monkeypatch.setattr(core_config, "OAUTH_API_RESOURCE", custom_api)
    monkeypatch.setattr(core_config, "OAUTH_MCP_RESOURCE", custom_mcp)

    assert auth_public.resource_for_path("/api/projects") == custom_api
    assert auth_public.protected_resource_metadata_url(custom_api) == (
        f"{core_config.PUBLIC_BASE_URL}/.well-known/oauth-protected-resource/workbench-api"
    )

    bare = env.make_client()
    root_metadata = await bare.get("/.well-known/oauth-protected-resource")
    assert root_metadata.status_code == 200
    assert root_metadata.json()["resource"] == custom_api
    custom_metadata = await bare.get(
        "/.well-known/oauth-protected-resource/workbench-api"
    )
    assert custom_metadata.status_code == 200
    assert custom_metadata.json()["resource"] == custom_api

    owner = await _owner(env, "a08-audience-custom@test.local")
    workspace = await provision_workspace(owner, name="A08 audience custom")
    project_id = workspace["project_id"]
    branch = workspace["branch"]

    good = await issue_token(
        owner, scopes=["projects:read", "requirements:write"], resource=custom_api
    )
    assert (
        await bare.get("/api/projects", headers=good["headers"])
    ).status_code == 200

    wrong = await issue_token(
        owner, scopes=["requirements:write", "projects:read"], resource=custom_mcp
    )
    revision = await _revision(env, project_id, branch)
    denied = await bare.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "错误 audience", "description": ""},
        headers={**wrong["headers"], "X-Model-Revision": str(revision)},
    )
    assert denied.status_code == 401
    assert "audience_mismatch" in denied.headers["www-authenticate"]
    assert (
        f'resource_metadata="{core_config.PUBLIC_BASE_URL}/.well-known/oauth-protected-resource/workbench-api"'
        in denied.headers["www-authenticate"]
    )
    async with env.factory() as session:
        count = await session.scalar(select(func.count()).select_from(ActorModel))
        assert count == 0
    assert await _revision(env, project_id, branch) == revision


@pytest.mark.asyncio
async def test_authorization_resource_parameter_uses_custom_audience(env, monkeypatch):
    custom_api = "https://workbench.example.test/custom-api"
    monkeypatch.setattr(core_config, "OAUTH_API_RESOURCE", custom_api)
    monkeypatch.setattr(core_config, "OAUTH_MCP_RESOURCE", "https://workbench.example.test/mcp")

    owner = await _owner(env, "a08-audience-auth@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"],
        challenge=challenge,
        scope="projects:read",
        resource=custom_api,
    )
    decision = await approve_authorization(owner, params)
    code = parse_redirect(decision["redirectTo"])["code"]
    token = await exchange_code(
        owner,
        client_id=client["client_id"],
        code=code,
        verifier=verifier,
        resource=custom_api,
    )
    assert token.status_code == 200, token.text
    body = token.json()
    assert body["scope"] == "projects:read"
    bare = env.make_client()
    assert (
        await bare.get(
            "/api/projects", headers={"Authorization": f"Bearer {body['access_token']}"}
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_api_and_mcp_prm_publish_distinct_resources(env, monkeypatch):
    custom_api = "https://api.example.test/shared-api"
    custom_mcp = "https://mcp.example.test/shared-mcp"
    monkeypatch.setattr(core_config, "OAUTH_API_RESOURCE", custom_api)
    monkeypatch.setattr(core_config, "OAUTH_MCP_RESOURCE", custom_mcp)

    bare = env.make_client()
    root = await bare.get("/.well-known/oauth-protected-resource")
    assert root.status_code == 200
    assert root.json()["resource"] == custom_api
    api_prm = await bare.get(
        "/.well-known/oauth-protected-resource/shared-api"
    )
    assert api_prm.status_code == 200
    assert api_prm.json()["resource"] == custom_api
    mcp_prm = await bare.get(
        "/.well-known/oauth-protected-resource/shared-mcp"
    )
    assert mcp_prm.status_code == 200
    assert mcp_prm.json()["resource"] == custom_mcp
    assert auth_public.resource_for_path("/api/projects") == custom_api
    assert auth_public.resource_for_path("/shared-mcp") == custom_mcp


def test_conflicting_prm_paths_are_rejected_at_startup():
    with pytest.raises(ValueError, match="distinct paths"):
        _validate_oauth_resources(
            "https://api.example.test/shared",
            "https://mcp.example.test/shared/",
        )
    _validate_oauth_resources(
        "https://api.example.test/shared-api",
        "https://mcp.example.test/shared-mcp",
    )
