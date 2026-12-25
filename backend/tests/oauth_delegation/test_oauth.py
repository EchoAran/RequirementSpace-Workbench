"""A08-02/03：OAuth 授权码 + PKCE、刷新、撤销、audience、scope 与真实权限交集。"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select, update

from backend.core import config as core_config
from backend.database.model import (
    ActorModel,
    OAuthConnectionModel,
    ProjectModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import add_member
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.confirmation.test_workflows import _revision
from backend.tests.oauth_delegation.helpers import (
    API_RESOURCE,
    MCP_RESOURCE,
    REDIRECT_URI,
    approve_authorization,
    authorization_params,
    exchange_code,
    issue_token,
    parse_redirect,
    pkce_pair,
    refresh_token,
    register_oauth_client,
    register_user,
    revoke_token,
)


async def _owner(env, email: str):
    client = env.make_client()
    user_id = await register_user(client, email)
    return client, user_id


@pytest.mark.asyncio
async def test_a08_02_authorization_code_pkce_refresh_and_revoke(env):
    owner, _ = await _owner(env, "a08-flow@test.local")
    client = await register_oauth_client(
        owner, scope="projects:read requirements:read", name="Flow MCP"
    )
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"],
        challenge=challenge,
        scope="projects:read requirements:read",
    )

    launched = await owner.get("/oauth/authorize", params=params, follow_redirects=False)
    assert launched.status_code == 302
    assert launched.headers["location"].startswith("http://localhost:3000/oauth/consent?")

    details = await owner.get("/api/oauth/authorization-request", params=params)
    assert details.status_code == 200, details.text
    body = details.json()
    assert body["clientName"] == "Flow MCP"
    assert body["resource"] == API_RESOURCE
    assert body["issuer"] == core_config.PUBLIC_BASE_URL
    assert {item["scope"] for item in body["requestedScopes"]} == {
        "projects:read",
        "requirements:read",
    }

    decision = await owner.post(
        "/api/oauth/authorization-decision",
        json={
            **params,
            "decision": "approve",
            "grantedScopes": ["projects:read"],
            "projectAccessMode": "all",
            "projectIds": [],
        },
    )
    assert decision.status_code == 200, decision.text
    redirect = parse_redirect(decision.json()["redirectTo"])
    assert redirect["state"] == "a08-state"
    assert redirect["iss"] == core_config.PUBLIC_BASE_URL
    assert redirect["code"]

    token_response = await owner.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client["client_id"],
            "code": redirect["code"],
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
            "resource": API_RESOURCE,
        },
    )
    assert token_response.status_code == 200, token_response.text
    assert token_response.headers["cache-control"] == "no-store"
    token = token_response.json()
    assert token["token_type"] == "Bearer"
    assert token["scope"] == "projects:read"
    assert int(token["expires_in"]) > 0

    bare = env.make_client()
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    assert (await bare.get("/api/projects", headers=headers)).status_code == 200

    workspace = await provision_workspace(owner, name="A08 flow")
    revision = await _revision(env, workspace["project_id"], workspace["branch"])
    denied_write = await bare.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "不应写入"},
        headers={**headers, "X-Model-Revision": str(revision)},
    )
    assert denied_write.status_code == 403, denied_write.text
    assert denied_write.json()["detail"]["code"] == "insufficient_scope"
    assert 'scope="requirements:write"' in denied_write.headers["www-authenticate"]

    refreshed = await refresh_token(
        owner, client_id=client["client_id"], refresh=token["refresh_token"]
    )
    assert refreshed.status_code == 200, refreshed.text
    refreshed_token = refreshed.json()
    assert refreshed_token["access_token"] != token["access_token"]
    assert refreshed_token["scope"] == "projects:read"
    reused = await refresh_token(
        owner, client_id=client["client_id"], refresh=token["refresh_token"]
    )
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"

    revoked = await revoke_token(
        owner,
        client_id=client["client_id"],
        token=refreshed_token["refresh_token"],
        hint="refresh_token",
    )
    assert revoked.status_code == 200
    after_revoke = await bare.get(
        "/api/projects",
        headers={"Authorization": f"Bearer {refreshed_token['access_token']}"},
    )
    assert after_revoke.status_code == 401
    assert after_revoke.json()["detail"] == "invalid_token"

    async with env.factory() as session:
        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == decision.json()["connectionId"]
            )
        )
        assert connection is not None
        assert connection.revoked_at is not None


@pytest.mark.asyncio
async def test_a08_02_metadata_audience_and_pkce_failures(env):
    metadata = await env.make_client().get("/.well-known/oauth-authorization-server")
    assert metadata.status_code == 200
    document = metadata.json()
    assert document["issuer"] == core_config.PUBLIC_BASE_URL
    assert document["authorization_endpoint"].endswith("/oauth/authorize")
    assert document["token_endpoint"].endswith("/oauth/token")
    assert document["revocation_endpoint"].endswith("/oauth/revoke")
    assert document["registration_endpoint"].endswith("/oauth/register")
    assert document["code_challenge_methods_supported"] == ["S256"]
    assert document["authorization_response_iss_parameter_supported"] is True

    bare = env.make_client()
    api_metadata = await bare.get("/.well-known/oauth-protected-resource")
    assert api_metadata.status_code == 200
    assert api_metadata.json()["resource"] == API_RESOURCE
    assert api_metadata.json()["authorization_servers"] == [core_config.PUBLIC_BASE_URL]
    assert "requirements:write" in api_metadata.json()["scopes_supported"]
    mcp_metadata = await bare.get("/.well-known/oauth-protected-resource/mcp")
    assert mcp_metadata.status_code == 200
    assert mcp_metadata.json()["resource"] == MCP_RESOURCE
    assert (await bare.get("/.well-known/oauth-protected-resource/unknown")).status_code == 404

    owner, _ = await _owner(env, "a08-metadata@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    verifier, challenge = pkce_pair()

    untrusted = authorization_params(
        client_id=client["client_id"],
        challenge=challenge,
        scope="projects:read",
        redirect_uri="http://127.0.0.1:9999/unregistered",
    )
    rejected = await owner.get("/oauth/authorize", params=untrusted, follow_redirects=False)
    assert rejected.status_code == 400
    assert rejected.json()["error"] == "invalid_request"

    plain = authorization_params(
        client_id=client["client_id"],
        challenge=challenge,
        scope="projects:read",
        method="plain",
    )
    redirected = await owner.get("/oauth/authorize", params=plain, follow_redirects=False)
    assert redirected.status_code == 302
    error = parse_redirect(redirected.headers["location"])
    assert error["error"] == "invalid_request"
    assert error["state"] == "a08-state"
    assert error["iss"] == core_config.PUBLIC_BASE_URL

    over_scope = await owner.get(
        "/oauth/authorize",
        params=authorization_params(
            client_id=client["client_id"],
            challenge=challenge,
            scope="projects:read superpowers:all",
        ),
        follow_redirects=False,
    )
    assert over_scope.status_code == 302
    assert parse_redirect(over_scope.headers["location"])["error"] == "invalid_scope"

    empty_client = await register_oauth_client(owner, scope="")
    empty_scope = await owner.get(
        "/oauth/authorize",
        params=authorization_params(
            client_id=empty_client["client_id"],
            challenge=challenge,
            scope="projects:read",
        ),
        follow_redirects=False,
    )
    assert empty_scope.status_code == 302
    assert parse_redirect(empty_scope.headers["location"])["error"] == "invalid_scope"

    params = authorization_params(
        client_id=client["client_id"], challenge=challenge, scope="projects:read"
    )
    decision = await approve_authorization(owner, params)
    code = parse_redirect(decision["redirectTo"])["code"]
    wrong_verifier = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier + "x"
    )
    assert wrong_verifier.status_code == 400
    assert wrong_verifier.json()["error"] == "invalid_grant"
    used = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier
    )
    assert used.status_code == 200
    replay = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier
    )
    assert replay.status_code == 400
    assert replay.json()["error"] == "invalid_grant"

    mcp_token = await issue_token(
        owner, scopes=["projects:read"], resource=MCP_RESOURCE
    )
    mismatch = await bare.get(
        "/api/projects", headers={"Authorization": f"Bearer {mcp_token['access_token']}"}
    )
    assert mismatch.status_code == 401
    assert "audience_mismatch" in mismatch.headers["www-authenticate"]

    # 授权时绑定 API audience，换码时声明别的 audience 必须失败。
    client2 = await register_oauth_client(owner, scope="projects:read")
    verifier2, challenge2 = pkce_pair()
    params2 = authorization_params(
        client_id=client2["client_id"], challenge=challenge2, scope="projects:read"
    )
    decision2 = await approve_authorization(owner, params2)
    code2 = parse_redirect(decision2["redirectTo"])["code"]
    wrong_audience = await exchange_code(
        owner,
        client_id=client2["client_id"],
        code=code2,
        verifier=verifier2,
        resource=MCP_RESOURCE,
    )
    assert wrong_audience.status_code == 400
    assert wrong_audience.json()["error"] == "invalid_target"


@pytest.mark.asyncio
async def test_a08_03_cookie_bearer_parity_scope_and_web_only(env):
    owner, owner_id = await _owner(env, "a08-parity@test.local")
    workspace = await provision_workspace(owner, name="A08 parity")
    revision = await _revision(env, workspace["project_id"], workspace["branch"])

    headers = {
        "X-Model-Revision": str(revision),
        "Idempotency-Key": "a08-parity-key",
    }
    cookie_write = await owner.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "共同写入", "description": ""},
        headers=headers,
    )
    assert cookie_write.status_code == 200, cookie_write.text

    token = await issue_token(
        owner,
        scopes=["projects:read", "requirements:read", "requirements:write"],
    )
    bare = env.make_client()
    bearer_headers = {
        **token["headers"],
        "X-Model-Revision": str(revision),
        "Idempotency-Key": "a08-parity-key",
    }
    replayed = await bare.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "共同写入", "description": ""},
        headers=bearer_headers,
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == cookie_write.json()
    assert replayed.headers["x-model-revision"] == cookie_write.headers["x-model-revision"]

    async with env.factory() as session:
        count = await session.scalar(
            select(func.count(ActorModel.id)).where(
                ActorModel.workspace_id.is_not(None)
            )
        )
        assert count == 1

    cookie_read = await owner.get(f"/api/projects/{workspace['project_id']}")
    bearer_read = await bare.get(
        f"/api/projects/{workspace['project_id']}", headers=token["headers"]
    )
    assert cookie_read.status_code == bearer_read.status_code == 200
    assert cookie_read.json()["projectName"] == bearer_read.json()["projectName"]

    web_only = await bare.get("/api/account/llm-config", headers=token["headers"])
    assert web_only.status_code == 403
    assert web_only.json()["detail"]["code"] == "delegated_scope_forbidden"

    unauthenticated = await bare.get("/api/projects/unknown-project")
    assert unauthenticated.status_code == 401
    assert "resource_metadata=" in unauthenticated.headers["www-authenticate"]

    async with env.factory() as session:
        actor_count = await session.scalar(
            select(func.count(ActorModel.id)).where(
                ActorModel.workspace_id.is_not(None)
            )
        )
        assert actor_count == 1
        owner_row = await session.get(UserModel, owner_id)
        assert owner_row is not None


@pytest.mark.asyncio
async def test_a08_03_project_restriction_and_created_project_association(env):
    owner, _ = await _owner(env, "a08-scope@test.local")
    project_a = await provision_workspace(owner, name="A08 project A")
    project_b = await provision_workspace(owner, name="A08 project B")

    token = await issue_token(
        owner,
        scopes=["projects:read", "requirements:read", "project.create", "collaboration:read"],
        project_access_mode="selected",
        project_ids=[project_a["project_id"]],
    )
    bare = env.make_client()
    allowed = await bare.get(
        f"/api/projects/{project_a['project_id']}", headers=token["headers"]
    )
    assert allowed.status_code == 200
    blocked = await bare.get(
        f"/api/projects/{project_b['project_id']}", headers=token["headers"]
    )
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["code"] == "project_not_authorized"

    listed = await bare.get("/api/projects", headers=token["headers"])
    assert listed.status_code == 200
    assert [item["projectId"] for item in listed.json()] == [project_a["project_id"]]

    aggregated = await bare.get("/api/me/tasks", headers=token["headers"])
    assert aggregated.status_code == 403
    assert aggregated.json()["detail"]["code"] == "account_scope_restricted"

    # 项目限制也必须覆盖从请求体/会话/草稿解析项目资源的入口，而不只是路径参数。
    generation = await issue_token(
        owner,
        scopes=["projects:read", "generation:invoke"],
        project_access_mode="selected",
        project_ids=[project_a["project_id"]],
    )
    body_denied = await bare.post(
        "/api/generation_choice_groups",
        headers=generation["headers"],
        json={"project_id": project_b["project_id"], "generation_type": "actor"},
    )
    assert body_denied.status_code == 403, body_denied.text
    assert body_denied.json()["detail"]["code"] == "project_not_authorized"

    created = await bare.post(
        "/api/blank_projects",
        headers=token["headers"],
        json={"name": "A08 created", "initial_intent": "委托建项", "description": ""},
    )
    assert created.status_code == 200, created.text
    created_project_id = created.json()["projectId"]
    assert created_project_id not in {project_a["project_id"], project_b["project_id"]}

    async with env.factory() as session:
        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == token["connectionId"]
            )
        )
        assert connection is not None
        assert created_project_id in connection.project_ids_json
        assert project_a["project_id"] in connection.project_ids_json
        assert project_b["project_id"] not in connection.project_ids_json

    own_created = await bare.get(
        f"/api/projects/{created_project_id}", headers=token["headers"]
    )
    assert own_created.status_code == 200
    still_allowed_a = await bare.get(
        f"/api/projects/{project_a['project_id']}", headers=token["headers"]
    )
    assert still_allowed_a.status_code == 200
    still_blocked_b = await bare.get(
        f"/api/projects/{project_b['project_id']}", headers=token["headers"]
    )
    assert still_blocked_b.status_code == 403

    read_only = await issue_token(
        owner, scopes=["projects:read"], project_access_mode="selected",
        project_ids=[project_a["project_id"]],
    )
    cannot_create = await bare.post(
        "/api/blank_projects",
        headers=read_only["headers"],
        json={"name": "不应创建", "initial_intent": "无权限", "description": ""},
    )
    assert cannot_create.status_code == 403
    assert cannot_create.json()["detail"]["code"] == "insufficient_scope"


@pytest.mark.asyncio
async def test_a08_03_membership_role_removal_and_deactivation(env):
    owner, _ = await _owner(env, "a08-owner@test.local")
    workspace = await provision_workspace(owner, name="A08 membership")
    project_id = workspace["project_id"]
    branch = workspace["branch"]

    editor = env.make_client()
    editor_id = await register_user(editor, "a08-editor@test.local")
    await add_member(owner, project_id, "a08-editor@test.local", "editor")
    transferred = await owner.patch(
        f"/api/projects/{project_id}/branches/{branch}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert transferred.status_code == 200, transferred.text

    token = await issue_token(
        editor,
        scopes=["projects:read", "requirements:read", "requirements:write"],
    )
    bare = env.make_client()
    revision = await _revision(env, project_id, branch)
    created = await bare.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "编辑者写入", "description": ""},
        headers={**token["headers"], "X-Model-Revision": str(revision)},
    )
    assert created.status_code == 200, created.text

    # 委托 scope 不能绕过分支负责规则：editor 不能写他人负责的分支。
    branches = await owner.get(f"/api/projects/{project_id}/branches")
    main_branch = next(
        item["public_id"] for item in branches.json() if item["name"] == "main"
    )
    owner_branch = await owner.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "a08-owner-branch", "source_branch_public_id": main_branch},
    )
    assert owner_branch.status_code == 201, owner_branch.text
    owner_branch_id = owner_branch.json()["public_id"]
    branch_revision = await _revision(env, project_id, owner_branch_id)
    branch_denied = await bare.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": owner_branch_id},
        json={"name": "跨负责分支写入", "description": ""},
        headers={**token["headers"], "X-Model-Revision": str(branch_revision)},
    )
    assert branch_denied.status_code == 403, branch_denied.text

    async with env.factory() as session:
        member_row = await session.scalar(
            select(ProjectModel).where(ProjectModel.public_id == project_id)
        )
        assert member_row is not None
        from backend.database.model import ProjectMemberModel

        member = await session.scalar(
            select(ProjectMemberModel).where(
                ProjectMemberModel.project_id == member_row.id,
                ProjectMemberModel.user_id == editor_id,
            )
        )
        member.role = "viewer"
        await session.commit()

    revision = await _revision(env, project_id, branch)
    downgraded = await bare.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "降级后写入", "description": ""},
        headers={**token["headers"], "X-Model-Revision": str(revision)},
    )
    assert downgraded.status_code == 403, downgraded.text
    still_reads = await bare.get(
        f"/api/projects/{project_id}", headers=token["headers"]
    )
    assert still_reads.status_code == 200

    await owner.delete(f"/api/projects/{project_id}/members/{member.id}")
    removed = await bare.get(f"/api/projects/{project_id}", headers=token["headers"])
    assert removed.status_code == 404

    refresh_after_removal = await refresh_token(
        owner, client_id=token["clientId"], refresh=token["refresh_token"]
    )
    assert refresh_after_removal.status_code == 200
    assert refresh_after_removal.json()["scope"] == token["scope"]

    async with env.factory() as session:
        await session.execute(
            update(UserModel)
            .where(UserModel.id == editor_id)
            .values(is_active=False)
        )
        await session.commit()
    disabled = await bare.get(
        f"/api/projects/{project_id}",
        headers={"Authorization": f"Bearer {refresh_after_removal.json()['access_token']}"},
    )
    assert disabled.status_code == 401
    assert disabled.json()["detail"] == "account_disabled"


@pytest.mark.asyncio
async def test_a08_02_confidential_client_basic_and_access_token_revoke(env):
    owner, _ = await _owner(env, "a08-confidential@test.local")
    client = await register_oauth_client(
        owner, auth_method="client_secret_basic", scope="projects:read"
    )
    assert client.get("client_secret")
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"], challenge=challenge, scope="projects:read"
    )
    decision = await approve_authorization(owner, params)
    code = parse_redirect(decision["redirectTo"])["code"]

    import base64

    credentials = base64.b64encode(
        f"{client['client_id']}:{client['client_secret']}".encode()
    ).decode()
    token_response = await owner.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
        headers={"Authorization": f"Basic {credentials}"},
    )
    assert token_response.status_code == 200, token_response.text
    access = token_response.json()["access_token"]

    revoked = await owner.post(
        "/oauth/revoke",
        data={"token": access},
        headers={"Authorization": f"Basic {credentials}"},
    )
    assert revoked.status_code == 200
    bare = env.make_client()
    denied = await bare.get(
        "/api/projects", headers={"Authorization": f"Bearer {access}"}
    )
    assert denied.status_code == 401


@pytest.mark.asyncio
async def test_a08_03_concurrent_code_and_refresh_are_single_use(env):
    owner, _ = await _owner(env, "a08-concurrent@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"], challenge=challenge, scope="projects:read"
    )
    decision = await approve_authorization(owner, params)
    code = parse_redirect(decision["redirectTo"])["code"]

    first, second = await asyncio.gather(
        exchange_code(
            owner, client_id=client["client_id"], code=code, verifier=verifier
        ),
        exchange_code(
            owner, client_id=client["client_id"], code=code, verifier=verifier
        ),
    )
    statuses = sorted([first.status_code, second.status_code])
    assert statuses == [200, 400], (first.text, second.text)
    winner = first if first.status_code == 200 else second
    loser = second if first.status_code == 200 else first
    assert loser.json()["error"] == "invalid_grant"

    access_token = winner.json()["access_token"]
    refresh = winner.json()["refresh_token"]
    rotated_a, rotated_b = await asyncio.gather(
        refresh_token(owner, client_id=client["client_id"], refresh=refresh),
        refresh_token(owner, client_id=client["client_id"], refresh=refresh),
    )
    statuses = sorted([rotated_a.status_code, rotated_b.status_code])
    assert statuses == [200, 400], (rotated_a.text, rotated_b.text)
    rotated_winner = rotated_a if rotated_a.status_code == 200 else rotated_b
    rotated_loser = rotated_b if rotated_a.status_code == 200 else rotated_a
    assert rotated_loser.json()["error"] == "invalid_grant"

    bare = env.make_client()
    # 并发刷新中失败的一方重放了已轮换令牌，按 RFC 9700 §4.14.2 撤销整个家族。
    for access in (access_token, rotated_winner.json()["access_token"]):
        assert (
            await bare.get(
                "/api/projects",
                headers={"Authorization": f"Bearer {access}"},
            )
        ).status_code == 401
    successor_refresh = await refresh_token(
        owner,
        client_id=client["client_id"],
        refresh=rotated_winner.json()["refresh_token"],
    )
    assert successor_refresh.status_code == 400
    assert successor_refresh.json()["error"] == "invalid_grant"
    async with env.factory() as session:
        from backend.database.model import OAuthConnectionModel, OAuthTokenModel

        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == decision["connectionId"]
            )
        )
        rows = (
            await session.execute(
                select(OAuthTokenModel).where(
                    OAuthTokenModel.connection_id == connection.id
                )
            )
        ).scalars().all()
        assert rows and all(row.refresh_revoked_at is not None for row in rows)


@pytest.mark.asyncio
async def test_a08_02_connection_management_is_browser_only(env):
    owner, _ = await _owner(env, "a08-connections@test.local")
    token = await issue_token(owner, scopes=["projects:read"])
    bare = env.make_client()

    browser_list = await owner.get("/api/oauth/connections")
    assert browser_list.status_code == 200
    assert [item["id"] for item in browser_list.json()["connections"]] == [
        token["connectionId"]
    ]

    denied = await bare.get("/api/oauth/connections", headers=token["headers"])
    assert denied.status_code == 403
    assert denied.json()["detail"] == "browser_session_required"

    other, _ = await _owner(env, "a08-other@test.local")
    foreign = await other.delete(f"/api/oauth/connections/{token['connectionId']}")
    assert foreign.status_code == 404

    revoked = await owner.delete(f"/api/oauth/connections/{token['connectionId']}")
    assert revoked.status_code == 200
    after = await bare.get("/api/projects", headers=token["headers"])
    assert after.status_code == 401
    empty = await owner.get("/api/oauth/connections")
    assert empty.json()["connections"] == []


@pytest.mark.asyncio
async def test_a08_02_consent_denied_and_dcr_validation(env):
    owner, _ = await _owner(env, "a08-deny@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    _verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"], challenge=challenge, scope="projects:read"
    )
    denied = await owner.post(
        "/api/oauth/authorization-decision",
        json={**params, "decision": "deny"},
    )
    assert denied.status_code == 200
    redirect = parse_redirect(denied.json()["redirectTo"])
    assert redirect["error"] == "access_denied"
    assert redirect["state"] == "a08-state"
    assert redirect["iss"] == core_config.PUBLIC_BASE_URL

    bad_redirect = await owner.post(
        "/oauth/register",
        json={
            "client_name": "bad",
            "redirect_uris": ["http://example.com/callback"],
        },
    )
    assert bad_redirect.status_code == 400
    assert bad_redirect.json()["error"] == "invalid_redirect_uri"

    missing = await owner.post("/oauth/register", json={"client_name": "bad"})
    assert missing.status_code == 400
    assert missing.json()["error"] == "invalid_redirect_uri"

    bad_method = await owner.post(
        "/oauth/register",
        json={
            "client_name": "bad",
            "redirect_uris": [REDIRECT_URI],
            "token_endpoint_auth_method": "private_key_jwt",
        },
    )
    assert bad_method.status_code == 400
    assert bad_method.json()["error"] == "invalid_client_metadata"

    bad_scope = await owner.post(
        "/oauth/register",
        json={
            "client_name": "bad",
            "redirect_uris": [REDIRECT_URI],
            "scope": "projects:read superpowers:all",
        },
    )
    assert bad_scope.status_code == 400
    assert bad_scope.json()["error"] == "invalid_client_metadata"

    unauthenticated = await env.make_client().post(
        "/api/oauth/authorization-decision",
        json={**params, "decision": "approve"},
    )
    assert unauthenticated.status_code == 401
