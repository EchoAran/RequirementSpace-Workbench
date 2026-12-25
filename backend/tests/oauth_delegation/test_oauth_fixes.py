"""A08 复验修复：grant、scope、刷新重用与签发事务内账号/连接检查。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, update

from backend.database.model import (
    OAuthAuthorizationCodeModel,
    OAuthConnectionModel,
    OAuthTokenModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.oauth_delegation.helpers import (
    approve_authorization,
    authorization_params,
    exchange_code,
    issue_token,
    parse_redirect,
    pkce_pair,
    refresh_token,
    register_oauth_client,
)


async def _owner(env, email: str):
    client = env.make_client()
    user_id = await register(client, email)
    return client, user_id


async def _code_for(owner, client, *, scope="projects:read"):
    verifier, challenge = pkce_pair()
    params = authorization_params(
        client_id=client["client_id"], challenge=challenge, scope=scope
    )
    decision = await approve_authorization(owner, params)
    code = parse_redirect(decision["redirectTo"])["code"]
    return code, verifier, decision["connectionId"]


async def _token_counts(env) -> int:
    async with env.factory() as session:
        return int(await session.scalar(select(func.count()).select_from(OAuthTokenModel)))


@pytest.mark.asyncio
async def test_code_only_client_gets_no_refresh_and_cannot_refresh(env):
    owner, _ = await _owner(env, "a08-code-only@test.local")
    client = await register_oauth_client(
        owner,
        scope="projects:read",
        grant_types=["authorization_code"],
    )
    code, verifier, connection_id = await _code_for(owner, client)
    exchanged = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier
    )
    assert exchanged.status_code == 200, exchanged.text
    assert "refresh_token" not in exchanged.json()

    async with env.factory() as session:
        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == connection_id
            )
        )
        row = await session.scalar(
            select(OAuthTokenModel).where(
                OAuthTokenModel.connection_id == connection.id
            )
        )
        assert row is not None
        assert row.refresh_token_hash is None
        assert row.refresh_expires_at is None
        count = await session.scalar(select(func.count()).select_from(OAuthTokenModel))

    refresh = await refresh_token(
        owner, client_id=client["client_id"], refresh="not-issued"
    )
    assert refresh.status_code == 400
    assert refresh.json()["error"] == "unauthorized_client"
    assert await _token_counts(env) == count


@pytest.mark.asyncio
async def test_disabled_subject_code_exchange_does_not_consume_or_issue(env):
    owner, user_id = await _owner(env, "a08-disabled-code@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    code, verifier, _ = await _code_for(owner, client)
    count_before = await _token_counts(env)

    async with env.factory() as session:
        await session.execute(
            update(UserModel).where(UserModel.id == user_id).values(is_active=False)
        )
        await session.commit()

    denied = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier
    )
    assert denied.status_code == 400
    assert denied.json()["error"] == "invalid_grant"
    assert await _token_counts(env) == count_before
    async with env.factory() as session:
        row = await session.scalar(
            select(OAuthAuthorizationCodeModel).where(
                OAuthAuthorizationCodeModel.client_id == client["client_id"]
            )
        )
        assert row is not None and row.used_at is None


@pytest.mark.asyncio
async def test_revoked_connection_code_exchange_does_not_consume_or_issue(env):
    owner, _ = await _owner(env, "a08-revoked-code@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    code, verifier, connection_id = await _code_for(owner, client)
    count_before = await _token_counts(env)
    revoked = await owner.delete(f"/api/oauth/connections/{connection_id}")
    assert revoked.status_code == 200, revoked.text

    denied = await exchange_code(
        owner, client_id=client["client_id"], code=code, verifier=verifier
    )
    assert denied.status_code == 400
    assert denied.json()["error"] == "invalid_grant"
    assert await _token_counts(env) == count_before
    async with env.factory() as session:
        row = await session.scalar(
            select(OAuthAuthorizationCodeModel).where(
                OAuthAuthorizationCodeModel.client_id == client["client_id"]
            )
        )
        assert row is not None and row.used_at is None


@pytest.mark.asyncio
async def test_disabled_subject_refresh_does_not_rotate_or_issue(env):
    owner, user_id = await _owner(env, "a08-disabled-refresh@test.local")
    token = await issue_token(owner, scopes=["projects:read"])
    count_before = await _token_counts(env)
    async with env.factory() as session:
        await session.execute(
            update(UserModel).where(UserModel.id == user_id).values(is_active=False)
        )
        await session.commit()

    denied = await refresh_token(
        owner, client_id=token["clientId"], refresh=token["refresh_token"]
    )
    assert denied.status_code == 400
    assert denied.json()["error"] == "invalid_grant"
    assert await _token_counts(env) == count_before
    async with env.factory() as session:
        row = await session.scalar(
            select(OAuthTokenModel).where(
                OAuthTokenModel.refresh_token_hash.is_not(None)
            )
        )
        assert row is not None
        assert row.refresh_rotated_at is None
        assert row.refresh_revoked_at is None


@pytest.mark.asyncio
async def test_revoked_connection_refresh_does_not_rotate_or_issue(env):
    owner, _ = await _owner(env, "a08-revoked-refresh@test.local")
    token = await issue_token(owner, scopes=["projects:read"])
    count_before = await _token_counts(env)
    revoked = await owner.delete(f"/api/oauth/connections/{token['connectionId']}")
    assert revoked.status_code == 200, revoked.text

    denied = await refresh_token(
        owner, client_id=token["clientId"], refresh=token["refresh_token"]
    )
    assert denied.status_code == 400
    assert denied.json()["error"] == "invalid_grant"
    assert await _token_counts(env) == count_before


@pytest.mark.asyncio
async def test_refresh_with_unknown_scope_is_invalid_scope_and_no_state_change(env):
    owner, _ = await _owner(env, "a08-refresh-scope@test.local")
    token = await issue_token(owner, scopes=["projects:read"])
    count_before = await _token_counts(env)
    denied = await owner.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": token["clientId"],
            "refresh_token": token["refresh_token"],
            "scope": "projects:read superpowers:all",
        },
    )
    assert denied.status_code == 400, denied.text
    assert denied.json()["error"] == "invalid_scope"
    assert await _token_counts(env) == count_before
    async with env.factory() as session:
        row = await session.scalar(
            select(OAuthTokenModel).where(
                OAuthTokenModel.refresh_token_hash.is_not(None)
            )
        )
        assert row is not None
        assert row.refresh_rotated_at is None
        assert row.refresh_revoked_at is None


@pytest.mark.asyncio
async def test_refresh_reuse_revokes_current_family(env):
    owner, _ = await _owner(env, "a08-refresh-reuse@test.local")
    first = await issue_token(owner, scopes=["projects:read"])
    rotated = await refresh_token(
        owner, client_id=first["clientId"], refresh=first["refresh_token"]
    )
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()

    reused = await refresh_token(
        owner, client_id=first["clientId"], refresh=first["refresh_token"]
    )
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"

    current_refresh = await refresh_token(
        owner, client_id=first["clientId"], refresh=second["refresh_token"]
    )
    assert current_refresh.status_code == 400
    assert current_refresh.json()["error"] == "invalid_grant"

    bare = env.make_client()
    for access in (first["access_token"], second["access_token"]):
        denied = await bare.get(
            "/api/projects", headers={"Authorization": f"Bearer {access}"}
        )
        assert denied.status_code == 401

    async with env.factory() as session:
        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == first["connectionId"]
            )
        )
        rows = (
            await session.execute(
                select(OAuthTokenModel).where(
                    OAuthTokenModel.connection_id == connection.id
                )
            )
        ).scalars().all()
        assert rows
        assert all(row.refresh_revoked_at is not None for row in rows)


@pytest.mark.asyncio
async def test_refresh_scope_cannot_expand_registered_client_scope(env):
    owner, _ = await _owner(env, "a08-refresh-expand@test.local")
    client = await register_oauth_client(owner, scope="projects:read")
    token = await issue_token(
        owner, scopes=["projects:read"], client=client
    )
    denied = await owner.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client["client_id"],
            "refresh_token": token["refresh_token"],
            "scope": "projects:read requirements:read",
        },
    )
    assert denied.status_code == 400
    assert denied.json()["error"] == "invalid_scope"
