"""B01-06/B01-07: MCP 显式重诊断的共享登记、提交后调度、发布与撤权。"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActivityEventModel,
    OAuthConnectionModel,
    OperationReceiptModel,
    PerceptionJobModel,
    PerceptionSlotModel,
)
from backend.mcp.auth import AccessTokenVerifier, principal_from_access_token
from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, provision, register
from backend.tests.oauth_delegation.helpers import API_RESOURCE, MCP_RESOURCE, issue_token
from backend.tests.mcp.conftest import build_context
from backend.tests.mcp.test_capability_surface import ALL_SCOPES
from backend.tests.mcp.test_capability_surface import _call


class _PerceptionModelHandler(BaseHTTPRequestHandler):
    received: list[dict] = []
    block_event: threading.Event | None = None

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        _PerceptionModelHandler.received.append(body)
        event = _PerceptionModelHandler.block_event
        if event is not None:
            event.wait(timeout=15)
        prompt_text = json.dumps(body, ensure_ascii=False)
        if "系统能力（features tree）" in prompt_text:
            payload = {
                "perception_kind": "功能模块结点",
                "perception_description": "需要补充支付功能模块。原因：用户需求包含支付。如何补充：新增支付功能。",
            }
        else:
            payload = {"perception_description": "不需要"}
        content = json.dumps(payload, ensure_ascii=False)
        response = json.dumps(
            {
                "id": "b01-perception-controlled",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        return


@pytest.fixture
def perception_model(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    _PerceptionModelHandler.received = []
    _PerceptionModelHandler.block_event = None
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), _PerceptionModelHandler)
    thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http_server.server_address[1]}"
    finally:
        event = _PerceptionModelHandler.block_event
        if event is not None:
            event.set()
        http_server.shutdown()
        http_server.server_close()
        thread.join(timeout=2)


async def _setup_project(mcp_env, model_url: str):
    client = mcp_env.make_client()
    email = f"b01-rediagnose-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    configured = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": model_url,
            "api_key": "controlled-key",
            "model_name": "controlled-model",
        },
    )
    assert configured.status_code == 200, configured.text
    response = await provision(
        client,
        name="B01 rediagnose",
        intent="支持买家下单并支付",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    fixture = await _call(
        "apply_changes",
        {
            "project_ref": body["projectId"],
            "branch_ref": body["editableBranchId"],
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "buyer",
                    "fields": {"name": "买家", "description": "提交订单"},
                },
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "order",
                    "fields": {
                        "name": "下单",
                        "description": "提交订单",
                        "actors": [{"kind": "actor", "client_ref": "buyer"}],
                    },
                },
                {
                    "op": "create",
                    "kind": "scenario",
                    "client_ref": "happy",
                    "fields": {
                        "name": "下单成功",
                        "content": "买家提交订单",
                        "feature": {"kind": "feature", "client_ref": "order"},
                        "actor": {"kind": "actor", "client_ref": "buyer"},
                    },
                },
                {
                    "op": "create",
                    "kind": "acceptance_criterion",
                    "fields": {
                        "content": "订单创建成功",
                        "scenario": {"kind": "scenario", "client_ref": "happy"},
                    },
                },
            ],
            "expected_model_revision": body["modelRevision"],
            "idempotency_key": f"b01-what-fixture-{uuid.uuid4().hex}",
        },
        build_context(user_id, scopes=ALL_SCOPES),
    )
    assert fixture["affected"], fixture
    return client, user_id, body["projectId"], body["editableBranchId"]


async def _counts(mcp_env) -> dict[str, int]:
    async with mcp_env.factory() as session:
        return {
            "jobs": int(
                await session.scalar(
                    select(func.count()).select_from(PerceptionJobModel)
                )
            ),
            "slots": int(
                await session.scalar(
                    select(func.count()).select_from(PerceptionSlotModel)
                )
            ),
            "receipts": int(
                await session.scalar(
                    select(func.count()).select_from(OperationReceiptModel)
                )
            ),
            "activity": int(
                await session.scalar(
                    select(func.count()).select_from(ActivityEventModel)
                )
            ),
        }


async def _mcp_context(client, user_id, scopes: list[str]):
    token = await issue_token(
        client,
        scopes=scopes,
        resource=MCP_RESOURCE,
    )
    access = await AccessTokenVerifier().verify_token(token["access_token"])
    assert access is not None
    return (
        principal_from_access_token(access),
        token,
        access.claims.get("connection_internal_id"),
    )


def _execution_ref(result: dict) -> str:
    def walk(value):
        if isinstance(value, dict):
            for key in ("execution_ref", "executionRef"):
                if value.get(key):
                    return value[key]
            for item in value.values():
                found = walk(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = walk(item)
                if found:
                    return found
        return None

    found = walk(result)
    assert found, json.dumps(result, ensure_ascii=False)
    return found


@pytest.mark.asyncio
async def test_b01_mcp_rediagnose_runs_shared_job_flow_to_terminal(
    mcp_env, perception_model
):
    client, user_id, project_id, branch_id = await _setup_project(
        mcp_env, perception_model
    )
    context, _token, connection_id = await _mcp_context(
        client,
        user_id,
        ["generation:invoke", "diagnostics:read"],
    )
    assert connection_id is not None

    initial = await _call(
        "rediagnose_next_suggestion",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "stage": "what",
        },
        context,
    )
    execution_ref = _execution_ref(initial)
    assert initial["result"]["suggestion"]["status"] == "running"

    terminal = None
    for _ in range(200):
        status = await _call(
            "get_next_suggestion",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "stage": "what",
                "view": "status",
                "execution_ref": execution_ref,
            },
            context,
        )
        suggestion = status["result"]["suggestion"]
        if suggestion.get("status") != "running" and "RUNNING" not in suggestion.get("code", ""):
            terminal = suggestion
            break
        await asyncio.sleep(0.05)
    assert terminal is not None
    assert terminal["status"] == "ready"
    assert terminal["code"] == "FEATURE_BRANCH_SLOT"

    async with mcp_env.factory() as session:
        jobs = (
            await session.scalars(
                select(PerceptionJobModel)
                .where(PerceptionJobModel.project_id.is_not(None))
                .order_by(PerceptionJobModel.id)
            )
        ).all()
    jobs = [
        job
        for job in jobs
        if (job.input_basis_json or {}).get("_execution_ref") == execution_ref
    ]
    assert len(jobs) == 2
    assert sorted(job.status for job in jobs) == ["done_empty", "done_with_slot"]
    assert sorted(job.perception_kind for job in jobs) == ["ACTOR", "FEATURE"]
    for job in jobs:
        assert job.triggered_by_user_id == user_id
        assert (job.input_basis_json or {}).get("_requested_by_connection_id") == connection_id
    assert len(_PerceptionModelHandler.received) == 2

    async with mcp_env.factory() as session:
        slots = int(
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
        )
    assert slots == 1

    # Status GET must stay read-only and must not invoke the model.
    before = await _counts(mcp_env)
    model_calls = len(_PerceptionModelHandler.received)
    for _ in range(3):
        await _call(
            "get_next_suggestion",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "stage": "what",
                "view": "status",
                "execution_ref": execution_ref,
            },
            context,
        )
    assert await _counts(mcp_env) == before
    assert len(_PerceptionModelHandler.received) == model_calls


@pytest.mark.asyncio
async def test_b01_mcp_rediagnose_revoked_connection_publishes_no_slot(
    mcp_env, perception_model
):
    client, user_id, project_id, branch_id = await _setup_project(
        mcp_env, perception_model
    )
    context, token, connection_id = await _mcp_context(
        client,
        user_id,
        ["generation:invoke", "diagnostics:read"],
    )
    assert connection_id is not None
    _PerceptionModelHandler.block_event = threading.Event()
    initial = await _call(
        "rediagnose_next_suggestion",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "stage": "what",
        },
        context,
    )
    execution_ref = _execution_ref(initial)
    for _ in range(200):
        if _PerceptionModelHandler.received:
            break
        await asyncio.sleep(0.05)
    assert _PerceptionModelHandler.received

    async with mcp_env.factory() as session:
        connection = await session.get(OAuthConnectionModel, connection_id)
        assert connection is not None
        connection_public_id = connection.public_id
    revoked = await client.delete(
        f"/api/oauth/connections/{connection_public_id}"
    )
    assert revoked.status_code == 200, revoked.text
    _PerceptionModelHandler.block_event.set()

    for _ in range(200):
        async with mcp_env.factory() as session:
            failed_job = await session.scalar(
                select(PerceptionJobModel).where(
                    PerceptionJobModel.error_message == "requestor_revoked"
                )
            )
        if failed_job is not None:
            break
        await asyncio.sleep(0.05)
    assert failed_job is not None
    assert failed_job.triggered_by_user_id == user_id
    assert (failed_job.input_basis_json or {}).get(
        "_requested_by_connection_id"
    ) == connection_id

    async with mcp_env.factory() as session:
        slots = int(
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
        )
    assert slots == 0

    # Read status through a still-valid read connection and verify no writes.
    api_token = await issue_token(
        client,
        scopes=["diagnostics:read"],
        resource=API_RESOURCE,
    )
    before = await _counts(mcp_env)
    status = await client.get(
        f"/api/projects/{project_id}/next-suggestion/rediagnose/status",
        params={
            "stage": "what",
            "branch": branch_id,
            "execution_ref": execution_ref,
        },
        headers=api_token["headers"],
    )
    assert status.status_code == 200, status.text
    assert status.json()["suggestion"]["status"] == "failed"
    assert await _counts(mcp_env) == before


@pytest.mark.asyncio
async def test_b01_http_rediagnose_uses_same_shared_job_flow(
    mcp_env, perception_model
):
    client, user_id, project_id, branch_id = await _setup_project(
        mcp_env, perception_model
    )
    token = await issue_token(
        client,
        scopes=["generation:invoke", "diagnostics:read"],
        resource=API_RESOURCE,
    )
    access = await AccessTokenVerifier().verify_token(token["access_token"])
    assert access is not None
    connection_id = access.claims.get("connection_internal_id")
    assert connection_id is not None

    initial = await client.post(
        f"/api/projects/{project_id}/next-suggestion/rediagnose",
        params={"branch": branch_id},
        json={"stage": "what"},
        headers=token["headers"],
    )
    assert initial.status_code == 200, initial.text
    execution_ref = _execution_ref(initial.json())
    assert initial.json()["suggestion"]["status"] == "running"

    terminal = None
    for _ in range(200):
        status = await client.get(
            f"/api/projects/{project_id}/next-suggestion/rediagnose/status",
            params={
                "stage": "what",
                "branch": branch_id,
                "execution_ref": execution_ref,
            },
            headers=token["headers"],
        )
        assert status.status_code == 200, status.text
        suggestion = status.json()["suggestion"]
        if suggestion.get("status") != "running" and "RUNNING" not in suggestion.get("code", ""):
            terminal = suggestion
            break
        await asyncio.sleep(0.05)
    assert terminal is not None
    assert terminal["status"] == "ready"
    assert terminal["code"] == "FEATURE_BRANCH_SLOT"

    async with mcp_env.factory() as session:
        jobs = (
            await session.scalars(
                select(PerceptionJobModel).order_by(PerceptionJobModel.id)
            )
        ).all()
    jobs = [
        job
        for job in jobs
        if (job.input_basis_json or {}).get("_execution_ref") == execution_ref
    ]
    assert len(jobs) == 2
    assert sorted(job.status for job in jobs) == ["done_empty", "done_with_slot"]
    for job in jobs:
        assert job.triggered_by_user_id == user_id
        assert (job.input_basis_json or {}).get("_requested_by_connection_id") == connection_id
    assert len(_PerceptionModelHandler.received) == 2

    async with mcp_env.factory() as session:
        slots = int(
            await session.scalar(
                select(func.count()).select_from(PerceptionSlotModel)
            )
        )
    assert slots == 1
