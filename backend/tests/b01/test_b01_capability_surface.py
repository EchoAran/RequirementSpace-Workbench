"""B01-07/B01-08: A08 全能力映射的真实工具发现、读写与权限回归。"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.mcp.auth import MCPToolError
from backend.mcp.manifest import TOOL_CAPABILITIES, READ_TOOLS, WRITE_TOOLS
from backend.mcp.server import server
from backend.tests.a03.helpers import login, provision, register
from backend.tests.b01.conftest import build_context
from backend.tests.b01.conftest import _ControlledModelHandler

CATALOG = Path(
    "docs/implementation_plan/workbench_agent_integration/part_a_workbench/artifacts/a08_capability_catalog.json"
)

ALL_SCOPES = {
    "projects:read",
    "projects:manage",
    "requirements:read",
    "requirements:write",
    "generation:invoke",
    "collaboration:read",
    "collaboration:write",
    "versions:read",
    "versions:write",
    "knowledge:read",
    "knowledge:write",
    "diagnostics:read",
    "diagnostics:write",
    "exports:read",
    "project.create",
    "capabilities:invoke",
}

# Protocol / operator / forbidden-secret capabilities are intentionally not MCP tools.
EXCLUDED_CAPABILITIES = {
    "auth.session",
    "account.llm_config",
    "account.llm_diagnostic",
    "health.read",
    "project.llm_config",
}


def test_b01_tools_cover_all_a08_business_capabilities():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    capabilities = {item["capability_id"] for item in catalog["capabilities"]}
    covered: set[str] = set()
    for entry in TOOL_CAPABILITIES.values():
        if "capability_id" in entry:
            covered.add(entry["capability_id"])
        covered.update(entry.get("capability_ids", []))
    assert not (covered - capabilities), "manifest maps unknown capability ids"
    missing = capabilities - covered - EXCLUDED_CAPABILITIES
    assert not missing, f"unmapped A08 business capabilities: {sorted(missing)}"
    tools = asyncio.run(server.list_tools())
    assert {tool.name for tool in tools} == set(TOOL_CAPABILITIES)
    assert set(TOOL_CAPABILITIES) == set(READ_TOOLS) | set(WRITE_TOOLS)
    for name in TOOL_CAPABILITIES:
        tool = next(tool for tool in tools if tool.name == name)
        assert tool.output_schema is not None, name
        assert tool.annotations is not None, name
        if name in WRITE_TOOLS:
            assert tool.annotations.read_only_hint is False, name
        if name in READ_TOOLS:
            assert tool.annotations.read_only_hint is True, name


async def _revision(client, project_id: str, branch: str) -> int:
    response = await client.get(
        f"/api/projects/{project_id}/hydrate", params={"branch": branch}
    )
    assert response.status_code == 200, response.text
    return int(response.json()["modelRevision"])


async def _write(client, method: str, path: str, branch: str, revision: int, body: dict):
    response = await getattr(client, method)(
        path,
        params={"branch": branch},
        json=body,
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()


async def _new_project(mcp_env):
    client = mcp_env.make_client()
    email = f"b01-cap-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    response = await provision(client, name="B01 能力覆盖项目")
    assert response.status_code == 200, response.text
    body = response.json()
    return (
        client,
        user_id,
        body["projectId"],
        body["editableBranchId"],
        body["mainBranchId"],
        int(body["modelRevision"]),
    )


async def _call(tool: str, arguments: dict, context) -> dict:
    with patch("backend.mcp.tools._context", return_value=context):
        result = await server.call_tool(tool, arguments)
    if result.is_error:
        raise AssertionError(
            f"{tool} failed: "
            f"{getattr(result, 'structured_content', {}).get('error')}"
        )
    return result.structured_content


async def _call_error(tool: str, arguments: dict, context) -> dict:
    with patch("backend.mcp.tools._context", return_value=context):
        result = await server.call_tool(tool, arguments)
    assert result.is_error is True, (tool, result.structured_content)
    return result.structured_content


@pytest.mark.asyncio
async def test_b01_read_tools_cover_project_and_requirement_operations(mcp_env):
    client, user_id, project_id, branch_id, main_id, revision = await _new_project(
        mcp_env
    )
    context = build_context(user_id, scopes=ALL_SCOPES)

    actor = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/actors",
        branch_id,
        revision,
        {"name": "Buyer", "description": "places orders"},
    )
    revision = await _revision(client, project_id, branch_id)
    feature = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/features",
        branch_id,
        revision,
        {"name": "Login", "description": "sign in"},
    )
    revision = await _revision(client, project_id, branch_id)
    flow = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/flows",
        branch_id,
        revision,
        {"name": "Checkout", "description": "", "feature_ids": [feature["feature_id"]]},
    )
    revision = await _revision(client, project_id, branch_id)

    project = await _call("get_project", {"project_ref": project_id, "branch_ref": branch_id}, context)
    detail = project["project"]
    assert detail["project_id"] == project_id
    assert detail["read_ref"]["kind"] == "workspace"
    flow_ref = detail["flows"][0]["logical_uuid"]
    projection = await _call(
        "get_projection",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "scope": "summary",
        },
        context,
    )
    assert projection["result"]["project_id"] == project_id
    assert projection["result"]["scope"] == "summary"
    assert projection["read_ref"]

    members = await _call("list_project_members", {"project_ref": project_id}, context)
    assert any(member["user_id"] == user_id for member in members["items"])
    stage = await _call("get_project_stage", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert "what" in stage["result"] or stage["result"]
    configuration = await _call("get_project_configuration", {"project_ref": project_id}, context)
    assert configuration["result"]["configuration"]
    assert configuration["result"]["generation_strategies"]
    audits = await _call("list_project_audit_logs", {"project_ref": project_id}, context)
    assert audits["items"]
    actors = await _call("list_actors", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert actors["items"][0]["actor_name"] == "Buyer"
    assert actors["items"][0]["ref"].startswith("actor:")
    features = await _call("list_features", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert features["items"][0]["feature_name"] == "Login"
    rules = await _call("list_rules", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert rules["items"] == []
    notifications = await _call("list_notifications", {}, context)
    assert notifications["items"] == []
    policy = await _call("get_merge_policy", {"project_ref": project_id}, context)
    assert policy["result"] == {"policy": "owner_managed", "policy_revision": 1}
    activity = await _call("get_activity", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert activity["result"]["events"]
    jobs = await _call("list_jobs", {"project_ref": project_id}, context)
    assert jobs["items"] == []
    basis = await _call("get_confirmation_basis", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert basis["items"] == []
    summary = await _call("get_confirmation_summary", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert summary["result"]["open_task_count"] == 0
    quality = await _call("get_quality_metrics", {"project_ref": project_id}, context)
    assert "choice_counts" in quality["result"] or quality["result"]
    prototype = await _call("get_prototype_preview", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert prototype["result"]["exists"] is False
    shadow = await _call("get_shadow_draft", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert shadow["result"]["status"] in {"idle", "generating", "ready", "failed"}
    branch = await _call("get_branch", {"project_ref": project_id, "branch_ref": branch_id}, context)
    assert branch["branch_ref"] == branch_id
    active = await _call("get_active_branch", {"project_ref": project_id}, context)
    assert active["result"]["project_ref"] == project_id
    knowledge = await _call("get_knowledge_config", {}, context)
    assert "enabled" in knowledge["result"]
    docs = await _call("list_project_knowledge_documents", {"project_ref": project_id}, context)
    assert docs["items"] == []
    creation = await _call("list_project_creation_choices", {}, context)
    assert creation["items"] == []
    diff = await _call(
        "get_diff",
        {"project_ref": project_id, "branch_ref": branch_id},
        context,
    )
    assert "summary" in diff["result"] or diff["result"] is not None
    actor_uuid = actors["items"][0]["logical_uuid"]
    entity_diff = await _call(
        "get_entity_diff",
        {"project_ref": project_id, "entity_uuid": actor_uuid, "branch_ref": branch_id},
        context,
    )
    assert entity_diff["result"] is not None
    impact = await _call(
        "preview_scope_impact",
        {
            "project_ref": project_id,
            "feature_ref": f"feature:{features['items'][0]['logical_uuid']}",
            "next_status": "deferred",
            "branch_ref": branch_id,
        },
        context,
    )
    assert impact["result"] is not None

    # Flow read views need a flow with steps and a transition.
    revision = await _revision(client, project_id, branch_id)
    await _call(
        "manage_flow_steps",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "flow_ref": f"flow:{flow_ref}",
            "operation": "create",
            "fields": {
                "name": "Step 1",
                "description": "",
                "step_type": "actorAction",
                "actors": [f"actor:{actors['items'][0]['logical_uuid']}"],
            },
            "expected_model_revision": revision,
            "idempotency_key": "b01-step-1",
        },
        context,
    )
    revision = await _revision(client, project_id, branch_id)
    await _call(
        "manage_flow_steps",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "flow_ref": f"flow:{flow_ref}",
            "operation": "create",
            "fields": {"name": "Step 2", "description": "", "step_type": "systemAction"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-step-2",
        },
        context,
    )
    project = await _call(
        "get_project", {"project_ref": project_id, "branch_ref": branch_id}, context
    )
    steps = project["project"]["flows"][0]["flow_steps"]
    assert len(steps) == 2
    transition_ref = None
    revision = await _revision(client, project_id, branch_id)
    created = await _call(
        "manage_flow_transitions",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "flow_ref": f"flow:{flow_ref}",
            "operation": "create",
            "fields": {
                "source": f"flow_step:{steps[0]['logical_uuid']}",
                "target": f"flow_step:{steps[1]['logical_uuid']}",
                "label": "next",
                "condition_text": "",
            },
            "expected_model_revision": revision,
            "idempotency_key": "b01-transition-1",
        },
        context,
    )
    assert created["affected"]
    project = await _call(
        "get_project", {"project_ref": project_id, "branch_ref": branch_id}, context
    )
    transition = project["project"]["flows"][0]["transitions"][0]
    transition_ref = f"flow_transition:{transition['logical_uuid']}"
    for view, args in (
        ("paths", {}),
        ("object_usage", {}),
        ("transitions", {}),
        ("transition", {"transition_ref": transition_ref}),
    ):
        payload = await _call(
            "get_flow",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "flow_ref": f"flow:{flow_ref}",
                "view": view,
                **args,
            },
            context,
        )
        assert payload["result"] is not None

    # Confirmation task read by stable ref.
    task = await _call(
        "create_confirmation_task",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "node_kind": "actor",
            "node_id": actor["actor_id"],
            "assigned_to_user_id": user_id,
            "title": "Confirm buyer",
            "idempotency_key": "b01-task-stable",
        },
        context,
    )
    task_ref = task["task_ref"]
    assert not str(task_ref).isdigit()
    task_detail = await _call(
        "get_task", {"project_ref": project_id, "task_ref": task_ref}, context
    )
    assert task_detail["object"]["task_ref"] == task_ref


@pytest.mark.asyncio
async def test_b01_write_tools_cover_requirement_collaboration_and_version_operations(
    mcp_env,
):
    client, user_id, project_id, branch_id, main_id, revision = await _new_project(
        mcp_env
    )
    context = build_context(user_id, scopes=ALL_SCOPES)

    actor = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/actors",
        branch_id,
        revision,
        {"name": "Buyer", "description": ""},
    )
    revision = await _revision(client, project_id, branch_id)
    feature = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/features",
        branch_id,
        revision,
        {"name": "Checkout", "description": ""},
    )
    revision = await _revision(client, project_id, branch_id)
    flow = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/flows",
        branch_id,
        revision,
        {"name": "Order flow", "description": "", "feature_ids": [feature["feature_id"]]},
    )
    revision = await _revision(client, project_id, branch_id)

    # Typed requirement writes with stable existing refs.
    detail = await _call(
        "get_project", {"project_ref": project_id, "branch_ref": branch_id}, context
    )
    actor_uuid = detail["project"]["actors"][0]["logical_uuid"]
    feature_uuid = detail["project"]["features"][0]["logical_uuid"]
    flow_uuid = detail["project"]["flows"][0]["logical_uuid"]
    updated_actor = await _call(
        "write_actor",
        {
            "operation": "update",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "object_ref": f"actor:{actor_uuid}",
            "fields": {"name": "Buyer Updated"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-actor-update",
        },
        context,
    )
    assert updated_actor["affected"][0]["kind"] == "actor"

    revision = await _revision(client, project_id, branch_id)
    scope_result = await _call(
        "update_feature_scope",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "feature_ref": f"feature:{feature_uuid}",
            "fields": {"status": "current", "reason": "in this release"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-scope-feature",
        },
        context,
    )
    assert scope_result["affected"][0]["kind"] == "scope"

    # Rule, rule links and target associations.
    revision = await _revision(client, project_id, branch_id)
    rule = await _call(
        "write_domain_rule",
        {
            "operation": "create",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "fields": {"title": "Age rule", "statement": "Must be adult"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-rule-create",
        },
        context,
    )
    rule_uuid = rule["refs"]["input"]["logical_uuid"]
    revision = await _revision(client, project_id, branch_id)
    link = await _call(
        "manage_rule_links",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operation": "create",
            "rule_ref": f"rule:{rule_uuid}",
            "fields": {
                "target_kind": "feature",
                "target_logical_uuid": feature_uuid,
                "link_purpose": "applies_to",
                "context_text": "feature rule",
            },
            "expected_model_revision": revision,
            "idempotency_key": "b01-rule-link-create",
        },
        context,
    )
    assert link["affected"][0]["kind"] == "rule_link"
    rules = await _call(
        "list_rules",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "rule_ref": f"rule:{rule_uuid}",
        },
        context,
    )
    link_uuid = rules["object"]["links"][0]["logical_uuid"]
    revision = await _revision(client, project_id, branch_id)
    updated_link = await _call(
        "manage_rule_links",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operation": "update",
            "rule_ref": f"rule:{rule_uuid}",
            "link_ref": f"rule_link:{link_uuid}",
            "fields": {"context_text": "updated context"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-rule-link-update",
        },
        context,
    )
    assert updated_link["affected"]
    revision = await _revision(client, project_id, branch_id)
    replaced = await _call(
        "manage_rule_links",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operation": "replace_target",
            "target_ref": f"flow:{flow_uuid}",
            "target_rule_refs": [f"rule:{rule_uuid}"],
            "expected_model_revision": revision,
            "idempotency_key": "b01-rule-replace",
        },
        context,
    )
    assert replaced["affected"]
    revision = await _revision(client, project_id, branch_id)
    deleted_link = await _call(
        "manage_rule_links",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operation": "delete",
            "rule_ref": f"rule:{rule_uuid}",
            "link_ref": (
                f"rule_link:{rules['object']['links'][0]['logical_uuid']}"
            ),
            "expected_model_revision": revision,
            "idempotency_key": "b01-rule-link-delete",
        },
        context,
    )
    assert deleted_link["affected"]

    # Business object attributes.
    revision = await _revision(client, project_id, branch_id)
    obj = await _call(
        "write_business_object",
        {
            "operation": "create",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "fields": {"name": "Order", "description": "customer order"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-bo-create",
        },
        context,
    )
    bo_uuid = obj["refs"]["input"]["logical_uuid"]
    revision = await _revision(client, project_id, branch_id)
    attribute = await _call(
        "manage_business_object_attributes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "business_object_ref": f"business_object:{bo_uuid}",
            "operation": "create",
            "fields": {
                "name": "OrderNo",
                "description": "order number",
                "data_type": "string",
                "example": "A001",
            },
            "expected_model_revision": revision,
            "idempotency_key": "b01-bo-attr-create",
        },
        context,
    )
    assert attribute["affected"][0]["kind"] == "business_object_attribute"
    detail = await _call(
        "get_project", {"project_ref": project_id, "branch_ref": branch_id}, context
    )
    attr_uuid = detail["project"]["business_objects"][0][
        "business_object_attributes"
    ][0]["logical_uuid"]
    revision = await _revision(client, project_id, branch_id)
    updated_attr = await _call(
        "manage_business_object_attributes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "business_object_ref": f"business_object:{bo_uuid}",
            "operation": "update",
            "attribute_ref": f"business_object_attribute:{attr_uuid}",
            "fields": {"example": "B002"},
            "expected_model_revision": revision,
            "idempotency_key": "b01-bo-attr-update",
        },
        context,
    )
    assert updated_attr["affected"]
    revision = await _revision(client, project_id, branch_id)
    deleted_attr = await _call(
        "manage_business_object_attributes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "business_object_ref": f"business_object:{bo_uuid}",
            "operation": "delete",
            "attribute_ref": f"business_object_attribute:{attr_uuid}",
            "expected_model_revision": revision,
            "idempotency_key": "b01-bo-attr-delete",
        },
        context,
    )
    assert deleted_attr["affected"]

    # Batch node status update and batch confirmation task.
    revision = await _revision(client, project_id, branch_id)
    batch_nodes = await _call(
        "batch_update_node_status",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "nodes": [
                {"node_kind": "actor", "node_id": actor["actor_id"]},
                {"node_kind": "feature", "node_id": feature["feature_id"]},
            ],
            "confirmation_status": "confirmed",
            "expected_model_revision": revision,
            "idempotency_key": "b01-node-batch",
        },
        context,
    )
    assert batch_nodes["updated_count"] == 2
    revision = await _revision(client, project_id, branch_id)
    batch_task = await _call(
        "create_confirmation_tasks_batch",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "targets": [
                {"node_kind": "actor", "node_id": actor["actor_id"]},
                {"node_kind": "feature", "node_id": feature["feature_id"]},
            ],
            "assigned_to_user_id": user_id,
            "title": "Batch confirm",
            "expected_model_revision": revision,
            "idempotency_key": "b01-task-batch",
        },
        context,
    )
    assert batch_task["task_ref"]

    # Candidate operations: submit, read, preview and accept via shared services.
    revision = await _revision(client, project_id, branch_id)
    candidate_group = await _call(
        "submit_candidate_operations",
        {
            "project_ref": project_id,
            "title": "Add reviewer actor",
            "rationale": "candidate",
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "candidate-actor",
                    "fields": {"name": "Reviewer", "description": ""},
                }
            ],
            "base_revision": revision,
            "branch_ref": branch_id,
            "idempotency_key": "b01-candidate-ops",
        },
        context,
    )
    group_id = candidate_group["id"]
    choice_id = candidate_group["choices"][0]["id"]
    group_detail = await _call(
        "get_candidate_group",
        {
            "project_ref": project_id,
            "group_ref": f"choice_group:{group_id}",
            "branch_ref": branch_id,
        },
        context,
    )
    assert group_detail["object"]["status"] == "open"
    preview = await _call(
        "preview_candidate",
        {
            "project_ref": project_id,
            "choice_ref": f"choice:{choice_id}",
            "branch_ref": branch_id,
        },
        context,
    )
    assert preview["result"]["valid"] is True

    # Branch, MR comments and merge preview.
    created_branch = await _call(
        "create_branch",
        {
            "project_ref": project_id,
            "name": "feature-branch",
            "source_branch_public_id": branch_id,
            "idempotency_key": "b01-branch-1",
        },
        context,
    )
    branch_ref = created_branch["branch_ref"]
    await _call(
        "apply_and_commit",
        {
            "project_ref": project_id,
            "branch_ref": branch_ref,
            "operations": [
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "mr-feature",
                    "fields": {"name": "MR Feature"},
                }
            ],
            "message": "branch commit",
            "expected_model_revision": 1,
            "idempotency_key": "b01-branch-commit",
        },
        context,
    )
    mr = await _call(
        "create_merge_request",
        {
            "project_ref": project_id,
            "title": "Feature branch",
            "source_branch_public_id": branch_ref,
            "target_branch_public_id": main_id,
            "idempotency_key": "b01-mr-comment",
        },
        context,
    )
    mr_ref = mr["mr_ref"]
    mr_detail = await _call(
        "get_merge_request",
        {"project_ref": project_id, "mr_ref": mr_ref, "view": "detail"},
        context,
    )
    assert mr_detail["merge_request"]["public_id"] == mr_ref
    mr_preview = await _call(
        "get_merge_request",
        {"project_ref": project_id, "mr_ref": mr_ref, "view": "preview"},
        context,
    )
    assert mr_preview["result"]["merge_base_public_id"]
    branch_preview = await _call(
        "preview_merge_request",
        {
            "project_ref": project_id,
            "source_branch_ref": branch_ref,
            "target_branch_ref": main_id,
        },
        context,
    )
    assert branch_preview["result"]["source_head_public_id"]
    comment = await _call(
        "add_merge_request_comment",
        {
            "project_ref": project_id,
            "mr_ref": mr_ref,
            "comment": "please adjust",
        },
        context,
    )
    comment_id = comment["result"]["id"]
    resolved = await _call(
        "resolve_merge_request_comment",
        {"project_ref": project_id, "mr_ref": mr_ref, "comment_id": comment_id},
        context,
    )
    assert resolved["result"]["status"] == "resolved"
    reopened = await _call(
        "reopen_merge_request_comment",
        {"project_ref": project_id, "mr_ref": mr_ref, "comment_id": comment_id},
        context,
    )
    assert reopened["result"]["status"] == "active"

    active = await _call(
        "set_active_branch",
        {"project_ref": project_id, "branch_name": "feature-branch"},
        context,
    )
    assert active["result"]["active_branch"] == "feature-branch"
    strategies = await _call(
        "update_generation_strategies",
        {
            "project_ref": project_id,
            "payload": {
                "enabled": True,
                "candidate_count": 2,
                "strategies": [
                    {
                        "id": "balanced",
                        "label": "Balanced",
                        "instruction": "Generate balanced requirement candidates with clear rationale and scope.",
                        "generation_types": ["actor"],
                        "enabled": True,
                        "order": 0,
                    },
                    {
                        "id": "creative",
                        "label": "Creative",
                        "instruction": "Generate creative requirement candidates that cover edge cases and alternatives.",
                        "generation_types": ["actor"],
                        "enabled": True,
                        "order": 1,
                    },
                ],
            },
        },
        context,
    )
    assert strategies["result"]["candidate_count"] == 2
    reset = await _call(
        "delete_generation_strategies", {"project_ref": project_id}, context
    )
    assert reset["result"]["message"] == "generation_strategy_reset_to_default"
    knowledge = await _call(
        "update_project_knowledge_config",
        {"project_ref": project_id, "enabled": False},
        context,
    )
    assert knowledge["result"]["enabled"] is False
    exported = await _call(
        "export_project",
        {"project_ref": project_id, "branch_ref": branch_id, "format": "spl_syntax"},
        context,
    )
    assert exported["content"]
    assert exported["format"] == "spl_syntax"
    json_export = await _call(
        "export_project",
        {"project_ref": project_id, "branch_ref": branch_id, "format": "json"},
        context,
    )
    assert json_export["format"] == "json"
    assert json_export["result"]["projectName"]
    assert json_export["result"]["exportBasis"]["inputHash"]


@pytest.mark.asyncio
async def test_b01_actor_inline_generation_via_mcp_with_controlled_model(
    mcp_env, controlled_model
):
    client, user_id, project_id, branch_id, _main_id, _revision_value = (
        await _new_project(mcp_env)
    )
    # Start from a zero-project account to prove inline generation needs no project.
    zero_client = mcp_env.make_client()
    zero_email = f"b01-actor-inline-{uuid.uuid4().hex}@test.local"
    zero_user_id = await register(zero_client, zero_email)
    await login(zero_client, zero_email)
    configured = await zero_client.put(
        "/api/account/llm-config",
        json={
            "api_url": controlled_model,
            "api_key": "controlled-key",
            "model_name": "controlled-model",
        },
    )
    assert configured.status_code == 200, configured.text
    _ControlledModelHandler.payload = {
        "actors": [
            {
                "actor_name": "买家",
                "actor_description": "提交订单的人",
            }
        ]
    }
    context = build_context(zero_user_id, scopes=ALL_SCOPES)
    result = await _call(
        "generate_requirement_draft",
        {
            "kind": "actor",
            "project_ref": None,
            "user_requirements": "Support online ordering by buyers",
        },
        context,
    )
    assert result["result"]["actors"] == [
        {
            "actor_name": "买家",
            "actor_description": "提交订单的人",
        }
    ]
    projects = await zero_client.get("/api/projects")
    assert projects.json() == []


@pytest.mark.asyncio
async def test_b01_model_dependent_tools_fail_closed_without_model_config(mcp_env):
    client, user_id, project_id, branch_id, _main_id, revision = await _new_project(
        mcp_env
    )
    context = build_context(user_id, scopes=ALL_SCOPES)
    flow = await _write(
        client,
        "post",
        f"/api/projects/{project_id}/flows",
        branch_id,
        revision,
        {"name": "Neg flow", "description": "", "feature_ids": []},
    )
    detail = await _call(
        "get_project", {"project_ref": project_id, "branch_ref": branch_id}, context
    )
    flow_uuid = detail["project"]["flows"][0]["logical_uuid"]

    cases = [
        (
            "generate_requirement_draft",
            {"kind": "actor", "user_requirements": "B01 model requirement"},
        ),
        (
            "generate_project_creation_draft",
            {"user_requirements": "B01 creation draft"},
        ),
        (
            "generate_project_creation_choice",
            {"user_requirements": "B01 creation choices"},
        ),
        ("interview_project_chat", {"messages": [{"role": "user", "content": "hi"}]}),
        (
            "complete_project_interview",
            {"name": "B01", "user_requirements": "B01 interview"},
        ),
        ("ai_explain", {"question": "why?", "requirements": "B01 inline"}),
        (
            "refine_requirements_text",
            {"project_ref": project_id, "branch_ref": branch_id},
        ),
        (
            "refine_flow",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "target_kind": "flow",
                "target_ref": f"flow:{flow_uuid}",
            },
        ),
        (
            "generate_candidate_group",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "generation_type": "actor",
            },
        ),
        (
            "generate_perception_draft",
            {
                "kind": "actor",
                "project_ref": project_id,
                "branch_ref": branch_id,
                "perception_job_id": 1,
            },
        ),
        (
            "generate_shadow_draft",
            {"project_ref": project_id, "branch_ref": branch_id},
        ),
        (
            "generate_prototype_preview",
            {"project_ref": project_id, "branch_ref": branch_id},
        ),
        (
            "export_spl_semantic",
            {"project_ref": project_id, "branch_ref": branch_id},
        ),
        (
            "rediagnose_next_suggestion",
            {"project_ref": project_id, "branch_ref": branch_id, "stage": "what"},
        ),
        (
            "resolve_issue",
            {
                "project_ref": project_id,
                "branch_ref": branch_id,
                "issue_code": "empty_actors",
            },
        ),
    ]
    for tool, arguments in cases:
        error = await _call_error(tool, arguments, context)
        assert error["ok"] is False, tool
        assert error["error"]["code"] == "llm_config_required", (tool, error)
        assert error["error"]["status"] == 409, (tool, error)
