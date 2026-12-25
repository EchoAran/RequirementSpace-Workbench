"""B01 round 7: typed single requirement writes share one HTTP/MCP contract."""

from __future__ import annotations

import sqlite3
import uuid
import json
from dataclasses import dataclass
from unittest.mock import patch

import pytest

from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, provision, register
from backend.tests.mcp.conftest import build_context

ALL_SCOPES = {
    "projects:read",
    "projects:manage",
    "requirements:read",
    "requirements:write",
    "versions:read",
    "versions:write",
}


@dataclass
class CallSpec:
    action: str
    table: str
    expected_status: int
    http_method: str
    http_path: str
    http_body: dict
    mcp_tool: str
    mcp_args: dict


class Harness:
    def __init__(
        self, mcp_env, user_id, client, project_id, branch_id, context, main_branch_id=None
    ):
        self.mcp_env = mcp_env
        self.user_id = user_id
        self.client = client
        self.project_id = project_id
        self.branch_id = branch_id
        self.context = context
        self.main_branch_id = main_branch_id
        self.db_path = str(mcp_env.engine.url.database)

    async def revision(self) -> int:
        response = await self.client.get(
            f"/api/projects/{self.project_id}/hydrate",
            params={"branch": self.branch_id},
        )
        assert response.status_code == 200, response.text
        return int(response.json()["modelRevision"])

    async def create(self, path: str, body: dict, label: str) -> dict:
        key = f"r7-setup-{label}-{uuid.uuid4().hex}"
        response = await self.client.post(
            f"/api/projects/{self.project_id}{path}",
            params={"branch": self.branch_id},
            json=body,
            headers={
                "X-Model-Revision": str(await self.revision()),
                "Idempotency-Key": key,
            },
        )
        assert response.status_code in (200, 201), response.text
        return response.json()["refs"]["input"]

    async def http(
        self, method: str, path: str, body: dict | None, key: str, revision: int
    ):
        return await self.client.request(
            method,
            f"/api/projects/{self.project_id}{path}",
            params={"branch": self.branch_id},
            json=body if method != "DELETE" else None,
            headers={
                "X-Model-Revision": str(revision),
                "Idempotency-Key": key,
            },
        )

    async def mcp(self, tool: str, args: dict, key: str, revision: int) -> dict:
        arguments = {
            "project_ref": self.project_id,
            "branch_ref": self.branch_id,
            "expected_model_revision": revision,
            "idempotency_key": key,
            **args,
        }
        with patch("backend.mcp.tools._context", return_value=self.context):
            result = await server.call_tool(tool, arguments)
        return {
            "ok": not result.is_error,
            "replay": (result.structured_content or {}).get("replayed"),
            "error": (result.structured_content or {}).get("error"),
            "body": result.structured_content or {},
        }

    def snapshot(self, key: str, table: str) -> dict:
        tables = (
            "actors",
            "features",
            "feature_scopes",
            "scenarios",
            "scenario_acceptance_criteria",
            "business_objects",
            "business_object_attributes",
            "flows",
            "flow_steps",
            "flow_transitions",
            "domain_rules",
            "rule_links",
        )
        with sqlite3.connect(
            f"file:{self.db_path}?mode=ro", uri=True
        ) as conn:
            project_id = conn.execute(
                "select id from projects where public_id=?", (self.project_id,)
            ).fetchone()[0]
            workspace_ids = [
                row[0]
                for row in conn.execute(
                    "select id from branch_workspaces where project_id=?",
                    (project_id,),
                ).fetchall()
            ]
            placeholders = ",".join("?" for _ in workspace_ids)
            counts = {
                name: conn.execute(
                    f"select count(*) from {name} where workspace_id in ({placeholders})",
                    workspace_ids,
                ).fetchone()[0]
                for name in tables
            }
            revisions = conn.execute(
                "select model_revision, activity_sequence from branch_workspaces "
                "where project_id=? order by id",
                (project_id,),
            ).fetchall()
            events = conn.execute(
                "select count(*) from activity_events where project_id=?",
                (project_id,),
            ).fetchone()[0]
            audits = conn.execute(
                "select count(*) from audit_logs where project_id=?", (project_id,)
            ).fetchone()[0]
            receipts = conn.execute(
                "select operation_id, response_status, response_body, model_revision "
                "from operation_receipts "
                "where idempotency_key=? order by id",
                (key,),
            ).fetchall()
            workspace_revision = conn.execute(
                "select model_revision from branch_workspaces where project_id=? "
                "and branch_id in (select id from requirement_branches "
                "where project_id=? and public_id=?)",
                (project_id, project_id, self.branch_id),
            ).fetchone()[0]
        return {
            "table": table,
            "counts": counts,
            "revisions": revisions,
            "events": events,
            "audits": audits,
            "receipts": receipts,
            "workspace_revision": workspace_revision,
        }


