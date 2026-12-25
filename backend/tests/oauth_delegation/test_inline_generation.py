"""A08 复验修复：零项目结构化场景直接生成验收建议（受控模型）。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ChoiceGroupModel,
    GenerativeDraftModel,
    ProjectModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
)
from backend.tests.project_lifecycle.helpers import register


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
                "id": "a08-controlled",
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
def controlled_model():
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


async def _count(session, model) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


@pytest.mark.asyncio
async def test_zero_project_inline_acceptance_criteria_generation(
    env, controlled_model, monkeypatch
):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    client = env.make_client()
    await register(client, "a08-inline-gen@test.local")
    assert (await client.get("/api/projects")).json() == []

    configured = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": controlled_model,
            "api_key": "controlled-key",
            "model_name": "controlled-model",
        },
    )
    assert configured.status_code == 200, configured.text

    payload = {
        "scenario": {
            "name": "提交报销单",
            "content": "员工填写报销单并提交，财务审核后入账。",
        },
        "actor": {"name": "员工", "description": "提交报销单的人"},
        "feature": {"name": "报销", "description": "报销流程"},
        "userRequirements": "支持员工报销",
    }
    generated = await client.post(
        "/api/capabilities/generate/acceptance-criteria", json=payload
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert body["capability_id"] == "acceptance_criteria_generation"
    assert body["schema_version"] == "a08.inline-generation.v1"
    assert body["result"]["acceptance_criteria"] == [
        "给定用户已登录工作台",
        "当用户提交结构化场景时，系统返回验收建议",
        "则建议包含可验证的验收条件",
    ]
    assert body["result"]["scenario"]["name"] == "提交报销单"

    assert _ControlledModelHandler.received, "controlled model was not called"
    prompt = json.dumps(
        _ControlledModelHandler.received[0]["body"], ensure_ascii=False
    )
    assert "提交报销单" in prompt
    assert "员工填写报销单并提交" in prompt
    assert _ControlledModelHandler.received[0]["path"].endswith(
        "/v1/chat/completions"
    )

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        assert await _count(session, GenerativeDraftModel) == 0
        assert await _count(session, ScenarioModel) == 0
        assert await _count(session, ScenarioAcceptanceCriterionModel) == 0
        assert await _count(session, ChoiceGroupModel) == 0
    assert (await client.get("/api/projects")).json() == []


@pytest.mark.asyncio
async def test_inline_acceptance_criteria_missing_fields_are_422(env):
    client = env.make_client()
    await register(client, "a08-inline-missing@test.local")

    missing_scenario = await client.post(
        "/api/capabilities/generate/acceptance-criteria", json={}
    )
    assert missing_scenario.status_code == 422
    locs = [item["loc"] for item in missing_scenario.json()["detail"]]
    assert ["body", "scenario"] in locs

    missing_content = await client.post(
        "/api/capabilities/generate/acceptance-criteria",
        json={"scenario": {"name": "只有名称"}},
    )
    assert missing_content.status_code == 422
    locs = [item["loc"] for item in missing_content.json()["detail"]]
    assert ["body", "scenario", "content"] in locs

    blank_name = await client.post(
        "/api/capabilities/generate/acceptance-criteria",
        json={"scenario": {"name": " ", "content": "场景"}},
    )
    assert blank_name.status_code == 422

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        assert await _count(session, GenerativeDraftModel) == 0
