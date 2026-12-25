"""B01-07/B01-08: 结构化场景 inline 生成验收建议的真实 MCP 闭环。"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ChoiceGroupModel,
    GenerativeDraftModel,
    ProjectModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
)
from backend.mcp.auth import MCPToolError
from backend.mcp.manifest import READ_TOOLS, TOOL_CAPABILITIES
from backend.mcp.server import server
from backend.mcp.write_adapter import generate_acceptance_criteria_inline
from backend.tests.project_lifecycle.helpers import register
from backend.tests.mcp.conftest import _ControlledModelHandler, build_context


async def _count(session, model) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


def test_b01_inline_tool_is_discovered_with_manifest_scope_and_schema():
    tools = asyncio.run(server.list_tools())
    tool = next(t for t in tools if t.name == "generate_acceptance_criteria_inline")
    assert TOOL_CAPABILITIES[tool.name]["capability_id"] == (
        "generation.acceptance_criteria.inline"
    )
    assert TOOL_CAPABILITIES[tool.name]["scopes"] == ["generation:invoke"]
    assert tool.annotations.read_only_hint is True
    required = set(tool.input_schema.get("required", []))
    assert {"scenario_name", "scenario_content"} <= required
    assert "result" in tool.output_schema["properties"]
    assert "input_hash" in tool.output_schema["properties"]
    assert "project_ref" not in tool.input_schema["properties"]


@pytest.mark.asyncio
async def test_b01_inline_generation_via_mcp_matches_http_without_writes(
    mcp_env, controlled_model
):
    client = mcp_env.make_client()
    user_id = await register(client, "b01-inline@test.local")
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

    async with mcp_env.factory() as session:
        before = {
            model.__name__: await _count(session, model)
            for model in (
                ProjectModel,
                GenerativeDraftModel,
                ChoiceGroupModel,
                ScenarioModel,
                ScenarioAcceptanceCriterionModel,
            )
        }

    context = build_context(user_id, scopes={"generation:invoke"})
    scenario_name = "提交报销单"
    scenario_content = "员工填写报销单并提交，财务审核后入账。"
    with patch("backend.mcp.tools._context", return_value=context):
        result = await server.call_tool(
            "generate_acceptance_criteria_inline",
            {
                "scenario_name": scenario_name,
                "scenario_content": scenario_content,
                "actor_name": "员工",
                "actor_description": "提交报销单的人",
                "feature_name": "报销",
                "feature_description": "报销流程",
                "user_requirements": "支持员工报销",
            },
        )
    assert result.is_error is False
    body = result.structured_content
    assert body["ok"] is True
    assert body["capability_id"] == "acceptance_criteria_generation"
    assert body["schema_version"] == "a08.inline-generation.v1"
    assert body["result"]["scenario"] == {
        "name": scenario_name,
        "content": scenario_content,
    }
    assert body["result"]["acceptance_criteria"] == [
        "给定用户已登录工作台",
        "当用户提交结构化场景时，系统返回验收建议",
        "则建议包含可验证的验收条件",
    ]
    assert body["result"]["actor"] == "员工"
    assert body["result"]["feature"] == "报销"
    assert body.get("project_ref") is None

    http_response = await client.post(
        "/api/capabilities/generate/acceptance-criteria",
        json={
            "scenario": {"name": scenario_name, "content": scenario_content},
            "actor": {"name": "员工", "description": "提交报销单的人"},
            "feature": {"name": "报销", "description": "报销流程"},
            "userRequirements": "支持员工报销",
        },
    )
    assert http_response.status_code == 200, http_response.text
    http_body = http_response.json()
    assert http_body["input_hash"] == body["input_hash"]
    assert http_body["result"] == body["result"]
    assert http_body["capability_id"] == body["capability_id"]
    assert http_body["schema_version"] == body["schema_version"]

    received = _ControlledModelHandler.received
    assert len(received) == 2
    prompt = str(received[0]["body"])
    assert scenario_name in prompt
    assert scenario_content in prompt

    async with mcp_env.factory() as session:
        after = {
            model.__name__: await _count(session, model)
            for model in (
                ProjectModel,
                GenerativeDraftModel,
                ChoiceGroupModel,
                ScenarioModel,
                ScenarioAcceptanceCriterionModel,
            )
        }
    assert after == before
    assert (await client.get("/api/projects")).json() == []


@pytest.mark.asyncio
async def test_b01_inline_generation_requires_scope_and_config_and_valid_input(
    mcp_env, controlled_model
):
    _ControlledModelHandler.received = []
    client = mcp_env.make_client()
    user_id = await register(client, "b01-inline-negative@test.local")

    no_config_context = build_context(user_id, scopes={"generation:invoke"})
    with pytest.raises(MCPToolError) as config_error:
        await generate_acceptance_criteria_inline(
            no_config_context,
            scenario_name="提交报销单",
            scenario_content="员工填写报销单并提交。",
        )
    assert config_error.value.code == "llm_config_required"
    assert config_error.value.status == 409

    no_scope_context = build_context(user_id, scopes={"projects:read"})
    with pytest.raises(MCPToolError) as scope_error:
        await generate_acceptance_criteria_inline(
            no_scope_context,
            scenario_name="提交报销单",
            scenario_content="员工填写报销单并提交。",
        )
    assert scope_error.value.code == "insufficient_scope"
    assert scope_error.value.status == 403

    with pytest.raises(MCPToolError) as blank_error:
        await generate_acceptance_criteria_inline(
            no_config_context,
            scenario_name=" ",
            scenario_content="员工填写报销单并提交。",
        )
    assert blank_error.value.code == "validation_error"
    assert blank_error.value.status == 422

    configured = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": controlled_model,
            "api_key": "controlled-key",
            "model_name": "controlled-model",
        },
    )
    assert configured.status_code == 200, configured.text
    missing = await client.post(
        "/api/capabilities/generate/acceptance-criteria",
        json={"scenario": {"name": "缺少内容"}},
    )
    assert missing.status_code == 422
    assert not _ControlledModelHandler.received

    async with mcp_env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        assert await _count(session, GenerativeDraftModel) == 0