async def _project(mcp_env) -> Harness:
    client = mcp_env.make_client()
    email = f"b01-r7-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    response = await provision(client, name="B01 round7 typed contract")
    assert response.status_code == 200, response.text
    body = response.json()
    return Harness(
        mcp_env,
        user_id,
        client,
        body["projectId"],
        body["editableBranchId"],
        build_context(user_id, scopes=ALL_SCOPES),
        body["mainBranchId"],
    )


async def _add_editor(mcp_env, owner: Harness) -> Harness:
    client = mcp_env.make_client()
    email = f"b01-r7-member-{uuid.uuid4().hex}@test.local"
    user_id = await register(client, email)
    await login(client, email)
    added = await owner.client.post(
        f"/api/projects/{owner.project_id}/members",
        json={"email": email, "role": "editor"},
    )
    assert added.status_code == 200, added.text
    branch = await client.post(
        f"/api/projects/{owner.project_id}/branches",
        json={"name": f"r7-member-{uuid.uuid4().hex[:8]}"},
    )
    assert branch.status_code == 201, branch.text
    member = Harness(
        mcp_env,
        user_id,
        client,
        owner.project_id,
        branch.json()["public_id"],
        build_context(user_id, scopes=ALL_SCOPES),
        owner.main_branch_id,
    )
    member.member_id = added.json()["memberId"]
    member.email = email
    return member


async def _actor(h: Harness) -> dict:
    return await h.create("/actors", {"name": "Customer", "description": "Buyer"}, "actor")


async def _feature(h: Harness, actor: dict | None = None) -> dict:
    body = {"name": "View invoice", "description": "Invoice feature"}
    if actor is not None:
        body["parent_id"] = None
    return await h.create("/features", body, "feature")


async def _scenario(h: Harness) -> tuple[dict, dict, dict]:
    actor = await _actor(h)
    feature = await _feature(h, actor)
    scenario = await h.create(
        "/scenarios",
        {
            "feature_id": feature["id"],
            "actor_id": actor["id"],
            "name": "Buy",
            "content": "Buyer submits an order",
        },
        "scenario",
    )
    return actor, feature, scenario


async def _ac(h: Harness) -> tuple[dict, dict, dict]:
    actor, feature, scenario = await _scenario(h)
    ac = await h.create(
        f"/scenarios/{scenario['id']}/acceptance_criteria",
        {"content": "Order is created", "position": 1},
        "ac",
    )
    return actor, scenario, ac


async def _business_object(h: Harness) -> dict:
    return await h.create(
        "/business_objects", {"name": "Order", "description": "Order object"}, "bo"
    )


async def _flow(h: Harness, feature: dict | None = None) -> dict:
    body = {"name": "Purchase", "description": "Purchase flow"}
    if feature is not None:
        body["feature_ids"] = [feature["id"]]
    return await h.create("/flows", body, "flow")


async def _step(h: Harness, flow: dict, name: str = "Review") -> dict:
    return await h.create(
        f"/flows/{flow['id']}/steps",
        {"name": name, "step_type": "systemAction"},
        "step",
    )


async def _rule(h: Harness) -> dict:
    return await h.create(
        "/rules",
        {"title": "Age rule", "statement": "Buyer must be adult"},
        "rule",
    )


def _ref(kind: str, value: dict) -> dict:
    return {"kind": kind, "logical_uuid": value["logical_uuid"]}


def _obj(kind: str, value: dict) -> str:
    return f"{kind}:{value['logical_uuid']}"


