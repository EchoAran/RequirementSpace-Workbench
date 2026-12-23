"""B01 §16: coverage evidence references, write protocol and mapping counts."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from backend.mcp.manifest import READ_TOOLS, TOOL_CAPABILITIES, WRITE_TOOLS

ROOT = Path(__file__).resolve().parents[3]
DOCS = ROOT / "docs/implementation_plan/workbench_agent_integration"
COVERAGE = DOCS / "part_b_agent/b01_capability_coverage.json"
CATALOG = DOCS / "part_a_workbench/artifacts/a08_capability_catalog.json"
PROBE = DOCS / "part_b_agent/artifacts/b01_r6_shared_protocol_probe.json"


def _test_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and child.name.startswith("test"):
                    names.add(f"{node.name}::{child.name}")
    return names


def test_b01_coverage_references_exist_and_are_classified():
    data = json.loads(COVERAGE.read_text(encoding="utf-8"))
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    assert data["schema_revision"] == "b01.capability-coverage.v8"
    rows = data["rows"]
    assert len(rows) == 88
    operations = [op for row in rows for op in row["operations"]]
    assert len(operations) == 238
    http_ops = [op for op in operations if op["method"] != "MCP"]
    mcp_only = [op for op in operations if op["method"] == "MCP"]
    assert len(http_ops) == 234
    assert len(mcp_only) == 4
    catalog_routes = {
        (method, path)
        for capability in catalog["capabilities"]
        for method, path in capability["routes"]
    }
    assert {
        (op["method"], op["path"]) for op in http_ops
    } == catalog_routes
    assert data["counts"]["only_tool_discovery_operations"] == 0
    assert data["counts"]["http_operations_excluded"] == 13
    applicable = 0
    for operation in operations:
        protocol = operation["write_protocol"]
        assert set(protocol) == {
            "applicable",
            "reason",
            "action",
            "transaction_entry",
            "event_scope",
            "idempotency",
            "response_model",
            "success_status",
        }
        if protocol["applicable"]:
            applicable += 1
            assert protocol["action"]
            assert "A02 action" in protocol["transaction_entry"]
            assert protocol["event_scope"] != "none"
            assert protocol["idempotency"].startswith("supported:")
            assert protocol["response_model"] is not None or protocol["action"]
        else:
            assert protocol["reason"]
            assert protocol["action"] is None
            assert protocol["response_model"] is None
            assert protocol["success_status"] is None
            assert protocol["event_scope"] == "none" or "not model-write" in protocol["event_scope"] or "fallback" in protocol["event_scope"]
    assert applicable == data["counts"]["write_protocol_applicable_operations"]
    assert set(data["evidence_level_legend"]) == {
        "tool_discovery",
        "shared_entry_wiring",
        "business_execution",
        "permission_negative",
        "real_protocol",
    }

    seen_files: dict[Path, set[str]] = {}
    broken: list[str] = []
    for row in rows:
        for operation in row["operations"]:
            verification = operation["verification"]
            assert set(verification["dimensions"]) == set(
                data["evidence_level_legend"]
            )
            if verification["result"] == "covered":
                dims = verification["dimensions"]
                assert (
                    dims["business_execution"]
                    or dims["shared_entry_wiring"]
                    or dims["permission_negative"]
                ), operation["operation_id"]
            refs = set(row["b01_tests"]) | set(verification["tests"])
            for dimension in verification["dimensions"].values():
                refs.update(dimension)
            for ref in refs:
                if ref.startswith("docs/"):
                    if not (ROOT / ref).is_file():
                        broken.append(ref)
                    continue
                file_part, _, func_part = ref.partition("::")
                path = ROOT / file_part
                if not path.is_file():
                    broken.append(ref)
                    continue
                if func_part:
                    funcs = seen_files.get(path)
                    if funcs is None:
                        funcs = _test_functions(path)
                        seen_files[path] = funcs
                    if func_part not in funcs:
                        broken.append(ref)
    assert broken == []
    assert "backend/tests/b01/test_b01_write_contract.py" not in COVERAGE.read_text(encoding="utf-8")


def test_b01_coverage_management_roles_and_shared_entries():
    data = json.loads(COVERAGE.read_text(encoding="utf-8"))
    rows = {row["capability_id"]: row for row in data["rows"]}
    all_tools = {
        tool for row in rows.values() for tool in row["tools"]
    }
    assert all_tools == set(TOOL_CAPABILITIES)
    assert set(TOOL_CAPABILITIES) == set(READ_TOOLS) | set(WRITE_TOOLS)

    expectations = {
        "project.configuration.manage": "owner/admin (admin+)",
        "version.policy.write": "owner/admin (admin+)",
        "project.members.manage": "owner/admin (admin+); last-owner and member status rules remain enforced",
        "project.stage.transition": "owner/admin/editor (editor+) and writable branch",
        "project.perception_slot.delete": "owner/admin/editor (editor+) and writable branch",
        "project.requirements_text.write": "owner/admin/editor (editor+) and writable branch",
    }
    for capability_id, role in expectations.items():
        for operation in rows[capability_id]["operations"]:
            if operation["method"] == "MCP":
                continue
            assert operation["role_constraint"] == role
            assert "role:" in operation["permission"]
            assert "OAuth scope" in operation["permission"] or operation["scopes"] == []
    manage_roles = {
        operation["method"]: operation["role_constraint"]
        for operation in rows["project.manage"]["operations"]
        if operation["method"] in {"PUT", "DELETE"}
    }
    assert manage_roles == {
        "PUT": "owner/admin/editor (editor+)",
        "DELETE": "owner only",
    }
    shared_expectations = {
        "project.configuration.manage": "project_configuration.public.",
        "version.policy.write": "version_control.public.update_merge_policy_command",
    }
    for capability_id, prefix in shared_expectations.items():
        for operation in rows[capability_id]["operations"]:
            if operation["method"] != "MCP":
                assert operation["shared_entry"].startswith(prefix), operation[
                    "operation_id"
                ]


def test_b01_coverage_real_protocol_probe_artifact_exists():
    data = json.loads(COVERAGE.read_text(encoding="utf-8"))
    assert PROBE.is_file(), "run the real Uvicorn/OAuth/MCP SDK probe first"
    probe = json.loads(PROBE.read_text(encoding="utf-8"))
    assert probe["result"] in {"passed", "failed"}
    assert probe["result"] == "passed"
    real_ops = [
        operation
        for row in data["rows"]
        for operation in row["operations"]
        if operation["verification"]["dimensions"]["real_protocol"]
    ]
    assert real_ops
    allowed_artifacts = set(data["real_protocol_artifacts"])
    for operation in real_ops:
        assert allowed_artifacts & set(
            operation["verification"]["dimensions"]["real_protocol"]
        )


def test_b01_coverage_write_protocol_management_actions():
    data = json.loads(COVERAGE.read_text(encoding="utf-8"))
    rows = {row["capability_id"]: row for row in data["rows"]}
    expected = {
        ("project.configuration.manage", "PUT", "/api/projects/{project_id}/configuration"): "project.configuration.update",
        ("project.configuration.manage", "PUT", "/api/projects/{project_id}/configuration/generation-strategies"): "project.generation_strategy.update",
        ("version.policy.write", "PUT", "/api/projects/{project_id}/merge-policy"): "project.merge_policy.update",
        ("project.members.manage", "POST", "/api/projects/{project_id}/members"): "member.add",
        ("collaboration.task.write", "PATCH", "/api/projects/{project_id}/tasks/{task_id}/cancel"): "collaboration.task.cancel",
        ("collaboration.task.write", "PATCH", "/api/projects/{project_id}/tasks/{task_id}/decision"): "collaboration.task.decide",
        ("project.stage.transition", "POST", "/api/projects/{project_id}/stage-transition"): "project.stage.transition",
        ("project.perception_slot.delete", "DELETE", "/api/projects/{project_id}/perception-slot"): "project.perception_slot.delete",
        ("diagnostics.finding.write", "PUT", "/api/projects/{project_id}/findings/status"): "diagnosis.finding.status.update",
    }
    actual = {}
    for capability_id, row in rows.items():
        for operation in row["operations"]:
            if operation["method"] == "MCP":
                continue
            protocol = operation["write_protocol"]
            if protocol["applicable"]:
                actual[(capability_id, operation["method"], operation["path"])] = protocol["action"]
    for key, action in expected.items():
        assert actual[key] == action, key
