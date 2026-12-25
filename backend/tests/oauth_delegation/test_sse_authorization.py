"""A08 第三轮：SSE 持续流复用 access token 授权解析。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from backend.api.modules.project_lifecycle.routes.project import (
    _ensure_stream_authorized,
)
from backend.core.security import hash_session_token
from backend.database.model import (
    OAuthConnectionModel,
    OAuthTokenModel,
    ProjectModel,
    UserModel,
    beijing_now,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace


async def _seed_token(
    env,
    *,
    user_id: int,
    project_id: int,
    suffix: str,
    access_revoked: bool = False,
    expired: bool = False,
    connection_revoked: bool = False,
) -> tuple[str, int]:
    token = f"stream-{suffix}"
    now = beijing_now()
    async with env.factory() as session:
        connection = OAuthConnectionModel(
            public_id=f"conn-stream-{suffix}",
            user_id=user_id,
            client_id="client-stream",
            client_name="SSE client",
            resource="https://workbench.example.test/api",
            scopes_json=["requirements:read"],
            project_access_mode="all",
            project_ids_json=[],
            revoked_at=now if connection_revoked else None,
        )
        session.add(connection)
        await session.flush()
        session.add(
            OAuthTokenModel(
                connection_id=connection.id,
                user_id=user_id,
                client_id="client-stream",
                access_token_hash=hash_session_token(token),
                refresh_token_hash=None,
                scope="requirements:read",
                resource="https://workbench.example.test/api",
                access_expires_at=(
                    now - timedelta(seconds=1)
                    if expired
                    else now + timedelta(hours=1)
                ),
                refresh_expires_at=None,
                access_revoked_at=now if access_revoked else None,
                refresh_revoked_at=None,
            )
        )
        await session.commit()
        return token, project_id


async def _project_db_id(env, public_id: str) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(ProjectModel.id).where(ProjectModel.public_id == public_id)
            )
        )


@pytest.mark.asyncio
async def test_stream_authorization_checks_access_expiry_family_and_connection(env):
    client = env.make_client()
    await register(client, "a08-sse-token@test.local")
    async with env.factory() as session:
        user_id = int(
            await session.scalar(
                select(UserModel.id).where(
                    UserModel.email == "a08-sse-token@test.local"
                )
            )
        )
    workspace = await provision_workspace(client, name="SSE token checks")
    project_id = await _project_db_id(env, workspace["project_id"])

    active, _ = await _seed_token(
        env, user_id=user_id, project_id=project_id, suffix="active"
    )
    revoked, _ = await _seed_token(
        env, user_id=user_id, project_id=project_id, suffix="revoked", access_revoked=True
    )
    expired, _ = await _seed_token(
        env, user_id=user_id, project_id=project_id, suffix="expired", expired=True
    )
    family, _ = await _seed_token(
        env, user_id=user_id, project_id=project_id, suffix="family", access_revoked=True
    )
    connection, _ = await _seed_token(
        env,
        user_id=user_id,
        project_id=project_id,
        suffix="connection",
        connection_revoked=True,
    )

    async with env.factory() as session:
        await _ensure_stream_authorized(
            session, project_id=project_id, user_id=user_id, access_token=active
        )
        await _ensure_stream_authorized(
            session, project_id=project_id, user_id=user_id, access_token=None
        )
        for token in (revoked, expired, family, connection):
            with pytest.raises(PermissionError):
                await _ensure_stream_authorized(
                    session,
                    project_id=project_id,
                    user_id=user_id,
                    access_token=token,
                )