async def _case(action: str, h: Harness) -> CallSpec:
    if action == "actor.create":
        fields = {"name": "Customer", "description": "Test fixture"}
        return CallSpec(action, "actors", 200, "POST", "/actors", fields, "write_actor", {"operation": "create", "fields": fields})
    if action == "actor.update":
        actor = await _actor(h)
        fields = {"name": "Customer updated", "description": "Updated"}
        return CallSpec(action, "actors", 200, "PUT", f"/actors/{actor['id']}", fields, "write_actor", {"operation": "update", "object_ref": _obj("actor", actor), "fields": fields})
    if action == "actor.delete":
        actor = await _actor(h)
        return CallSpec(action, "actors", 200, "DELETE", f"/actors/{actor['id']}", {}, "write_actor", {"operation": "delete", "object_ref": _obj("actor", actor)})
    if action == "feature.create":
        fields = {"name": "View invoice", "description": "Test fixture"}
        return CallSpec(action, "features", 200, "POST", "/features", fields, "write_feature", {"operation": "create", "fields": fields})
    if action == "feature.update":
        actor = await _actor(h)
        feature = await _feature(h, actor)
        fields = {"name": "View invoice updated", "actors": [_ref("actor", actor)]}
        return CallSpec(action, "features", 200, "PUT", f"/features/{feature['id']}", {"name": "View invoice updated", "actor_ids": [actor["id"]]}, "write_feature", {"operation": "update", "object_ref": _obj("feature", feature), "fields": fields})
    if action == "feature.delete":
        feature = await _feature(h)
        return CallSpec(action, "features", 200, "DELETE", f"/features/{feature['id']}", {}, "write_feature", {"operation": "delete", "object_ref": _obj("feature", feature)})
    if action == "feature.scope.update":
        feature = await _feature(h)
        fields = {"status": "current", "reason": "in release", "positive_summary": "pos", "negative_summary": "neg"}
        return CallSpec(action, "feature_scopes", 200, "PUT", f"/features/{feature['id']}/scope", {"status": "current", "reason": "in release", "positiveSummary": "pos", "negativeSummary": "neg"}, "update_feature_scope", {"feature_ref": _obj("feature", feature), "fields": fields})
    if action == "scenario.create":
        actor, feature, _ = await _scenario(h)
        fields = {"name": "Buy", "content": "Buyer submits an order", "feature": _ref("feature", feature), "actor": _ref("actor", actor)}
        return CallSpec(action, "scenarios", 200, "POST", "/scenarios", {"feature_id": feature["id"], "actor_id": actor["id"], "name": "Buy", "content": "Buyer submits an order"}, "write_scenario", {"operation": "create", "fields": fields})
    if action == "scenario.update":
        actor, feature, scenario = await _scenario(h)
        fields = {"name": "Buy updated", "content": "Buyer submits an order updated"}
        return CallSpec(action, "scenarios", 200, "PUT", f"/scenarios/{scenario['id']}", fields, "write_scenario", {"operation": "update", "object_ref": _obj("scenario", scenario), "fields": fields})
    if action == "scenario.delete":
        actor, feature, scenario = await _scenario(h)
        return CallSpec(action, "scenarios", 200, "DELETE", f"/scenarios/{scenario['id']}", {}, "write_scenario", {"operation": "delete", "object_ref": _obj("scenario", scenario)})
    if action == "acceptance_criterion.create":
        actor, feature, scenario = await _scenario(h)
        fields = {"content": "Order is created", "position": 1, "scenario": _ref("scenario", scenario)}
        return CallSpec(action, "scenario_acceptance_criteria", 200, "POST", f"/scenarios/{scenario['id']}/acceptance_criteria", {"content": "Order is created", "position": 1}, "write_acceptance_criterion", {"operation": "create", "fields": fields})
    if action == "acceptance_criterion.update":
        actor, scenario, ac = await _ac(h)
        fields = {"content": "Order is created updated"}
        return CallSpec(action, "scenario_acceptance_criteria", 200, "PUT", f"/scenarios/{scenario['id']}/acceptance_criteria/{ac['id']}", fields, "write_acceptance_criterion", {"operation": "update", "object_ref": _obj("acceptance_criterion", ac), "fields": fields})
    if action == "acceptance_criterion.delete":
        actor, scenario, ac = await _ac(h)
        return CallSpec(action, "scenario_acceptance_criteria", 200, "DELETE", f"/scenarios/{scenario['id']}/acceptance_criteria/{ac['id']}", {}, "write_acceptance_criterion", {"operation": "delete", "object_ref": _obj("acceptance_criterion", ac)})
    if action == "business_object.create":
        fields = {"name": "Order", "description": "Order object"}
        return CallSpec(action, "business_objects", 200, "POST", "/business_objects", fields, "write_business_object", {"operation": "create", "fields": fields})
    if action == "business_object.update":
        bo = await _business_object(h)
        fields = {"name": "Order updated", "description": "Order object updated"}
        return CallSpec(action, "business_objects", 200, "PUT", f"/business_objects/{bo['id']}", fields, "write_business_object", {"operation": "update", "object_ref": _obj("business_object", bo), "fields": fields})
    if action == "business_object.delete":
        bo = await _business_object(h)
        return CallSpec(action, "business_objects", 200, "DELETE", f"/business_objects/{bo['id']}", {}, "write_business_object", {"operation": "delete", "object_ref": _obj("business_object", bo)})
    if action == "business_object_attribute.create":
        bo = await _business_object(h)
        fields = {"name": "total", "description": "total amount", "data_type": "decimal", "example": "0.00"}
        return CallSpec(action, "business_object_attributes", 200, "POST", f"/business_objects/{bo['id']}/attributes", fields, "manage_business_object_attributes", {"business_object_ref": _obj("business_object", bo), "operation": "create", "fields": fields})
    if action == "business_object_attribute.update":
        bo = await _business_object(h)
        attr = await h.create(f"/business_objects/{bo['id']}/attributes", {"name": "total", "description": "total amount", "data_type": "decimal", "example": "0.00"}, "attr")
        fields = {"name": "total", "description": "total amount updated", "data_type": "decimal", "example": "1.00"}
        return CallSpec(action, "business_object_attributes", 200, "PUT", f"/business_objects/{bo['id']}/attributes/{attr['id']}", fields, "manage_business_object_attributes", {"business_object_ref": _obj("business_object", bo), "operation": "update", "attribute_ref": _obj("business_object_attribute", attr), "fields": fields})
    if action == "business_object_attribute.delete":
        bo = await _business_object(h)
        attr = await h.create(f"/business_objects/{bo['id']}/attributes", {"name": "total", "description": "total amount", "data_type": "decimal", "example": "0.00"}, "attr")
        return CallSpec(action, "business_object_attributes", 200, "DELETE", f"/business_objects/{bo['id']}/attributes/{attr['id']}", {}, "manage_business_object_attributes", {"business_object_ref": _obj("business_object", bo), "operation": "delete", "attribute_ref": _obj("business_object_attribute", attr)})
    if action == "flow.create":
        feature = await _feature(h)
        fields = {"name": "Purchase", "description": "Purchase flow", "features": [_ref("feature", feature)]}
        return CallSpec(action, "flows", 200, "POST", "/flows", {"name": "Purchase", "description": "Purchase flow", "feature_ids": [feature["id"]]}, "write_flow", {"operation": "create", "fields": fields})
    if action == "flow.update":
        feature = await _feature(h)
        flow = await _flow(h, feature)
        fields = {"name": "Purchase updated", "description": "Purchase flow updated"}
        return CallSpec(action, "flows", 200, "PUT", f"/flows/{flow['id']}", fields, "write_flow", {"operation": "update", "object_ref": _obj("flow", flow), "fields": fields})
    if action == "flow.delete":
        flow = await _flow(h)
        return CallSpec(action, "flows", 200, "DELETE", f"/flows/{flow['id']}", {}, "write_flow", {"operation": "delete", "object_ref": _obj("flow", flow)})
    if action == "flow_step.create":
        flow = await _flow(h)
        fields = {"name": "Review", "step_type": "systemAction"}
        return CallSpec(action, "flow_steps", 200, "POST", f"/flows/{flow['id']}/steps", fields, "manage_flow_steps", {"flow_ref": _obj("flow", flow), "operation": "create", "fields": fields})
    if action == "flow_step.update":
        flow = await _flow(h)
        step = await _step(h, flow)
        fields = {"name": "Review updated"}
        return CallSpec(action, "flow_steps", 200, "PUT", f"/flows/{flow['id']}/steps/{step['id']}", fields, "manage_flow_steps", {"flow_ref": _obj("flow", flow), "operation": "update", "step_ref": _obj("flow_step", step), "fields": fields})
    if action == "flow_step.delete":
        flow = await _flow(h)
        step = await _step(h, flow)
        return CallSpec(action, "flow_steps", 200, "DELETE", f"/flows/{flow['id']}/steps/{step['id']}", {}, "manage_flow_steps", {"flow_ref": _obj("flow", flow), "operation": "delete", "step_ref": _obj("flow_step", step)})
    if action == "flow_step.reorder":
        flow = await _flow(h)
        first = await _step(h, flow, "First")
        second = await _step(h, flow, "Second")
        return CallSpec(action, "flow_steps", 200, "PUT", f"/flows/{flow['id']}/steps/reorder", {"step_ids": [second["id"], first["id"]]}, "manage_flow_steps", {"flow_ref": _obj("flow", flow), "operation": "reorder", "ordered_step_refs": [_obj("flow_step", second), _obj("flow_step", first)]})
    if action in {"flow_transition.create", "flow_transition.update", "flow_transition.delete"}:
        flow = await _flow(h)
        source = await _step(h, flow, "Source")
        target = await _step(h, flow, "Target")
        if action == "flow_transition.create":
            fields = {"source": _ref("flow_step", source), "target": _ref("flow_step", target), "label": "approve"}
            return CallSpec(action, "flow_transitions", 200, "POST", f"/flows/{flow['id']}/transitions", {"source_step_id": source["id"], "target_step_id": target["id"], "label": "approve"}, "manage_flow_transitions", {"flow_ref": _obj("flow", flow), "operation": "create", "fields": fields})
        transition = await h.create(
            f"/flows/{flow['id']}/transitions",
            {"source_step_id": source["id"], "target_step_id": target["id"], "label": "approve"},
            "transition",
        )
        if action == "flow_transition.update":
            fields = {"label": "approve updated"}
            return CallSpec(action, "flow_transitions", 200, "PUT", f"/flows/{flow['id']}/transitions/{transition['id']}", fields, "manage_flow_transitions", {"flow_ref": _obj("flow", flow), "operation": "update", "transition_ref": _obj("flow_transition", transition), "fields": fields})
        return CallSpec(action, "flow_transitions", 200, "DELETE", f"/flows/{flow['id']}/transitions/{transition['id']}", {}, "manage_flow_transitions", {"flow_ref": _obj("flow", flow), "operation": "delete", "transition_ref": _obj("flow_transition", transition)})
    if action == "rule.create":
        fields = {"title": "Age rule", "statement": "Buyer must be adult"}
        return CallSpec(action, "domain_rules", 201, "POST", "/rules", fields, "write_domain_rule", {"operation": "create", "fields": fields})
    if action == "rule.update":
        rule = await _rule(h)
        fields = {"title": "Age rule updated", "statement": "Buyer must be adult updated"}
        return CallSpec(action, "domain_rules", 200, "PUT", f"/rules/{rule['id']}", fields, "write_domain_rule", {"operation": "update", "object_ref": _obj("domain_rule", rule), "fields": fields})
    if action == "rule.delete":
        rule = await _rule(h)
        return CallSpec(action, "domain_rules", 200, "DELETE", f"/rules/{rule['id']}", {}, "write_domain_rule", {"operation": "delete", "object_ref": _obj("domain_rule", rule)})
    if action in {"rule_link.create", "rule_link.update", "rule_link.delete", "rule_link.replace"}:
        rule = await _rule(h)
        feature = await _feature(h)
        if action == "rule_link.replace":
            flow = await _flow(h)
            return CallSpec(action, "rule_links", 204, "PUT", "/rules/associations", {"targetKind": "flow", "targetLogicalUuid": flow["logical_uuid"], "ruleIds": [rule["id"]]}, "manage_rule_links", {"operation": "replace_target", "target_ref": _obj("flow", flow), "target_rule_refs": [_obj("rule", rule)]})
        link_fields = {"target_kind": "feature", "target_logical_uuid": feature["logical_uuid"], "link_purpose": "applies_to", "context_text": "feature rule"}
        if action == "rule_link.create":
            return CallSpec(action, "rule_links", 201, "POST", f"/rules/{rule['id']}/links", link_fields, "manage_rule_links", {"rule_ref": _obj("rule", rule), "operation": "create", "fields": link_fields})
        link = await h.create(f"/rules/{rule['id']}/links", link_fields, "link")
        if action == "rule_link.update":
            fields = {"context_text": "updated context"}
            return CallSpec(action, "rule_links", 200, "PATCH", f"/rules/{rule['id']}/links/{link['id']}", fields, "manage_rule_links", {"rule_ref": _obj("rule", rule), "operation": "update", "link_ref": _obj("rule_link", link), "fields": fields})
        return CallSpec(action, "rule_links", 200, "DELETE", f"/rules/{rule['id']}/links/{link['id']}", {}, "manage_rule_links", {"rule_ref": _obj("rule", rule), "operation": "delete", "link_ref": _obj("rule_link", link)})
    raise AssertionError(action)


