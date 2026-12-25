"""B03 cross-surface probe: real backend, HTTP, OAuth, MCP SDK, multi-account.

Covers HTTP/MCP parity, idempotent receipts, branch responsibility, reviewer
tasks, independent review and approval invalidation, member/connection
revocation, direct confirmation, and non-linear input failures.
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
import sqlite3
import sys
import threading
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03" / "cross_surface"


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _db_counts(db_path: Path) -> dict[str, int]:
    connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {
            table: int(connection.execute(f"select count(*) from {table}").fetchone()[0])
            for table in ("operation_receipts", "audit_logs", "activity_events", "actors", "features", "requirement_commits")
        }
    finally:
        connection.close()


async def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = OUT / "b03_cross_surface.db"
    os.environ.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
            "ENV": "development",
            "PUBLIC_BASE_URL": base,
            "PUBLIC_WEB_URL": "http://127.0.0.1:3000",
            "OAUTH_API_RESOURCE": f"{base}/api",
            "OAUTH_MCP_RESOURCE": f"{base}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": "http://127.0.0.1:3000,http://localhost:3000",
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

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    evidence: dict = {"base": base, "checks": {}, "users": {}}

    def rec(name: str, **data):
        evidence["checks"][name] = data

    async def register_user(client, role: str) -> tuple[dict, str, int]:
        email = f"b03-{role}-{secrets.token_hex(4)}@example.test"
        password = "b03-team-password"
        reg = await client.post("/api/auth/register", json={"email": email, "password": password})
        assert reg.status_code == 200, reg.text
        user_id = int(reg.json()["id"])
        logged = await client.post("/api/auth/login", json={"email": email, "password": password})
        assert logged.status_code == 200, logged.text
        evidence["users"][role] = {"email": email, "user_id": user_id}
        return {"email": email, "password": password, "user_id": user_id, "client": client, "role": role}, email, user_id

    class Actor:
        def __init__(self, user: dict, token: str, mcp):
            self.user = user
            self.token = token
            self.mcp = mcp
            self.client = user["client"]

        async def call(self, tool: str, arguments: dict | None = None) -> dict:
            try:
                reply = await self.mcp.call_tool(tool, arguments or {})
                payload = reply.structured_content or {}
                content_texts = []
                if not payload:
                    for content in reply.content:
                        text = getattr(content, "text", None)
                        if text:
                            content_texts.append(text)
                            try:
                                payload = json.loads(text)
                            except json.JSONDecodeError:
                                payload = {"text": text}
                            break
                return {
                    "ok": not bool(reply.is_error) and bool(payload.get("ok", False)),
                    "is_error": bool(reply.is_error),
                    "error": payload.get("error"),
                    "body": payload,
                    "content_texts": content_texts,
                }
            except Exception as error:
                return {"ok": False, "is_error": True, "exception": repr(error), "body": {}}

    try:
        async with AsyncExitStack() as stack:
            clients = {}
            users = {}
            for role in ("owner", "admin", "editor_a", "editor_b", "reviewer", "reviewer_b", "viewer"):
                client = await stack.enter_async_context(httpx.AsyncClient(base_url=base, trust_env=False, timeout=40.0))
                user, email, user_id = await register_user(client, role)
                users[role] = user
                clients[role] = client
            owner = users["owner"]

            # One DCR client is enough for all test tokens; OAuth consent is per account/session.
            scopes = [
                "projects:read", "projects:manage", "requirements:read", "requirements:write",
                "generation:invoke", "collaboration:read", "collaboration:write",
                "versions:read", "versions:write", "knowledge:read", "knowledge:write",
                "diagnostics:read", "diagnostics:write", "exports:read", "project.create",
                "capabilities:invoke",
            ]
            redirect_uri = "http://127.0.0.1:8765/b03-callback"
            oauth = await clients["owner"].post(
                "/oauth/register",
                json={"client_name": "B03 cross-surface probe", "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none", "scope": " ".join(scopes)},
            )
            assert oauth.status_code == 201, oauth.text
            client_id = oauth.json()["client_id"]
            tokens: dict[str, dict] = {}
            for role, user in users.items():
                verifier, challenge = _pkce()
                params = {
                    "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
                    "scope": " ".join(scopes), "state": f"b03-{role}", "code_challenge": challenge,
                    "code_challenge_method": "S256", "resource": f"{base}/mcp",
                }
                decision = await user["client"].post(
                    "/api/oauth/authorization-decision",
                    json={**params, "decision": "approve", "grantedScopes": scopes, "projectAccessMode": "all", "projectIds": []},
                )
                assert decision.status_code == 200, decision.text
                code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
                exchange = await user["client"].post(
                    "/oauth/token",
                    data={"grant_type": "authorization_code", "client_id": client_id, "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{base}/mcp"},
                )
                assert exchange.status_code == 200, exchange.text
                token_data = exchange.json()
                tokens[role] = {"access": token_data["access_token"], "connection_id": decision.json().get("connectionId")}
            actors = {}
            for role, token in tokens.items():
                http = await stack.enter_async_context(
                    httpx2.AsyncClient(headers={"Authorization": f"Bearer {token['access']}"}, timeout=60.0, trust_env=False)
                )
                mcp = await stack.enter_async_context(Client(streamable_http_client(f"{base}/mcp", http_client=http)))
                actors[role] = Actor(users[role], token["access"], mcp)

            # Baseline: non-linear inline tools with no project.
            inline_before = await actors["owner"].call("list_projects")
            compared = await actors["owner"].call(
                "inline_semantic_compare",
                {"left": {"actors": [{"logical_uuid": "a1", "name": "A"}]}, "right": {"actors": [{"logical_uuid": "a1", "name": "B"}]}},
            )
            exported = await actors["owner"].call("inline_export_json", {"payload": {"actors": [{"name": "A"}]}})
            missing = await actors["owner"].call("inline_semantic_compare", {"left": {"actors": []}})
            inline_after = await actors["owner"].call("list_projects")
            rec(
                "b03_07_inline_before_project",
                projects_before=len((inline_before["body"].get("items") or [])),
                compare_ok=compared["ok"],
                compare_equal=((compared["body"].get("result") or {}).get("equal")),
                export_ok=exported["ok"],
                export_hash=exported["body"].get("input_hash"),
                missing_input_ok=missing["ok"],
                missing_input_error=missing.get("error") or missing.get("exception"),
                projects_after=len((inline_after["body"].get("items") or [])),
            )

            created = await actors["owner"].call(
                "create_project",
                {"name": "B03 Cross Surface", "initial_intent": "Verify Web/Agent cross-surface workflows", "description": "isolated B03 probe", "idempotency_key": "b03-create-project"},
            )
            project_ref = created["body"].get("project_ref")
            editable = created["body"].get("branch_ref")
            rec("create_project", ok=created["ok"], project_ref=project_ref, editable_branch=editable, error=created.get("error"))

            branches = await actors["owner"].call("list_branches", {"project_ref": project_ref})
            branch_items = branches["body"].get("items") or []
            main_ref = next((item["branch_ref"] for item in branch_items if item.get("name") == "main"), None)
            rec("branches_initial", items=[{"name": i.get("name"), "ref": i.get("branch_ref"), "protected": i.get("is_protected")} for i in branch_items], main_ref=main_ref)

            # Add the team.
            member_roles = {"admin": "admin", "editor_a": "editor", "editor_b": "editor", "reviewer": "reviewer", "reviewer_b": "reviewer", "viewer": "viewer"}
            added = {}
            for role, project_role in member_roles.items():
                response = await clients["owner"].post(
                    f"/api/projects/{project_ref}/members", json={"email": users[role]["email"], "role": project_role}
                )
                added[role] = response.status_code
            rec("members_added", statuses=added)

            # HTTP/MCP parity + idempotent replay.
            parity_actor = await actors["owner"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": editable,
                    "operations": [{"op": "create", "kind": "actor", "client_ref": "parity-actor", "fields": {"name": "Parity Actor", "description": "MCP write"}}],
                    "expected_model_revision": 1, "idempotency_key": "b03-parity-mcp-actor",
                },
            )
            owner_hydrate = await clients["owner"].get(f"/api/projects/{project_ref}/hydrate", params={"branch": editable})
            mcp_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            mcp_objects = mcp_ws["body"].get("objects") or []
            rec(
                "b03_02_http_mcp_parity",
                mcp_write_ok=parity_actor["ok"],
                http_status=owner_hydrate.status_code,
                http_has_actor="Parity Actor" in owner_hydrate.text,
                mcp_has_actor=any(obj.get("name") == "Parity Actor" for obj in mcp_objects),
                revision_http=(owner_hydrate.json() or {}).get("modelRevision"),
                revision_mcp=((mcp_ws["body"].get("project") or {}).get("model_revision")),
            )
            revision = int(((owner_hydrate.json() or {}).get("modelRevision")) or 0)
            http_write = await clients["owner"].post(
                f"/api/projects/{project_ref}/actors", params={"branch": editable},
                json={"name": "HTTP Actor", "description": "HTTP write"}, headers={"X-Model-Revision": str(revision)},
            )
            ws_after_http = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            rec(
                "b03_02_http_write_mcp_read",
                http_status=http_write.status_code,
                mcp_has_http_actor=any(obj.get("name") == "HTTP Actor" for obj in (ws_after_http["body"].get("objects") or [])),
                revision_after_http=((ws_after_http["body"].get("project") or {}).get("model_revision")),
            )

            # Idempotency replay with DB counts.
            before_replay = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            replay = await actors["owner"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": editable,
                    "operations": [{"op": "create", "kind": "feature", "client_ref": "idem-feature", "fields": {"name": "Idempotent Feature", "description": "same key"}}],
                    "expected_model_revision": (before_replay["body"].get("project") or {}).get("model_revision"),
                    "idempotency_key": "b03-idempotent-feature",
                },
            )
            after_first = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            db_after_first = _db_counts(db_path)
            replay2 = await actors["owner"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": editable,
                    "operations": [{"op": "create", "kind": "feature", "client_ref": "idem-feature", "fields": {"name": "Idempotent Feature", "description": "same key"}}],
                    "expected_model_revision": (before_replay["body"].get("project") or {}).get("model_revision"),
                    "idempotency_key": "b03-idempotent-feature",
                },
            )
            after_replay = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            db_after_replay = _db_counts(db_path)
            rec(
                "b03_02_idempotent_replay",
                first_ok=replay["ok"],
                replay_ok=replay2["ok"],
                replayed=bool(replay2["body"].get("replayed")),
                # A replay must not add another object or advance the workspace revision.
                revision_before_first=(before_replay["body"].get("project") or {}).get("model_revision"),
                revision_after_first=(after_first["body"].get("project") or {}).get("model_revision"),
                revision_after_replay=(after_replay["body"].get("project") or {}).get("model_revision"),
                object_count_before_first=len(before_replay["body"].get("objects") or []),
                object_count_after_first=len(after_first["body"].get("objects") or []),
                object_count_after_replay=len(after_replay["body"].get("objects") or []),
                db_counts_after_first=db_after_first,
                db_counts_after_replay=db_after_replay,
            )

            # Direct confirmation of one real object without any commit/merge.
            parity_actor_id = (((parity_actor["body"].get("refs") or {}).get("parity-actor") or {}).get("id"))
            commit_count_before_confirm = _db_counts(db_path)["requirement_commits"]
            confirm_revision = ((after_replay["body"].get("project") or {}).get("model_revision"))
            confirmed = await actors["owner"].call(
                "update_node_status",
                {
                    "project_ref": project_ref, "branch_ref": editable, "node_kind": "actor",
                    "node_id": parity_actor_id, "confirmation_status": "confirmed",
                    "expected_model_revision": confirm_revision, "idempotency_key": "b03-direct-confirm",
                },
            )
            confirmed_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": editable, "include_objects": True})
            confirmed_actor = next((obj for obj in (confirmed_ws["body"].get("objects") or []) if obj.get("logical_uuid") == ((parity_actor["body"].get("refs") or {}).get("parity-actor") or {}).get("logical_uuid")), None)
            rec(
                "b03_07_direct_confirm_only",
                tool_ok=confirmed["ok"], tool_is_error=confirmed.get("is_error"), tool_error=confirmed.get("error"),
                tool_exception=confirmed.get("exception"), tool_content=confirmed.get("content_texts"),
                actor_status=(confirmed_actor or {}).get("confirmation_status"),
                commit_count_before=commit_count_before_confirm,
                commit_count_after=_db_counts(db_path)["requirement_commits"],
            )

            # Existing workspace can create a flow directly without completing other stages.
            idem_feature_id = (((replay["body"].get("refs") or {}).get("idem-feature") or {}).get("id"))
            flow_revision = ((confirmed_ws["body"].get("project") or {}).get("model_revision"))
            flow = await actors["owner"].call(
                "write_flow",
                {
                    "operation": "create", "project_ref": project_ref, "branch_ref": editable,
                    "fields": {"name": "B03 Direct Flow", "description": "created without a stage gate", "feature_ids": [idem_feature_id]},
                    "expected_model_revision": flow_revision, "idempotency_key": "b03-direct-flow",
                },
            )
            rec("b03_07_direct_flow_in_existing_workspace", ok=flow["ok"], error=flow.get("error"))

            # Branch responsibilities and role boundaries.
            branch_a = await actors["owner"].call(
                "create_branch", {"project_ref": project_ref, "name": "editor-a-branch", "source_branch_public_id": editable, "idempotency_key": "b03-branch-a"}
            )
            branch_b = await actors["owner"].call(
                "create_branch", {"project_ref": project_ref, "name": "editor-b-branch", "source_branch_public_id": editable, "idempotency_key": "b03-branch-b"}
            )
            branch_a_ref = branch_a["body"].get("branch_ref")
            branch_b_ref = branch_b["body"].get("branch_ref")
            transfer_a = await actors["owner"].call(
                "transfer_branch_responsibility", {"project_ref": project_ref, "branch_ref": branch_a_ref, "responsible_user_id": users["editor_a"]["user_id"], "idempotency_key": "b03-transfer-a"}
            )
            transfer_b = await actors["owner"].call(
                "transfer_branch_responsibility", {"project_ref": project_ref, "branch_ref": branch_b_ref, "responsible_user_id": users["editor_b"]["user_id"], "idempotency_key": "b03-transfer-b"}
            )
            ea_ws = await actors["editor_a"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_a_ref})
            ea_rev = ((ea_ws["body"].get("project") or {}).get("model_revision"))
            ea_write = await actors["editor_a"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": branch_a_ref,
                    "operations": [{"op": "create", "kind": "actor", "client_ref": "ea-actor", "fields": {"name": "Editor A Actor", "description": "owned branch"}}],
                    "expected_model_revision": ea_rev, "idempotency_key": "b03-editor-a-write",
                },
            )
            cross = await actors["editor_a"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": branch_b_ref,
                    "operations": [{"op": "create", "kind": "actor", "client_ref": "ea-cross", "fields": {"name": "Forbidden Cross Actor", "description": "must be denied"}}],
                    "expected_model_revision": 1, "idempotency_key": "b03-editor-a-cross",
                },
            )
            reviewer_write = await actors["reviewer"].call(
                "apply_changes",
                {
                    "project_ref": project_ref, "branch_ref": branch_a_ref,
                    "operations": [{"op": "create", "kind": "actor", "client_ref": "rev-actor", "fields": {"name": "Forbidden Reviewer Actor", "description": "reviewer not editor"}}],
                    "expected_model_revision": ea_rev + 1, "idempotency_key": "b03-reviewer-write",
                },
            )
            viewer_read = await actors["viewer"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_a_ref})
            rec(
                "b03_04_branch_and_role_boundaries",
                branch_a=branch_a_ref, branch_b=branch_b_ref, transfer_a=transfer_a["ok"], transfer_b=transfer_b["ok"],
                editor_a_owns_branch=ea_write["ok"], editor_a_cross_branch_denied=not cross["ok"], editor_a_cross_status=(cross.get("error") or {}).get("status"),
                reviewer_write_denied=not reviewer_write["ok"], reviewer_write_status=(reviewer_write.get("error") or {}).get("status"),
                viewer_read_ok=viewer_read["ok"],
            )

            # Reviewer can decide an assigned task but cannot become an editor.
            ea_objects_after = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_a_ref, "include_objects": True})
            task_actor_id = (((ea_write["body"].get("refs") or {}).get("ea-actor") or {}).get("id"))
            task_revision = ((ea_objects_after["body"].get("project") or {}).get("model_revision"))
            task_created = await actors["owner"].call(
                "create_confirmation_task",
                {"project_ref": project_ref, "branch_ref": branch_a_ref, "node_kind": "actor", "node_id": task_actor_id, "assigned_to_user_id": users["reviewer"]["user_id"], "title": "B03 reviewer task", "expected_model_revision": task_revision, "idempotency_key": "b03-reviewer-task"},
            )
            task_ref = task_created["body"].get("task_ref")
            task_ws_after = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_a_ref})
            task_decide_revision = ((task_ws_after["body"].get("project") or {}).get("model_revision")) or task_revision
            decided = await actors["reviewer"].call(
                "decide_task",
                {"project_ref": project_ref, "task_ref": task_ref, "decision": "approve", "expected_model_revision": task_decide_revision, "idempotency_key": "b03-reviewer-task-decide"},
            ) if task_ref else {"ok": False, "error": "no_task_ref", "body": {}}
            rec(
                "b03_04_reviewer_task",
                owner_task_ok=task_created["ok"], task_error=task_created.get("error"), task_ref=task_ref,
                reviewer_decision_ok=decided["ok"], reviewer_decision_error=decided.get("error"),
                task_status=((decided["body"].get("task") or {}).get("status")),
            )

            # Independent review setup and merge.
            policy = await actors["owner"].call("update_merge_policy", {"project_ref": project_ref, "policy": "independent_review", "expected_policy_revision": 1, "idempotency_key": "b03-policy-independent"})
            review_branch = await actors["owner"].call(
                "create_branch", {"project_ref": project_ref, "name": "independent-review", "source_branch_public_id": editable, "idempotency_key": "b03-review-branch"}
            )
            rb_ref = review_branch["body"].get("branch_ref")
            rb_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": rb_ref})
            rb_rev = ((rb_ws["body"].get("project") or {}).get("model_revision"))
            rb_commit = await actors["owner"].call(
                "apply_and_commit",
                {
                    "project_ref": project_ref, "branch_ref": rb_ref,
                    "operations": [{"op": "create", "kind": "feature", "client_ref": "independent-feature", "fields": {"name": "Independent Feature", "description": "reviewed merge"}}],
                    "message": "B03 independent review feature", "expected_model_revision": rb_rev,
                    "expected_head_commit_public_id": (rb_ws["body"].get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None,
                    "idempotency_key": "b03-review-commit",
                },
            )
            mr = await actors["owner"].call(
                "create_merge_request",
                {"project_ref": project_ref, "title": "B03 independent review MR", "source_branch_public_id": rb_ref, "target_branch_public_id": main_ref, "idempotency_key": "b03-review-mr"},
            )
            mr_ref = mr["body"].get("mr_ref")
            author_review = await actors["owner"].call("review_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "decision": "approved"})
            reviewer_review = await actors["reviewer"].call("review_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "decision": "approved", "comment": "B03 real reviewer approval"})
            preview = await actors["owner"].call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "view": "preview"})
            prev = preview["body"].get("result") or {}
            merge_payload = {
                "resolutions": [], "merge_base_public_id": prev.get("merge_base_public_id"), "source_head_public_id": prev.get("source_head_public_id"),
                "target_head_public_id": prev.get("target_head_public_id"), "target_model_revision": prev.get("target_model_revision"),
                "policy_revision": prev.get("policy_revision"),
            }
            merged = await actors["owner"].call("merge_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "payload": merge_payload, "idempotency_key": "b03-review-merge"})
            rec(
                "b03_04_independent_review",
                policy_ok=policy["ok"], policy=(policy["body"].get("result") or policy["body"]).get("policy"),
                author_review_denied=not author_review["ok"], author_review_error=author_review.get("error"),
                reviewer_review_ok=reviewer_review["ok"], reviewer_review_error=reviewer_review.get("error"),
                merge_ok=merged["ok"], merge_error=merged.get("error"),
                merge_status=((merged["body"].get("merge") or {}).get("status") or (merged["body"].get("merge_request") or {}).get("status")),
                review_role=(reviewer_review["body"].get("merge_request") or {}).get("decision"),
            )

            # Target advancement invalidates an earlier approval on another MR.
            mr2_branch = await actors["owner"].call("create_branch", {"project_ref": project_ref, "name": "approval-b", "source_branch_public_id": editable, "idempotency_key": "b03-approval-b-branch"})
            mr2_ref = mr2_branch["body"].get("branch_ref")
            mr3_branch = await actors["owner"].call("create_branch", {"project_ref": project_ref, "name": "approval-c", "source_branch_public_id": editable, "idempotency_key": "b03-approval-c-branch"})
            mr3_ref = mr3_branch["body"].get("branch_ref")
            mr2_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": mr2_ref})
            mr2_rev = ((mr2_ws["body"].get("project") or {}).get("model_revision"))
            await actors["owner"].call("apply_and_commit", {"project_ref": project_ref, "branch_ref": mr2_ref, "operations": [{"op": "create", "kind": "feature", "client_ref": "b-feature", "fields": {"name": "Approval B Feature", "description": "will be made stale"}}], "message": "B03 approval B", "expected_model_revision": mr2_rev, "expected_head_commit_public_id": (mr2_ws["body"].get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None, "idempotency_key": "b03-approval-b-commit"})
            mr3_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": mr3_ref})
            mr3_rev = ((mr3_ws["body"].get("project") or {}).get("model_revision"))
            await actors["owner"].call("apply_and_commit", {"project_ref": project_ref, "branch_ref": mr3_ref, "operations": [{"op": "create", "kind": "feature", "client_ref": "c-feature", "fields": {"name": "Approval C Feature", "description": "advances target"}}], "message": "B03 approval C", "expected_model_revision": mr3_rev, "expected_head_commit_public_id": (mr3_ws["body"].get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None, "idempotency_key": "b03-approval-c-commit"})
            mr_b = await actors["owner"].call("create_merge_request", {"project_ref": project_ref, "title": "B03 approval B", "source_branch_public_id": mr2_ref, "target_branch_public_id": main_ref, "idempotency_key": "b03-approval-b-mr"})
            mr_c = await actors["owner"].call("create_merge_request", {"project_ref": project_ref, "title": "B03 approval C", "source_branch_public_id": mr3_ref, "target_branch_public_id": main_ref, "idempotency_key": "b03-approval-c-mr"})
            mr_b_ref = mr_b["body"].get("mr_ref")
            mr_c_ref = mr_c["body"].get("mr_ref")
            approve_b = await actors["reviewer"].call("review_merge_request", {"project_ref": project_ref, "mr_ref": mr_b_ref, "decision": "approved"})
            approve_c = await actors["reviewer"].call("review_merge_request", {"project_ref": project_ref, "mr_ref": mr_c_ref, "decision": "approved"})
            preview_c = await actors["owner"].call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_c_ref, "view": "preview"})
            pc = preview_c["body"].get("result") or {}
            merged_c = await actors["owner"].call("merge_merge_request", {"project_ref": project_ref, "mr_ref": mr_c_ref, "payload": {"resolutions": [], "merge_base_public_id": pc.get("merge_base_public_id"), "source_head_public_id": pc.get("source_head_public_id"), "target_head_public_id": pc.get("target_head_public_id"), "target_model_revision": pc.get("target_model_revision"), "policy_revision": pc.get("policy_revision")}, "idempotency_key": "b03-approval-c-merge"})
            detail_b = await actors["owner"].call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_b_ref})
            rec(
                "b03_04_approval_invalidation",
                approve_b_ok=approve_b["ok"], approve_c_ok=approve_c["ok"], merge_c_ok=merged_c["ok"],
                mr_b_detail_ok=detail_b["ok"], mr_b_status=((detail_b["body"].get("merge_request") or {}).get("status")),
                mr_b_reviews=((detail_b["body"].get("merge_request") or {}).get("reviews")),
            )

            # A reviewer's role change invalidates an approval obtained earlier.
            member_list = await actors["owner"].call("list_project_members", {"project_ref": project_ref})
            reviewer_member = next(
                (m for m in (member_list["body"].get("items") or []) if m.get("user_id") == users["reviewer"]["user_id"]),
                None,
            )
            branch_d = await actors["owner"].call("create_branch", {"project_ref": project_ref, "name": "approval-role", "source_branch_public_id": editable, "idempotency_key": "b03-approval-role-branch"})
            branch_d_ref = branch_d["body"].get("branch_ref")
            branch_d_ws = await actors["owner"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_d_ref})
            branch_d_rev = ((branch_d_ws["body"].get("project") or {}).get("model_revision"))
            await actors["owner"].call("apply_and_commit", {"project_ref": project_ref, "branch_ref": branch_d_ref, "operations": [{"op": "create", "kind": "feature", "client_ref": "role-feature", "fields": {"name": "Role Change Feature", "description": "approval becomes stale"}}], "message": "B03 role approval feature", "expected_model_revision": branch_d_rev, "expected_head_commit_public_id": (branch_d_ws["body"].get("project") or {}).get("head_commit_ref", "").split(":", 1)[-1] or None, "idempotency_key": "b03-approval-role-commit"})
            mr_d = await actors["owner"].call("create_merge_request", {"project_ref": project_ref, "title": "B03 role-change approval", "source_branch_public_id": branch_d_ref, "target_branch_public_id": main_ref, "idempotency_key": "b03-approval-role-mr"})
            mr_d_ref = mr_d["body"].get("mr_ref")
            review_d = await actors["reviewer"].call("review_merge_request", {"project_ref": project_ref, "mr_ref": mr_d_ref, "decision": "approved"})
            downgraded = await actors["owner"].call("update_project_member", {"project_ref": project_ref, "member_id": (reviewer_member or {}).get("member_id"), "role": "viewer", "status": "active", "idempotency_key": "b03-downgrade-reviewer"})
            detail_d = await actors["owner"].call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_d_ref, "view": "preview"})
            preview_d = detail_d["body"].get("result") or {}
            merge_d = await actors["owner"].call("merge_merge_request", {"project_ref": project_ref, "mr_ref": mr_d_ref, "payload": {"resolutions": [], "merge_base_public_id": preview_d.get("merge_base_public_id"), "source_head_public_id": preview_d.get("source_head_public_id"), "target_head_public_id": preview_d.get("target_head_public_id"), "target_model_revision": preview_d.get("target_model_revision"), "policy_revision": preview_d.get("policy_revision")}, "idempotency_key": "b03-approval-role-merge"})
            rec(
                "b03_04_reviewer_role_invalidation",
                reviewer_member_found=bool(reviewer_member), review_ok=review_d["ok"],
                downgrade_ok=downgraded["ok"], merge_attempt_ok=merge_d["ok"], merge_attempt_error=merge_d.get("error"),
                merge_attempt_is_error=merge_d.get("is_error"), merge_attempt_exception=merge_d.get("exception"),
                merge_attempt_content=merge_d.get("content_texts"),
                detail_allows_merge=(detail_d["body"].get("result") or {}).get("can_merge"),
                detail_reasons=(detail_d["body"].get("result") or {}).get("cannot_merge_reasons") or (detail_d["body"].get("result") or {}).get("blocking_reasons"),
            )

            # After merges, traces and the earlier assigned task/audit/history remain queryable.
            post_tasks = await actors["owner"].call("list_tasks", {"project_ref": project_ref, "limit": 50})
            post_task = await actors["owner"].call("get_task", {"project_ref": project_ref, "task_ref": task_ref}) if task_ref else {"ok": False, "body": {}}
            post_audit = await actors["owner"].call("list_project_audit_logs", {"project_ref": project_ref, "limit": 100})
            post_history = await actors["owner"].call("list_history", {"project_ref": project_ref, "branch_ref": main_ref, "limit": 50})
            post_candidates = await actors["owner"].call("list_candidates", {"project_ref": project_ref, "limit": 50})
            audit_items = post_audit["body"].get("items") or []
            history_items = post_history["body"].get("items") or post_history["body"].get("commits") or []
            rec(
                "b03_04_post_merge_traceability",
                tasks_ok=post_tasks["ok"], task_found=post_task["ok"],
                tasks_count=len(post_tasks["body"].get("items") or []), task_ref=task_ref,
                task_status=(post_task["body"].get("task") or {}).get("status"),
                audit_ok=post_audit["ok"], audit_count=len(audit_items),
                audit_actions=sorted({item.get("action_type") or item.get("actionType") for item in audit_items if item})[:30],
                history_ok=post_history["ok"], history_count=len(history_items),
                candidate_query_ok=post_candidates["ok"],
            )

            # Remove an editor member: existing connection and old replay must no longer succeed.
            editor_b_before = await actors["editor_b"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_b_ref})
            eb_rev = ((editor_b_before["body"].get("project") or {}).get("model_revision")) or 1
            eb_write_payload = {
                "project_ref": project_ref, "branch_ref": branch_b_ref,
                "operations": [{"op": "create", "kind": "actor", "client_ref": "eb-actor", "fields": {"name": "Editor B Actor", "description": "before removal"}}],
                "expected_model_revision": eb_rev, "idempotency_key": "b03-editor-b-write",
            }
            eb_write = await actors["editor_b"].call("apply_changes", eb_write_payload)
            members = await actors["owner"].call("list_project_members", {"project_ref": project_ref})
            member_items = members["body"].get("items") or []
            eb_member = next((m for m in member_items if m.get("email") == users["editor_b"]["email"]), None)
            eb_member_id = (eb_member or {}).get("member_id") or (eb_member or {}).get("memberId")
            removed = await clients["owner"].delete(f"/api/projects/{project_ref}/members/{eb_member_id}") if eb_member_id else None
            editor_b_after = await actors["editor_b"].call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_b_ref})
            editor_b_replay = await actors["editor_b"].call("apply_changes", eb_write_payload)
            rec(
                "b03_04_member_removal",
                before_ok=editor_b_before["ok"], before_write_ok=eb_write["ok"], member_found=bool(eb_member), remove_status=(removed.status_code if removed else None),
                after_ok=editor_b_after["ok"], after_error=editor_b_after.get("error"),
                old_receipt_replay_after_removal_ok=editor_b_replay["ok"], old_receipt_replay_error=editor_b_replay.get("error"),
            )

            # Revoke the viewer OAuth connection; old token must no longer authenticate.
            viewer_connections = await clients["viewer"].get("/api/oauth/connections")
            conns = (viewer_connections.json() or {}).get("connections") or []
            viewer_conn = next(
                (c for c in conns if (c.get("clientId") or c.get("client_id")) == client_id),
                None,
            )
            revoke = await clients["viewer"].delete(f"/api/oauth/connections/{viewer_conn['id']}") if viewer_conn else None
            viewer_after = await actors["viewer"].call("get_connection_context")
            rec(
                "b03_04_oauth_revocation",
                token_issued=bool(tokens["viewer"]["access"]), connection_found=bool(viewer_conn),
                revoke_status=(revoke.status_code if revoke else None), after_revoke_ok=viewer_after["ok"], after_revoke_error=viewer_after.get("error") or viewer_after.get("exception"),
            )

            (OUT / "b03_cross_surface.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(evidence, ensure_ascii=False, indent=2))
    finally:
        (OUT / "b03_cross_surface.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
