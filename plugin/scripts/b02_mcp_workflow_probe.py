"""B02 verification probe: real uvicorn, OAuth Bearer, MCP SDK, fresh SQLite.

This probe records:
- live MCP tools/list and a diff against the archived early snapshot;
- inline compare/export and controlled-model inline acceptance generation;
- project creation, typed writes, unconfirmed assumptions, stale revision conflict;
- candidate preview/accept;
- personal/default-policy commit/MR/review/merge;
- new-session/branch recovery and exports.

It is a verification harness, not plugin runtime code. It never stores tokens in
the evidence output.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import shutil
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "round2" / "workflow"
OLD_TOOLS = (
    WORKSPACE
    / "docs/implementation_plan/workbench_agent_integration/part_b_agent/artifacts"
    / "b01_real_mcp_tools_list.json"
)


class _ControlledModelHandler(BaseHTTPRequestHandler):
    payload = {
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
    received: list[dict] = []

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        _ControlledModelHandler.received.append({"path": self.path, "body": json.loads(body)})
        content = json.dumps(self.payload, ensure_ascii=False)
        response = json.dumps(
            {
                "id": "b02-controlled",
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


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    return verifier, challenge


def _start_controlled_model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ControlledModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _tool_schema_diff(new_tools: list[dict]) -> dict:
    if not OLD_TOOLS.is_file():
        return {"archived_snapshot": None, "note": "archived early snapshot not present"}
    old = {tool["name"]: tool for tool in json.loads(OLD_TOOLS.read_text(encoding="utf-8"))}
    new = {tool["name"]: tool for tool in new_tools}
    old_only = sorted(set(old) - set(new))
    new_only = sorted(set(new) - set(old))
    schema_changed = []
    for name in sorted(set(old) & set(new)):
        if old[name].get("input_schema") != new[name].get("input_schema"):
            schema_changed.append(name)
    return {
        "archived_snapshot": "docs/implementation_plan/workbench_agent_integration/part_b_agent/artifacts/b01_real_mcp_tools_list.json",
        "old_count": len(old),
        "new_count": len(new),
        "old_only": old_only,
        "new_only": new_only,
        "schema_changed_count": len(schema_changed),
        "schema_changed": schema_changed,
    }


async def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    _ControlledModelHandler.received = []
    model_server = _start_controlled_model()
    model_base = f"http://127.0.0.1:{model_server.server_address[1]}"
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = OUT / "probe.db"
    os.environ.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
            "ENV": "development",
            "PUBLIC_BASE_URL": base,
            "PUBLIC_WEB_URL": "http://localhost:3000",
            "OAUTH_API_RESOURCE": f"{base}/api",
            "OAUTH_MCP_RESOURCE": f"{base}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        }
    )
    sys.path.insert(0, str(WORKSPACE))
    os.chdir(WORKSPACE)
    import httpx
    import httpx2
    import uvicorn
    from mcp.client.client import Client
    from mcp.client.streamable_http import streamable_http_client

    from backend.main import app

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    result: dict = {"base": base, "checks": {}}

    def record(name: str, **data):
        result["checks"][name] = data

    try:
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=40.0) as browser:
            for _ in range(300):
                try:
                    if (await browser.get("/api/health", timeout=2.0)).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError("local server did not start")
            email = f"b02-workflow-{secrets.token_hex(4)}@example.test"
            registered = await browser.post(
                "/api/auth/register", json={"email": email, "password": "b02-workflow-password"}
            )
            assert registered.status_code == 200, registered.text
            logged_in = await browser.post(
                "/api/auth/login", json={"email": email, "password": "b02-workflow-password"}
            )
            assert logged_in.status_code == 200, logged_in.text
            configured = await browser.put(
                "/api/account/llm-config",
                json={"api_url": model_base, "api_key": "controlled-key", "model_name": "controlled-model"},
            )
            assert configured.status_code == 200, configured.text

            scopes = [
                "projects:read", "projects:manage", "requirements:read", "requirements:write",
                "generation:invoke", "collaboration:read", "collaboration:write",
                "versions:read", "versions:write", "knowledge:read", "knowledge:write",
                "diagnostics:read", "diagnostics:write", "exports:read", "project.create",
                "capabilities:invoke",
            ]
            redirect_uri = "http://127.0.0.1:8765/b02-callback"
            oauth_client = await browser.post(
                "/oauth/register",
                json={
                    "client_name": "B02 MCP workflow probe",
                    "redirect_uris": [redirect_uri],
                    "token_endpoint_auth_method": "none",
                    "scope": " ".join(scopes),
                },
            )
            assert oauth_client.status_code == 201, oauth_client.text
            client_id = oauth_client.json()["client_id"]
            verifier, challenge = _pkce()
            oauth_params = {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(scopes),
                "state": "b02-workflow",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": f"{base}/mcp",
            }
            decision = await browser.post(
                "/api/oauth/authorization-decision",
                json={
                    **oauth_params,
                    "decision": "approve",
                    "grantedScopes": scopes,
                    "projectAccessMode": "all",
                    "projectIds": [],
                },
            )
            assert decision.status_code == 200, decision.text
            code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
            token_response = await browser.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                    "resource": f"{base}/mcp",
                },
            )
            assert token_response.status_code == 200, token_response.text
            token = token_response.json()["access_token"]
            result["oauth_token_issued"] = True

        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, timeout=60.0, trust_env=False
        ) as mcp_http:

            async with Client(streamable_http_client(f"{base}/mcp", http_client=mcp_http)) as mcp:
                tools = await mcp.list_tools()
                tool_list = [
                    {"name": tool.name, "description": tool.description, "input_schema": tool.input_schema}
                    for tool in tools.tools
                ]
                (OUT / "mcp_tools_list.json").write_text(
                    json.dumps(tool_list, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                result["tools_count"] = len(tool_list)
                result["tool_schema_diff"] = _tool_schema_diff(tool_list)

                async def call(tool_name: str, **kwargs):
                    try:
                        reply = await mcp.call_tool(tool_name, kwargs)
                        body = reply.structured_content or {}
                        if not body:
                            for content in reply.content:
                                text = getattr(content, "text", None)
                                if text:
                                    body = json.loads(text)
                                    break
                        return {
                            "ok": not bool(reply.is_error) and bool(body.get("ok", False)),
                            "is_error": bool(reply.is_error),
                            "error": body.get("error"),
                            "body": body,
                        }
                    except Exception as error:  # protocol/client error
                        return {"ok": False, "is_error": True, "exception": repr(error), "body": {}}

                def body(call_result):
                    return call_result.get("body") or {}

                observed = {}
                conn = await call("get_connection_context")
                observed["get_connection_context"] = {k: conn.get(k) for k in ("ok", "is_error")}
                projects = await call("list_projects")
                record("analysis_inline_before_project", projects_returned=len((body(projects).get("items") or [])))
                left = {"actors": [{"logical_uuid": "a1", "name": "Buyer"}]}
                right = {"actors": [{"logical_uuid": "a1", "name": "Seller"}]}
                compared = await call("inline_semantic_compare", left=left, right=right)
                exported = await call("inline_export_json", payload={"actors": [{"name": "Buyer"}]})
                generated = await call(
                    "generate_acceptance_criteria_inline",
                    scenario_name="提交报销单",
                    scenario_content="员工填写报销单并提交，财务审核后入账。",
                    actor_name="员工",
                    actor_description="提交报销单的人",
                    feature_name="报销",
                    feature_description="报销流程",
                    user_requirements="支持员工报销",
                )
                projects_after_inline = await call("list_projects")
                record(
                    "b02_07_inline_generate_compare_export",
                    compare_result=(body(compared).get("result") or {}),
                    compare_ok=compared["ok"],
                    export_hash=body(exported).get("input_hash"),
                    export_media=((body(exported).get("result") or {}).get("mediaType")),
                    acceptance_criteria=((body(generated).get("result") or {}).get("acceptance_criteria")),
                    generated_ok=generated["ok"],
                    generated_error=generated.get("error"),
                    projects_before=len((body(projects).get("items") or [])),
                    projects_after=len((body(projects_after_inline).get("items") or [])),
                    controlled_model_calls=len(_ControlledModelHandler.received),
                )

                created = await call(
                    "create_project",
                    name="B02 workflow probe",
                    initial_intent="Clarify requirements and verify plugin workflows",
                    description="isolated B02 verification",
                    idempotency_key="b02-workflow-create-project",
                )
                project_ref = body(created).get("project_ref")
                branch_ref = body(created).get("branch_ref")
                record(
                    "b02_03/05 create_project",
                    ok=created["ok"],
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    model_revision=body(created).get("model_revision"),
                    error=created.get("error"),
                )
                workspace = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=branch_ref, include_objects=True
                )
                workspace_body = body(workspace)
                revision_1 = ((workspace_body.get("project") or {}).get("model_revision"))
                record(
                    "initial_workspace",
                    ok=workspace["ok"],
                    revision=revision_1,
                    object_count=len(workspace_body.get("objects") or []),
                    read_ref=workspace_body.get("read_ref"),
                )

                applied = await call(
                    "apply_changes",
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    operations=[
                        {"op": "create", "kind": "actor", "client_ref": "buyer",
                         "fields": {"name": "Buyer", "description": "Purchases items"}},
                        {"op": "create", "kind": "feature", "client_ref": "checkout",
                         "fields": {"name": "Checkout", "description": "Buy an item"}},
                    ],
                    expected_model_revision=revision_1,
                    idempotency_key="b02-workflow-initial-write",
                )
                workspace_2 = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=branch_ref, include_objects=True
                )
                workspace_2_body = body(workspace_2)
                revision_2 = ((workspace_2_body.get("project") or {}).get("model_revision"))
                objects_2 = workspace_2_body.get("objects") or []
                buyer = next((obj for obj in objects_2 if obj.get("name") == "Buyer"), None)
                checkout = next((obj for obj in objects_2 if obj.get("name") == "Checkout"), None)
                record(
                    "b02_03/b02_04 typed_write_and_unconfirmed",
                    apply_ok=applied["ok"],
                    apply_error=applied.get("error"),
                    revision_after=revision_2,
                    buyer=buyer,
                    checkout=checkout,
                )

                # HTTP Web-surface readback (same account cookie, same backend).
                async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=40.0) as web_client:
                    web_login = await web_client.post(
                        "/api/auth/login", json={"email": email, "password": "b02-workflow-password"}
                    )
                    assert web_login.status_code == 200, web_login.text
                    hydration = await web_client.get(
                        f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}
                    )
                record(
                    "b02_03 web_readback_hydrate",
                    status=hydration.status_code,
                    contains_buyer="Buyer" in hydration.text,
                    contains_checkout="Checkout" in hydration.text,
                )

                stale = await call(
                    "apply_changes",
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    operations=[
                        {"op": "create", "kind": "feature", "client_ref": "stale",
                         "fields": {"name": "Stale attempt", "description": "must not persist"}}
                    ],
                    expected_model_revision=revision_1,
                    idempotency_key="b02-workflow-stale-write",
                )
                workspace_3 = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=branch_ref, include_objects=True
                )
                workspace_3_body = body(workspace_3)
                record(
                    "b02_04 stale_revision_conflict",
                    stale_ok=stale["ok"],
                    stale_error=stale.get("error"),
                    revision_after_stale=((workspace_3_body.get("project") or {}).get("model_revision")),
                    stale_object_present=any(obj.get("name") == "Stale attempt" for obj in (workspace_3_body.get("objects") or [])),
                    object_count=len(workspace_3_body.get("objects") or []),
                )

                summary = await call("get_confirmation_summary", project_ref=project_ref, branch_ref=branch_ref)
                record("b02_04 confirmation_summary", ok=summary["ok"], summary=body(summary))

                # Candidate group 1 and 2: explicit operations, preview, then one user-chosen accept.
                cand1 = await call(
                    "submit_candidate_operations",
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    title="Add buyer actor candidate",
                    rationale="explicit candidate for comparison",
                    operations=[{"op": "create", "kind": "actor", "client_ref": "buyer-candidate",
                                 "fields": {"name": "Buyer candidate", "description": "Candidate actor"}}],
                    base_revision=revision_2,
                    idempotency_key="b02-workflow-candidate-1",
                )
                cand2 = await call(
                    "submit_candidate_operations",
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    title="Add seller actor candidate",
                    rationale="alternative candidate for comparison",
                    operations=[{"op": "create", "kind": "actor", "client_ref": "seller-candidate",
                                 "fields": {"name": "Seller candidate", "description": "Alternative actor"}}],
                    base_revision=revision_2,
                    idempotency_key="b02-workflow-candidate-2",
                )

                def group_choice(response):
                    payload = body(response)
                    group = payload.get("id") or payload.get("group_id")
                    choices = payload.get("choices") or []
                    choice = (choices[0] or {}).get("id") if choices else None
                    return group, choice

                group1, choice1 = group_choice(cand1)
                group2, choice2 = group_choice(cand2)
                detail1 = await call("get_candidate_group", project_ref=project_ref, group_ref=f"choice_group:{group1}", branch_ref=branch_ref)
                detail2 = await call("get_candidate_group", project_ref=project_ref, group_ref=f"choice_group:{group2}", branch_ref=branch_ref)
                preview1 = await call("preview_candidate", project_ref=project_ref, choice_ref=f"choice:{choice1}", branch_ref=branch_ref)
                preview2 = await call("preview_candidate", project_ref=project_ref, choice_ref=f"choice:{choice2}", branch_ref=branch_ref)
                record(
                    "b02_04 candidate_compare",
                    group1=group1,
                    choice1=choice1,
                    group2=group2,
                    choice2=choice2,
                    create1_ok=cand1["ok"],
                    create2_ok=cand2["ok"],
                    detail1_status=((body(detail1).get("object") or {}).get("status")),
                    detail2_status=((body(detail2).get("object") or {}).get("status")),
                    preview1_valid=((body(preview1).get("result") or {}).get("valid")),
                    preview2_valid=((body(preview2).get("result") or {}).get("valid")),
                    accept_not_called_yet=True,
                )
                accepted = await call(
                    "accept_candidate",
                    project_ref=project_ref,
                    branch_ref=branch_ref,
                    choice_id=choice1,
                    expected_model_revision=revision_2,
                    idempotency_key="b02-workflow-accept-buyer",
                )
                workspace_4 = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=branch_ref, include_objects=True
                )
                objects_4 = body(workspace_4).get("objects") or []
                record(
                    "b02_04 candidate_accept",
                    ok=accepted["ok"],
                    error=accepted.get("error"),
                    buyer_candidate_present=any(obj.get("name") == "Buyer candidate" for obj in objects_4),
                    seller_candidate_present=any(obj.get("name") == "Seller candidate" for obj in objects_4),
                )

                branches = await call("list_branches", project_ref=project_ref)
                branch_items = body(branches).get("items") or []
                main_branch = next((item for item in branch_items if item.get("name") == "main"), None)
                if not main_branch:
                    main_branch = next((item for item in branch_items if item.get("is_default")), None)
                record(
                    "b02_05 branches",
                    branch_items=[{"name": i.get("name"), "ref": i.get("branch_ref"), "is_default": i.get("is_default"), "is_protected": i.get("is_protected")} for i in branch_items],
                    main_ref=(main_branch or {}).get("branch_ref"),
                )
                policy = await call("get_merge_policy", project_ref=project_ref)
                record("b02_04/b02_05 merge_policy", ok=policy["ok"], policy=body(policy))

                # Feature branch + commit + MR under the default owner-managed policy.
                new_branch = await call(
                    "create_branch",
                    project_ref=project_ref,
                    name="b02-feature",
                    source_branch_public_id=branch_ref,
                    idempotency_key="b02-workflow-branch",
                )
                feature_branch = body(new_branch).get("branch_ref")
                feature_ws = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=feature_branch, include_objects=True
                )
                feature_rev = ((body(feature_ws).get("project") or {}).get("model_revision"))
                committed = await call(
                    "apply_and_commit",
                    project_ref=project_ref,
                    branch_ref=feature_branch,
                    operations=[{"op": "create", "kind": "feature", "client_ref": "export-feature",
                                 "fields": {"name": "Export requirements", "description": "Export branch requirements"}}],
                    message="Add export requirement on feature branch",
                    expected_model_revision=feature_rev,
                    expected_head_commit_public_id=(body(feature_ws).get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None,
                    idempotency_key="b02-workflow-feature-commit",
                )
                record(
                    "b02_07 feature_branch_commit",
                    branch_ref=feature_branch,
                    ok=committed["ok"],
                    error=committed.get("error"),
                    commit_ref=((body(committed).get("commit") or {}).get("public_id") or (body(committed).get("commit") or {}).get("commit_ref") or body(committed).get("commit_ref")),
                )
                main_ref = (main_branch or {}).get("branch_ref") or branch_ref
                mr = await call(
                    "create_merge_request",
                    project_ref=project_ref,
                    title="B02 workflow feature merge",
                    source_branch_public_id=feature_branch,
                    target_branch_public_id=main_ref,
                    description="Verify default owner-managed merge flow",
                    idempotency_key="b02-workflow-mr",
                )
                mr_ref = body(mr).get("mr_ref")
                reviewed = await call("review_merge_request", project_ref=project_ref, mr_ref=mr_ref, decision="approved", comment="owner-managed probe approval")
                preview = await call("get_merge_request", project_ref=project_ref, mr_ref=mr_ref, view="preview")
                preview_result = body(preview).get("result") or {}
                merge_payload = {
                    "resolutions": [],
                    "merge_base_public_id": preview_result.get("merge_base_public_id"),
                    "source_head_public_id": preview_result.get("source_head_public_id"),
                    "target_head_public_id": preview_result.get("target_head_public_id"),
                    "target_model_revision": preview_result.get("target_model_revision"),
                    "policy_revision": preview_result.get("policy_revision"),
                }
                merged = await call(
                    "merge_merge_request",
                    project_ref=project_ref,
                    mr_ref=mr_ref,
                    payload=merge_payload,
                    idempotency_key="b02-workflow-merge",
                )
                main_ws = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=main_ref, include_objects=True
                )
                main_objects = body(main_ws).get("objects") or []
                record(
                    "b02_07 personal_merge",
                    mr_ref=mr_ref,
                    review_ok=reviewed["ok"],
                    review_error=reviewed.get("error"),
                    preview_ok=preview["ok"],
                    merge_ok=merged["ok"],
                    merge_error=merged.get("error"),
                    merge_status=((body(merged).get("merge") or {}).get("status") or (body(merged).get("merge_request") or {}).get("status")),
                    main_contains_export=any(obj.get("name") == "Export requirements" for obj in main_objects),
                )

                # A second branch with a distinct commit, for branch-switch/new-session recovery.
                branch_b = await call(
                    "create_branch",
                    project_ref=project_ref,
                    name="b02-branch-b",
                    source_branch_public_id=branch_ref,
                    idempotency_key="b02-workflow-branch-b",
                )
                branch_b_ref = body(branch_b).get("branch_ref")
                branch_b_ws = await call(
                    "get_workspace_context", project_ref=project_ref, branch_ref=branch_b_ref, include_objects=True
                )
                branch_b_rev = ((body(branch_b_ws).get("project") or {}).get("model_revision"))
                await call(
                    "apply_and_commit",
                    project_ref=project_ref,
                    branch_ref=branch_b_ref,
                    operations=[{"op": "create", "kind": "feature", "client_ref": "audit-feature",
                                 "fields": {"name": "Audit branch requirement", "description": "Only on branch B"}}],
                    message="Add audit requirement on branch B",
                    expected_model_revision=branch_b_rev,
                    expected_head_commit_public_id=(body(branch_b_ws).get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None,
                    idempotency_key="b02-workflow-branch-b-commit",
                )
                main_ws2 = await call("get_workspace_context", project_ref=project_ref, branch_ref=main_ref, include_objects=True)
                branch_b_ws2 = await call("get_workspace_context", project_ref=project_ref, branch_ref=branch_b_ref, include_objects=True)
                record(
                    "b02_05 branch_switch",
                    main_has_audit=any(o.get("name") == "Audit branch requirement" for o in (body(main_ws2).get("objects") or [])),
                    branch_b_has_audit=any(o.get("name") == "Audit branch requirement" for o in (body(branch_b_ws2).get("objects") or [])),
                    main_ref=main_ref,
                    branch_b_ref=branch_b_ref,
                )

                link = await call("get_view_link", project_ref=project_ref, branch_ref=branch_ref, view="overview")
                record("b02_07 view_link", ok=link["ok"], links=body(link).get("links"), view=body(link).get("view"))
                export_md = await call("export_project", project_ref=project_ref, branch_ref=main_ref, format="markdown")
                export_json = await call("export_project", project_ref=project_ref, branch_ref=main_ref, format="json")
                record(
                    "b02_07 export",
                    markdown_ok=export_md["ok"],
                    markdown_format=body(export_md).get("format"),
                    markdown_media=body(export_md).get("media_type"),
                    markdown_has_export="Export requirements" in (body(export_md).get("content") or ""),
                    json_ok=export_json["ok"],
                    json_format=body(export_json).get("format"),
                    json_keys=sorted((body(export_json).get("result") or {}).keys())[:20],
                )

                # New MCP client/session (new chat basis) with the same account and token.
                async with Client(streamable_http_client(f"{base}/mcp", http_client=mcp_http)) as second:
                    async def call2(tool_name: str, **kwargs):
                        reply = await second.call_tool(tool_name, kwargs)
                        body2 = reply.structured_content or {}
                        return reply.is_error, body2

                    err_main, main_new = await call2("get_workspace_context", project_ref=project_ref, branch_ref=main_ref, include_objects=True)
                    err_b, b_new = await call2("get_workspace_context", project_ref=project_ref, branch_ref=branch_b_ref, include_objects=True)
                    record(
                        "b02_05 new_session_recovery",
                        main_ok=not err_main,
                        branch_b_ok=not err_b,
                        main_has_export=any(o.get("name") == "Export requirements" for o in (main_new.get("objects") or [])),
                        main_has_audit=any(o.get("name") == "Audit branch requirement" for o in (main_new.get("objects") or [])),
                        branch_b_has_audit=any(o.get("name") == "Audit branch requirement" for o in (b_new.get("objects") or [])),
                        main_revision=((main_new.get("project") or {}).get("model_revision")),
                        branch_b_revision=((b_new.get("project") or {}).get("model_revision")),
                    )

                record("tool_calls", observed=observed)

        result["authenticated_email"] = email
        result["web_origin_configured"] = "http://localhost:3000"
        (OUT / "b02_workflow.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        model_server.shutdown()
        model_server.server_close()


if __name__ == "__main__":
    asyncio.run(main())