ACTION_CASES = [
    "actor.create", "actor.update", "actor.delete",
    "feature.create", "feature.update", "feature.delete",
    "feature.scope.update",
    "scenario.create", "scenario.update", "scenario.delete",
    "acceptance_criterion.create", "acceptance_criterion.update", "acceptance_criterion.delete",
    "business_object.create", "business_object.update", "business_object.delete",
    "business_object_attribute.create", "business_object_attribute.update", "business_object_attribute.delete",
    "flow.create", "flow.update", "flow.delete",
    "flow_step.create", "flow_step.update", "flow_step.delete", "flow_step.reorder",
    "flow_transition.create", "flow_transition.update", "flow_transition.delete",
    "rule.create", "rule.update", "rule.delete",
    "rule_link.create", "rule_link.update", "rule_link.delete", "rule_link.replace",
]


@pytest.mark.asyncio
async def test_typed_write_tool_annotations_match_delete_semantics():
    tools = {tool.name: tool for tool in await server.list_tools()}
    destructive = {
        "write_actor",
        "write_feature",
        "write_scenario",
        "write_business_object",
        "write_flow",
        "write_domain_rule",
        "write_acceptance_criterion",
        "manage_flow_steps",
        "manage_flow_transitions",
        "manage_business_object_attributes",
        "manage_rule_links",
        "apply_changes",
        "apply_and_commit",
    }
    for name in destructive:
        assert tools[name].annotations.destructive_hint is True, name
        assert tools[name].annotations.read_only_hint is False, name
    assert tools["update_feature_scope"].annotations.destructive_hint is False
