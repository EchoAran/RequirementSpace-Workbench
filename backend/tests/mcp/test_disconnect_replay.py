"""B01-02/B01-03: 真实断线后的原键恢复、旧 HEAD 拒绝与跨分支引用拒绝。"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import uuid

import httpx
import pytest
import uvicorn

from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, register
from backend.tests.mcp.conftest import build_context
from backend.tests.mcp.test_capability_surface import (
    ALL_SCOPES,
    _call,
    _call_error,
    _new_project,
    _revision,
)


@pytest.mark.asyncio
async def test_b01_network_disconnect_then_same_key_mcp_replay(mcp_env):
    from backend.main import app
    from backend.tests.mcp.conftest import build_context as make_context

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="off",
    )
    uvicorn_server = uvicorn.Server(server_config)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
            for _ in range(100):
                try:
                    health = await client.get("/api/health", timeout=2.0)
                    if health.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("local uvicorn did not start")

            email = f"b01-disconnect-{uuid.uuid4().hex}@test.local"
            user_id = await register(client, email)
            await login(client, email)
            cookie = client.cookies.get("auth_session")
            assert cookie
            name = f"B01 Disconnect {uuid.uuid4().hex[:6]}"
            payload = {
                "name": name,
                "initial_intent": "disconnect replay",
                "description": "",
            }
            idempotency_key = f"b01-disconnect-{uuid.uuid4().hex}"
            body = json.dumps(payload).encode("utf-8")
            request = (
                f"POST /api/blank_projects HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Idempotency-Key: {idempotency_key}\r\n"
                f"Cookie: auth_session={cookie}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8") + body
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(request)
            await writer.drain()
            await asyncio.sleep(0.2)
            writer.close()
            await writer.wait_closed()

            created = []
            for _ in range(100):
                projects = await client.get("/api/projects")
                assert projects.status_code == 200, projects.text
                created = [
                    item
                    for item in projects.json()
                    if item.get("name") == name
                ]
                if created:
                    break
                await asyncio.sleep(0.05)
            assert created, "server did not commit the disconnected write"
            project_ref = created[0].get("projectId") or created[0].get("project_id")

        context = make_context(user_id, scopes=ALL_SCOPES)
        replay = await _call(
            "create_project",
            {
                "name": name,
                "initial_intent": "disconnect replay",
                "description": "",
                "idempotency_key": idempotency_key,
            },
            context,
        )
        assert replay["replayed"] is True
        assert replay.get("project_ref") == project_ref

        async with mcp_env.factory() as session:
            from sqlalchemy import func, select

            from backend.database.model import ProjectModel

            count = await session.scalar(
                select(func.count())
                .select_from(ProjectModel)
                .where(ProjectModel.public_id == project_ref)
            )
            assert count == 1
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=10)


@pytest.mark.asyncio
async def test_b01_stale_head_and_cross_branch_reference_are_rejected(mcp_env):
    client, user_id, project_id, branch_id, _main_id, revision = await _new_project(
        mcp_env
    )
    context = build_context(user_id, scopes=ALL_SCOPES)
    first = await _call(
        "apply_and_commit",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "branch-actor",
                    "fields": {"name": "Branch Actor", "description": ""},
                }
            ],
            "message": "first branch commit",
            "expected_model_revision": 1,
            "idempotency_key": "b01-stale-head-commit-1",
        },
        context,
    )
    first_head = first["commit"]["public_id"]
    second = await _call(
        "apply_and_commit",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "second-actor",
                    "fields": {"name": "Second Actor", "description": ""},
                }
            ],
            "message": "second branch commit",
            "expected_model_revision": 2,
            "expected_head_commit_public_id": first_head,
            "idempotency_key": "b01-stale-head-commit-2",
        },
        context,
    )
    second_head = second["commit"]["public_id"]
    assert second_head != first_head
    current = await _revision(client, project_id, branch_id)
    stale = await _call_error(
        "create_commit",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "message": "stale head commit",
            "expected_model_revision": current,
            "expected_head_commit_public_id": first_head,
            "idempotency_key": "b01-stale-head-reject",
        },
        context,
    )
    assert stale["ok"] is False
    assert stale["error"]["status"] == 409

    # A reference created on another branch must not be editable from this branch.
    other_branch = await _call(
        "create_branch",
        {
            "project_ref": project_id,
            "name": "other-branch",
            "source_branch_public_id": branch_id,
            "idempotency_key": "b01-cross-branch-create",
        },
        context,
    )
    other_ref = other_branch["branch_ref"]
    branch_revision = await _revision(client, project_id, branch_id)
    branch_only = await _call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "only-a",
                    "fields": {"name": "Only On Branch A", "description": ""},
                }
            ],
            "expected_model_revision": branch_revision,
            "idempotency_key": "b01-only-branch-a",
        },
        context,
    )
    actor_uuid = branch_only["refs"]["only-a"]["logical_uuid"]
    cross = await _call_error(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": other_ref,
            "operations": [
                {
                    "op": "update",
                    "kind": "actor",
                    "ref": {"kind": "actor", "logical_uuid": actor_uuid},
                    "fields": {"name": "Cross Branch Edit"},
                }
            ],
            "expected_model_revision": 1,
            "idempotency_key": "b01-cross-branch-reject",
        },
        context,
    )
    assert cross["ok"] is False
