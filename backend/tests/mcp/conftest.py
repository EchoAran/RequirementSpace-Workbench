"""B01 MCP 用例共用夹具：隔离 SQLite、受控模型与客户端上下文。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mcp.server.auth.provider import AccessToken

from backend.application.context import DelegationScope, Principal
from backend.core.config import OAUTH_MCP_RESOURCE
from backend.mcp.auth import MCPPrincipalContext
from backend.tests.project_lifecycle.conftest import env  # noqa: F401


@pytest.fixture
async def mcp_env(env, monkeypatch):
    """让 MCP 适配器与会话使用同一隔离数据库。"""
    monkeypatch.setattr("backend.mcp.write_adapter.AsyncSessionLocal", env.factory)
    monkeypatch.setattr("backend.mcp.capability_adapter.AsyncSessionLocal", env.factory)
    monkeypatch.setattr("backend.mcp.auth.AsyncSessionLocal", env.factory)
    monkeypatch.setattr(
        "backend.api.modules.diagnosis_quality.perception.application.job_executor.AsyncSessionLocal",
        env.factory,
    )
    yield env


class _ControlledModelHandler(BaseHTTPRequestHandler):
    received: list[dict] = []
    payload: dict = {}

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        _ControlledModelHandler.received.append(
            {"path": self.path, "body": json.loads(body)}
        )
        content = json.dumps(self.payload, ensure_ascii=False)
        response = json.dumps(
            {
                "id": "b01-controlled",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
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
def controlled_model(monkeypatch):
    """本地受控 OpenAI 兼容模型端点；仅用于验证生成链路。"""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    _ControlledModelHandler.received = []
    _ControlledModelHandler.payload = {
        "scenario_acceptance_criteria": [
            {
                "scenario_id": 1,
                "acceptance_criteria": [
                    "给定用户已登录工作台",
                    "当用户提交结构化场景时，系统返回验收建议",
                    "则建议包含可验证的验收条件",
                ],
            }
        ]
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ControlledModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def build_context(
    user_id: int,
    *,
    scopes: set[str] | None = None,
    project_access_mode: str = "all",
    project_ids: list[str] | None = None,
    connection_public_id: str = "conn-b01-test",
) -> MCPPrincipalContext:
    effective_scopes = set(scopes if scopes is not None else {"projects:read"})
    return MCPPrincipalContext(
        principal=Principal(
            user_id=user_id,
            delegation=DelegationScope(
                connection_public_id=connection_public_id,
                client_id="client-b01-test",
                resource=OAUTH_MCP_RESOURCE,
                scopes=frozenset(effective_scopes),
                project_access_mode=project_access_mode,
                project_ids=frozenset(project_ids or ()),
            ),
        ),
        access_token=AccessToken(
            token="test-token",
            client_id="client-b01-test",
            scopes=sorted(effective_scopes),
            resource=OAUTH_MCP_RESOURCE,
            subject=str(user_id),
            claims={
                "user_id": user_id,
                "connection_public_id": connection_public_id,
                "project_access_mode": project_access_mode,
                "project_ids": list(project_ids or ()),
            },
        ),
    )