_EXPECTED_ACTION = {
    "feature.scope.update": "requirement.feature.scope.update",
    "flow_step.reorder": "requirement.flow_step.reorder",
    "rule_link.replace": "requirement.rule_link.replace",
}


def _action_id(case_action: str) -> str:
    if case_action in _EXPECTED_ACTION:
        return _EXPECTED_ACTION[case_action]
    domain, operation = case_action.rsplit(".", 1)
    prefix = {
        "actor": "requirement.actor",
        "feature": "requirement.feature",
        "scenario": "requirement.scenario",
        "acceptance_criterion": "requirement.acceptance_criterion",
        "business_object": "requirement.business_object",
        "business_object_attribute": "requirement.business_object_attribute",
        "flow": "requirement.flow",
        "flow_step": "requirement.flow_step",
        "flow_transition": "requirement.flow_transition",
        "rule": "requirement.rule",
        "rule_link": "requirement.rule_link",
    }[domain]
    return f"{prefix}.{operation}"


@pytest.mark.asyncio
@pytest.mark.parametrize("case_action", ACTION_CASES)
@pytest.mark.parametrize("first", ["http", "mcp"])
async def test_typed_single_actions_share_receipts_across_entries(
    mcp_env, case_action, first
):
    h = await _project(mcp_env)
    spec = await _case(case_action, h)
    revision = await h.revision()
    key = f"r7-{case_action}-{first}-{uuid.uuid4().hex}"
    expected_action = _action_id(case_action)
    before = h.snapshot(key, spec.table)

    async def call_via(via: str):
        if via == "http":
            response = await h.http(
                spec.http_method, spec.http_path, spec.http_body, key, revision
            )
            return {"via": via, "status": response.status_code, "text": response.text}
        return {"via": via, **await h.mcp(spec.mcp_tool, spec.mcp_args, key, revision)}

    async def assert_first(result: dict, via: str):
        if via == "http":
            assert result["status"] == spec.expected_status, (case_action, result)
        else:
            assert result["ok"] is True, (case_action, result)
            assert result["replay"] in (None, False), (case_action, result)

    async def assert_replay(result: dict, via: str):
        if via == "http":
            assert result["status"] == spec.expected_status, (case_action, result)
        else:
            assert result["ok"] is True, (case_action, result)
            assert result["replay"] is True, (case_action, result)

    first_result = await call_via(first)
    await assert_first(first_result, first)
    after_first = h.snapshot(key, spec.table)
    assert len(after_first["receipts"]) == 1, (case_action, after_first)
    assert after_first["receipts"][0][0] == expected_action, (case_action, after_first)
    assert after_first["receipts"][0][1] == spec.expected_status, (case_action, after_first)

    same_replay = await call_via(first)
    await assert_replay(same_replay, first)
    assert h.snapshot(key, spec.table) == after_first, case_action

    other = "mcp" if first == "http" else "http"
    cross_replay = await call_via(other)
    await assert_replay(cross_replay, other)
    assert h.snapshot(key, spec.table) == after_first, case_action


