from __future__ import annotations

import asyncio
import sys
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from sqlalchemy import select

from backend.application.context import DelegationScope, Principal
from backend.core.config import OAUTH_MCP_RESOURCE
from backend.database import database as database_module
from backend.database.database import AsyncSessionLocal
from backend.database.model import ProjectModel
from backend.main import app
from backend.mcp.auth import MCPPrincipalContext
from backend.mcp.server import server

SCOPES = {"projects:read", "requirements:read", "requirements:write"}


@pytest.fixture(autouse=True)
def _isolated_mcp_write_entry_db(mcp_env, monkeypatch):
    # This module drives the real HTTP/MCP entry; never fall back to a
    # persistent local test database whose schema can lag the ORM.
    monkeypatch.setattr(database_module, "engine", mcp_env.engine)
    monkeypatch.setattr(sys.modules[__name__], "AsyncSessionLocal", mcp_env.factory)
    return mcp_env


def _context(user_id: int) -> MCPPrincipalContext:
    return MCPPrincipalContext(
        principal=Principal(
            user_id=user_id,
            delegation=DelegationScope(
                connection_public_id="conn-b01-mcp",
                client_id="client-b01-mcp",
                resource=OAUTH_MCP_RESOURCE,
                scopes=frozenset(SCOPES),
                project_access_mode="all",
                project_ids=frozenset(),
            ),
        ),
        access_token=AccessToken(
            token="test-token",
            client_id="client-b01-mcp",
            scopes=sorted(SCOPES),
            resource=OAUTH_MCP_RESOURCE,
            subject=str(user_id),
            claims={
                "user_id": user_id,
                "connection_public_id": "conn-b01-mcp",
                "project_access_mode": "all",
                "project_ids": [],
            },
        ),
    )


def test_b01_apply_changes_is_reachable_through_mcp_tool_entry():
    client = TestClient(app)
    client.__enter__()
    try:
        email = f"b01-mcp-{uuid.uuid4().hex}@test.com"
        registered = client.post(
            "/api/auth/register", json={"email": email, "password": "b01-password"}
        )
        assert registered.status_code == 200
        user_id = registered.json()["id"]
        assert client.post(
            "/api/auth/login", json={"email": email, "password": "b01-password"}
        ).status_code == 200
        project = client.post(
            "/api/blank_projects",
            json={"name": "B01 MCP Tool", "initial_intent": "tool entry"},
        )
        assert project.status_code == 200
        project_id = project.json()["projectId"]
        branch_id = project.json()["editableBranchId"]
        ctx = _context(user_id)
        with patch("backend.mcp.tools._context", return_value=ctx):
            result = asyncio.run(
                server.call_tool(
                    "apply_changes",
                    {
                        "project_ref": project_id,
                        "branch_ref": branch_id,
                        "operations": [
                            {
                                "op": "create",
                                "kind": "actor",
                                "client_ref": "mcp",
                                "fields": {"name": "MCP Buyer"},
                            }
                        ],
                        "expected_model_revision": 1,
                        "idempotency_key": "b01-mcp-call",
                    },
                )
            )
        assert result.is_error is False
        assert result.structured_content["ok"] is True
        assert result.structured_content["tool"] == "apply_changes"
        assert result.structured_content["refs"]["mcp"]["kind"] == "actor"

        async def actor_count():
            async with AsyncSessionLocal() as session:
                internal = await session.scalar(
                    select(ProjectModel.id).where(ProjectModel.public_id == project_id)
                )
                from backend.database.model import ActorModel

                return len(
                    (
                        await session.scalars(
                            select(ActorModel).where(ActorModel.project_id == internal)
                        )
                    ).all()
                )

        assert asyncio.run(actor_count()) == 1
    finally:
        client.__exit__(None, None, None)
