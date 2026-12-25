"""B01-01/B01-07: 活跃分支偏好共享授权与 HTTP/MCP 等价。"""

from __future__ import annotations

import uuid

import pytest

from backend.mcp.auth import AccessTokenVerifier, principal_from_access_token
from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, provision, register
from backend.tests.oauth_delegation.helpers import API_RESOURCE, MCP_RESOURCE, issue_token
from backend.tests.mcp.conftest import build_context
from backend.tests.mcp.test_capability_surface import ALL_SCOPES, _call, _call_error


async def _context_from_token(token: str):
    access = await AccessTokenVerifier().verify_token(token)
    assert access is not None
    return principal_from_access_token(access)


@pytest.mark.asyncio
async def test_b01_active_branch_preference_shared_authorization(mcp_env):
    owner = mcp_env.make_client()
    viewer = mcp_env.make_client()
    nonmember = mcp_env.make_client()
    owner_email = f"b01-branch-owner-{uuid.uuid4().hex}@test.local"
    viewer_email = f"b01-branch-viewer-{uuid.uuid4().hex}@test.local"
    nonmember_email = f"b01-branch-nonmember-{uuid.uuid4().hex}@test.local"
    owner_id = await register(owner, owner_email)
    await login(owner, owner_email)
    viewer_id = await register(viewer, viewer_email)
    await login(viewer, viewer_email)
    nonmember_id = await register(nonmember, nonmember_email)
    await login(nonmember, nonmember_email)

    created = await provision(
        owner,
        name="B01 active branch",
        branch_name="feature/active",
    )
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    branch_id = body["editableBranchId"]
    added = await owner.post(
        f"/api/projects/{project_id}/members",
        json={"email": viewer_email, "role": "viewer"},
    )
    assert added.status_code == 200, added.text

    api_viewer = await issue_token(
        viewer,
        scopes=["versions:write"],
        resource=API_RESOURCE,
    )
    mcp_viewer = await issue_token(
        viewer,
        scopes=["versions:write"],
        resource=MCP_RESOURCE,
    )
    api_viewer_read_scope = await issue_token(
        viewer,
        scopes=["projects:read"],
        resource=API_RESOURCE,
    )
    api_viewer_content_scope = await issue_token(
        viewer,
        scopes=["requirements:write"],
        resource=API_RESOURCE,
    )
    api_nonmember = await issue_token(
        nonmember,
        scopes=["versions:write"],
        resource=API_RESOURCE,
    )
    mcp_nonmember = await issue_token(
        nonmember,
        scopes=["versions:write"],
        resource=MCP_RESOURCE,
    )

    # Cookie viewer, API Bearer viewer and MCP Bearer viewer all share the same member navigation permission.
    cookie_set = await viewer.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "feature/active"},
    )
    assert cookie_set.status_code == 200, cookie_set.text
    assert cookie_set.json()["active_branch"] == "feature/active"
    api_set = await viewer.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "main"},
        headers=api_viewer["headers"],
    )
    assert api_set.status_code == 200, api_set.text
    assert api_set.json()["active_branch"] == "main"
    viewer_context = await _context_from_token(mcp_viewer["access_token"])
    mcp_set = await _call(
        "set_active_branch",
        {"project_ref": project_id, "branch_name": "feature/active"},
        viewer_context,
    )
    assert mcp_set["result"]["active_branch"] == "feature/active"
    cookie_get = await viewer.get(
        f"/api/projects/{project_id}/branches/active"
    )
    assert cookie_get.status_code == 200, cookie_get.text
    assert cookie_get.json()["active_branch"] == "feature/active"

    # Non-members are rejected on every entry point.
    cookie_denied = await nonmember.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "main"},
    )
    assert cookie_denied.status_code == 404, cookie_denied.text
    api_denied = await nonmember.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "main"},
        headers=api_nonmember["headers"],
    )
    assert api_denied.status_code == 404, api_denied.text
    nonmember_context = await _context_from_token(mcp_nonmember["access_token"])
    mcp_denied = await _call_error(
        "set_active_branch",
        {"project_ref": project_id, "branch_name": "main"},
        nonmember_context,
    )
    assert mcp_denied["error"]["status"] == 404

    # Missing versions:write scope is rejected before any preference write.
    scope_denied = await viewer.put(
        f"/api/projects/{project_id}/branches/active",
        params={"branch_name": "main"},
        headers=api_viewer_read_scope["headers"],
    )
    assert scope_denied.status_code == 403, scope_denied.text
    mcp_scope_denied = await _call_error(
        "set_active_branch",
        {"project_ref": project_id, "branch_name": "main"},
        build_context(
            viewer_id,
            scopes={"projects:read"},
        ),
    )
    assert mcp_scope_denied["error"]["status"] == 403
    assert mcp_scope_denied["error"]["code"] == "insufficient_scope"

    # A viewer still cannot perform ordinary content writes (HTTP and MCP).
    content_cookie = await viewer.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch_id},
        json={"name": "Viewer Actor", "description": ""},
    )
    assert content_cookie.status_code == 403, content_cookie.text
    content_api = await viewer.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch_id},
        json={"name": "Viewer API Actor", "description": ""},
        headers=api_viewer_content_scope["headers"],
    )
    assert content_api.status_code == 403, content_api.text
    viewer_write_context = build_context(viewer_id, scopes=ALL_SCOPES)
    content_mcp = await _call_error(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "viewer-edit",
                    "fields": {"name": "Viewer MCP Actor", "description": ""},
                }
            ],
            "expected_model_revision": 1,
            "idempotency_key": "b01-viewer-content-denied",
        },
        viewer_write_context,
    )
    assert content_mcp["error"]["status"] == 403

    # Explicit owner/non-member distinction remains visible in the shared entry.
    assert owner_id != viewer_id != nonmember_id