_CONFLICT_CASES = [
    "actor.update",
    "feature.scope.update",
    "scenario.update",
    "business_object_attribute.update",
    "flow_step.reorder",
    "rule_link.update",
]


def _error_code(via: str, result: dict) -> str | None:
    if via == "http":
        detail = json.loads(result["text"]).get("detail")
        return detail.get("code") if isinstance(detail, dict) else None
    error = result.get("error")
    return error.get("code") if isinstance(error, dict) else None


def _changed_inputs(via: str, spec: CallSpec) -> tuple[dict, dict]:
    body = dict(spec.http_body)
    args = {key: value for key, value in spec.mcp_args.items()}
    if spec.action == "actor.update":
        if via == "http":
            body["name"] = "Different actor"
        else:
            args["fields"] = {"name": "Different actor"}
    elif spec.action == "feature.scope.update":
        if via == "http":
            body["reason"] = "different reason"
        else:
            args["fields"] = {**args["fields"], "reason": "different reason"}
    elif spec.action == "scenario.update":
        if via == "http":
            body["name"] = "Different scenario"
        else:
            args["fields"] = {**args["fields"], "name": "Different scenario"}
    elif spec.action == "business_object_attribute.update":
        if via == "http":
            body["description"] = "different description"
        else:
            args["fields"] = {**args["fields"], "description": "different description"}
    elif spec.action == "flow_step.reorder":
        if via == "http":
            body["step_ids"] = list(reversed(body["step_ids"]))
        else:
            args["ordered_step_refs"] = list(reversed(args["ordered_step_refs"]))
    elif spec.action == "rule_link.update":
        if via == "http":
            body["context_text"] = "different context"
        else:
            args["fields"] = {**args["fields"], "context_text": "different context"}
    else:
        raise AssertionError(spec.action)
    return body, args


