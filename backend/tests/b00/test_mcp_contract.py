import asyncio
import json
from pathlib import Path

import pytest

from backend.api.modules.auth_account.application.oauth_service import resource_for_path
from backend.core.config import OAUTH_MCP_RESOURCE
from backend.mcp.auth import MCPToolError
from backend.mcp.manifest import READ_TOOLS, TOOL_CAPABILITIES, WRITE_TOOLS
from backend.mcp.read_adapter import _flatten_state_objects, _normalize_read_ref
from backend.mcp.server import server

CATALOG = Path(
    "docs/implementation_plan/workbench_agent_integration/part_a_workbench/artifacts/a08_capability_catalog.json"
)


@pytest.mark.asyncio
async def test_b00_tool_discovery_matches_read_contract():
    tools = await server.list_tools()
    names = {tool.name for tool in tools}
    assert names == set(READ_TOOLS) | set(WRITE_TOOLS)

    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    capabilities = {item["capability_id"]: item for item in catalog["capabilities"]}
    for name in READ_TOOLS:
        entry = TOOL_CAPABILITIES[name]
        assert entry["capability_id"] in capabilities, name
        tool = next(tool for tool in tools if tool.name == name)
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True, name
        assert tool.output_schema is not None, name
        output_fields = tool.output_schema.get("properties", {})
        assert {"read_ref", "pagination", "items"}.issubset(output_fields), name
        if capabilities[entry["capability_id"]]["resource_kind"] == "project":
            assert "project_ref" in tool.input_schema["properties"], name
    for name in WRITE_TOOLS:
        tool = next(tool for tool in tools if tool.name == name)
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is False, name
        assert tool.output_schema is not None, name


def test_read_workspace_exposes_read_ref_input():
    tools = asyncio.run(server.list_tools())
    workspace = next(tool for tool in tools if tool.name == "get_workspace_context")
    assert "read_ref" in workspace.input_schema["properties"]
    assert workspace.output_schema["properties"]["read_ref"] is not None


def test_mcp_resource_path_reuses_a08_audience():
    assert resource_for_path("/mcp") == OAUTH_MCP_RESOURCE
    assert resource_for_path("/mcp/") == OAUTH_MCP_RESOURCE


def test_read_ref_accepts_workspace_branch_commit_and_rejects_unknown():
    assert _normalize_read_ref("workspace:branch-1") == ("workspace", "branch-1")
    assert _normalize_read_ref("branch:branch-1") == ("branch", "branch-1")
    assert _normalize_read_ref({"read_kind": "commit", "public_id": "commit-1"}) == (
        "commit",
        "commit-1",
    )
    assert _normalize_read_ref(
        {"kind": "branch", "read_kind": "branch_head", "branch_ref": "branch-1"}
    ) == ("branch", "branch-1")
    try:
        _normalize_read_ref({"read_kind": "tag", "public_id": "x"})
    except MCPToolError as error:
        assert error.code == "unsupported_read_ref"
        assert error.status == 400
    else:
        raise AssertionError("unsupported ReadRef was accepted")


def test_historical_state_keeps_flow_transition_stable_ref():
    objects = _flatten_state_objects(
        {
            "flows": [
                {
                    "logical_uuid": "flow-1",
                    "name": "Audit flow",
                    "steps": [],
                    "transitions": [
                        {
                            "logical_uuid": "transition-1",
                            "label": "Approved",
                            "condition_text": "",
                        }
                    ],
                }
            ]
        }
    )
    transition = next(item for item in objects if item["kind"] == "flow_transition")
    assert transition["ref"] == "flow_transition:transition-1"
    assert transition["parent_ref"] == "flow:flow-1"


def test_historical_state_keeps_business_object_attribute_stable_ref():
    objects = _flatten_state_objects(
        {
            "business_objects": [
                {
                    "logical_uuid": "object-1",
                    "name": "Parcel",
                    "attributes": [
                        {
                            "logical_uuid": "attribute-1",
                            "name": "Tracking code",
                            "description": "Code of the parcel",
                            "data_type": "string",
                            "example": "P123",
                        }
                    ],
                }
            ]
        }
    )
    attribute = next(
        item for item in objects if item["kind"] == "business_object_attribute"
    )
    assert attribute["ref"] == "business_object_attribute:attribute-1"
    assert attribute["parent_ref"] == "business_object:object-1"
    assert attribute["attribute_type"] == "string"
    assert attribute["example"] == "P123"