async def _call_changed(
    h: Harness, spec: CallSpec, via: str, key: str, revision: int, *, revision_delta: int = 0
) -> dict:
    body, args = _changed_inputs(via, spec)
    if revision_delta:
        body, args = spec.http_body, spec.mcp_args
    if via == "http":
        response = await h.http(
            spec.http_method,
            spec.http_path,
            body,
            key,
            revision + revision_delta,
        )
        return {"via": via, "status": response.status_code, "text": response.text}
    return {
        "via": via,
        **await h.mcp(
            spec.mcp_tool, args, key, revision + revision_delta
        ),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("case_action", _CONFLICT_CASES)
@pytest.mark.parametrize("first", ["http", "mcp"])
async def test_same_key_changed_payload_conflicts_across_entries(
    mcp_env, case_action, first
):
    h = await _project(mcp_env)
    spec = await _case(case_action, h)
    revision = await h.revision()
    key = f"r7-conflict-{case_action}-{first}-{uuid.uuid4().hex}"
    first_result = (
        await h.http(spec.http_method, spec.http_path, spec.http_body, key, revision)
        if first == "http"
        else {"ok": True, **await h.mcp(spec.mcp_tool, spec.mcp_args, key, revision)}
    )
    if first == "http":
        assert first_result.status_code == spec.expected_status, first_result.text
    else:
        assert first_result["ok"] is True, first_result
    after_first = h.snapshot(key, spec.table)
    other = "mcp" if first == "http" else "http"
    changed = await _call_changed(h, spec, other, key, revision)
    if other == "http":
        assert changed["status"] == 409, changed
    else:
        assert changed["ok"] is False, changed
    assert _error_code(other, changed) == "idempotency_conflict", changed
    assert h.snapshot(key, spec.table) == after_first, case_action


@pytest.mark.asyncio
@pytest.mark.parametrize("case_action", _CONFLICT_CASES)
@pytest.mark.parametrize("first", ["http", "mcp"])
async def test_same_key_changed_revision_conflicts_across_entries(
    mcp_env, case_action, first
):
    h = await _project(mcp_env)
    spec = await _case(case_action, h)
    revision = await h.revision()
    key = f"r7-revision-{case_action}-{first}-{uuid.uuid4().hex}"
    first_result = (
        await h.http(spec.http_method, spec.http_path, spec.http_body, key, revision)
        if first == "http"
        else {"ok": True, **await h.mcp(spec.mcp_tool, spec.mcp_args, key, revision)}
    )
    if first == "http":
        assert first_result.status_code == spec.expected_status, first_result.text
    else:
        assert first_result["ok"] is True, first_result
    after_first = h.snapshot(key, spec.table)
    other = "mcp" if first == "http" else "http"
    changed = await _call_changed(
        h, spec, other, key, revision, revision_delta=1
    )
    if other == "http":
        assert changed["status"] == 409, changed
    else:
        assert changed["ok"] is False, changed
    assert _error_code(other, changed) == "idempotency_conflict", changed
    assert h.snapshot(key, spec.table) == after_first, case_action


@pytest.mark.asyncio
@pytest.mark.parametrize("case_action", _CONFLICT_CASES)
async def test_typed_single_replay_is_rejected_after_member_downgrade(
    mcp_env, case_action
):
    owner = await _project(mcp_env)
    member = await _add_editor(mcp_env, owner)
    owner.branch_id = member.branch_id
    spec = await _case(case_action, owner)
    revision = await member.revision()
    key = f"r7-downgrade-{case_action}-{uuid.uuid4().hex}"
    first = await member.http(
        spec.http_method, spec.http_path, spec.http_body, key, revision
    )
    assert first.status_code == spec.expected_status, first.text
    downgrade = await owner.client.patch(
        f"/api/projects/{owner.project_id}/members/{member.member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgrade.status_code == 200, downgrade.text
    after_downgrade = owner.snapshot(key, spec.table)
    replay = await member.http(
        spec.http_method, spec.http_path, spec.http_body, key, revision
    )
    assert replay.status_code == 403, replay.text
    assert owner.snapshot(key, spec.table) == after_downgrade, case_action


@pytest.mark.asyncio
async def test_typed_single_replay_is_rejected_after_member_removed(mcp_env):
    owner = await _project(mcp_env)
    member = await _add_editor(mcp_env, owner)
    key = f"r7-removed-{uuid.uuid4().hex}"
    fields = {"name": "Member feature", "description": "removed member"}
    revision = await member.revision()
    first = await member.mcp(
        "write_feature",
        {"operation": "create", "fields": fields},
        key,
        revision,
    )
    assert first["ok"] is True, first
    removed = await owner.client.delete(
        f"/api/projects/{owner.project_id}/members/{member.member_id}"
    )
    assert removed.status_code == 200, removed.text
    after_remove = owner.snapshot(key, "features")
    replay = await member.mcp(
        "write_feature",
        {"operation": "create", "fields": fields},
        key,
        revision,
    )
    assert replay["ok"] is False, replay
    assert owner.snapshot(key, "features") == after_remove


@pytest.mark.asyncio
async def test_typed_single_write_rejected_on_protected_branch(mcp_env):
    owner = await _project(mcp_env)
    key = f"r7-protected-{uuid.uuid4().hex}"
    response = await owner.client.post(
        f"/api/projects/{owner.project_id}/actors",
        params={"branch": owner.main_branch_id},
        json={"name": "Protected", "description": "rejected"},
        headers={
            "X-Model-Revision": str(await owner.revision()),
            "Idempotency-Key": key,
        },
    )
    assert response.status_code == 403, response.text
    assert owner.snapshot(key, "actors")["receipts"] == []


@pytest.mark.asyncio
async def test_typed_single_write_rejects_cross_project_reference(mcp_env):
    owner = await _project(mcp_env)
    other = await _project(mcp_env)
    foreign_actor = await _actor(other)
    feature = await _feature(owner)
    revision = await owner.revision()
    key = f"r7-cross-project-{uuid.uuid4().hex}"
    before = owner.snapshot(key, "features")
    response = await owner.client.put(
        f"/api/projects/{owner.project_id}/features/{feature['id']}",
        params={"branch": owner.branch_id},
        json={"actorIds": [foreign_actor["id"]]},
        headers={
            "X-Model-Revision": str(revision),
            "Idempotency-Key": key,
        },
    )
    assert response.status_code == 400, response.text
    assert owner.snapshot(key, "features") == before


@pytest.mark.asyncio
async def test_typed_single_delete_replay_does_not_rebind_reused_numeric_id(mcp_env):
    owner = await _project(mcp_env)
    actor = await _actor(owner)
    revision = await owner.revision()
    key = f"r7-rebind-{uuid.uuid4().hex}"
    first = await owner.http(
        "DELETE", f"/actors/{actor['id']}", {}, key, revision
    )
    assert first.status_code == 200, first.text
    created = await owner.client.post(
        f"/api/projects/{owner.project_id}/actors",
        params={"branch": owner.branch_id},
        json={"name": "Customer", "description": "replacement"},
        headers={"X-Model-Revision": str(await owner.revision())},
    )
    assert created.status_code == 200, created.text
    assert created.json()["actor_id"] == actor["id"], (
        "isolated SQLite should exercise numeric identity reuse"
    )
    after_replacement = owner.snapshot(key, "actors")
    replay = await owner.http(
        "DELETE", f"/actors/{actor['id']}", {}, key, revision
    )
    assert replay.status_code == 200, replay.text
    assert owner.snapshot(key, "actors") == after_replacement
    assert owner.snapshot(key, "actors")["counts"]["actors"] == 1
