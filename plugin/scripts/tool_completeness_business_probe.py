"""Isolated OAuth/MCP business verification for Requirement Space tool completeness."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import ALL_SCOPES, MCPCaller, register_oauth_client, wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
RUN_STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
OUT = WORKSPACE / "plugin" / "verification" / "tool_completeness" / "runs" / f"business-{RUN_STAMP}-{secrets.token_hex(3)}"
CATALOG = WORKSPACE / "plugin" / "requirement-space" / "skills" / "requirement-space" / "references" / "tool-catalog.json"
BASE = "http://127.0.0.1:18701"
EMAIL = "tool-business@example.test"
PASSWORD = "tool-business-password"
TABLES = (
    "branch_workspaces", "scenario_acceptance_criteria", "scenarios", "actors", "features",
    "requirement_commits", "audit_logs", "activity_events", "operation_receipts",
)


def issue_token(api: httpx.Client, base: str, client_id: str, redirect_uri: str, scopes: list[str], access_mode: str, project_ids: list[str]) -> dict:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": " ".join(scopes), "state": "tool-completeness",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": f"{base}/mcp",
    }
    decision = api.post("/api/oauth/authorization-decision", json={
        **params, "decision": "approve", "grantedScopes": scopes,
        "projectAccessMode": access_mode, "projectIds": project_ids,
    })
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
    exchange = api.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{base}/mcp",
    })
    assert exchange.status_code == 200, exchange.text
    body = exchange.json()
    return {"access": body["access_token"], "client_id": client_id, "refresh": body.get("refresh_token"), "body_keys": sorted(body)}


def assert_expectations(evidence: dict) -> None:
    assert evidence["discovery"]["count"] == 156
    catalog_names = sorted(item["name"] for item in json.loads(CATALOG.read_text(encoding="utf-8-sig"))["tools"])
    assert evidence["discovery"]["names"] == catalog_names, "business discovery names differ from formal catalog"
    checks = evidence["checks"]
    context = checks["account_connection_context"]
    assert context["ok"] is True
    assert (context["body"] or {}).get("project_access_mode") == "all"
    assert len((context["body"] or {}).get("scopes") or []) == 16
    pagination = checks["project_list_pagination"]
    assert pagination["page_count"] == 3
    assert pagination["unique_count"] == 3
    assert pagination["has_all_created"] is True
    assert [len(page["body"].get("items") or []) for page in pagination["pages"]] == [1, 1, 1]
    scope = checks["project_scope_restriction"]
    assert scope["context_ok"] is True
    assert scope["context_body"].get("project_access_mode") == "selected"
    assert scope["only_selected_project"] is True
    assert scope["selected_project_read_ok"] is True
    assert scope["other_project_read_ok"] is False
    assert scope["other_project_error"]["code"] == "project_not_authorized"
    assert scope["other_project_error"]["status"] == 403
    revocation = checks["oauth_revocation"]
    assert revocation["connection_found"] is True
    assert revocation["revoke_status"] == 200
    assert revocation["after_revoke_ok"] is False
    assert revocation.get("after_revoke_http_status") == 401, revocation.get("after_revoke_http_status")
    revoke_error = str(revocation.get("after_revoke_error") or "").lower()
    assert "timeout" not in revoke_error and "timed out" not in revoke_error, "revocation failure was a timeout"
    assert "connection" not in revoke_error and "connecterror" not in revoke_error, "revocation failure was a connection break"
    assert "unknown" not in revoke_error, "revocation failure was an unknown exception"
    assert "mcperror" in revoke_error or "server returned an error response" in revoke_error, "revocation failure must be an explicit MCP error"
    flow = checks["requirement_business_flow"]
    assert flow["before_read_ok"] is True
    assert flow.get("before_model_revision") is not None
    assert flow["before_model_revision"] == 1, flow["before_model_revision"]
    assert flow["after_edit_ok"] is True
    assert flow["after_edit_contains"] == {"student": True, "feature": True, "scenario": True}
    assert flow["after_edit_revision"] == 5, flow["after_edit_revision"]
    assert flow["after_edit_revision"] > flow["before_model_revision"], "edit did not change model revision"
    assert flow.get("revision_delta") == 4, flow.get("revision_delta")
    assert flow["after_edit_revision"] - flow["before_model_revision"] == flow["revision_delta"], "revision delta mismatch"
    assert flow["confirm_ok"] is True
    assert flow["confirmed_actor_status"] == "confirmed"
    assert flow["commit_ok"] is True
    assert flow["mr_ok"] is True
    assert flow["merge_ok"] is True
    assert flow["merge_body"]["merge"]["status"] == "merged"
    assert flow["main_read_ok"] is True
    assert flow["main_objects"] == 4
    assert flow["main_has"] == {"student": True, "feature": True, "scenario": True}
    assert evidence["db_counts"] == {
        "branch_workspaces": 6, "scenario_acceptance_criteria": 2, "scenarios": 2, "actors": 2, "features": 2,
        "requirement_commits": 5, "audit_logs": 13, "activity_events": 14, "operation_receipts": 11,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=False)
    (OUT / "knowledge").mkdir()
    db_path = OUT / f"tool_completeness_business_{secrets.token_hex(4)}.db"
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
        "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
        "ENV": "development", "PUBLIC_BASE_URL": BASE, "PUBLIC_WEB_URL": "http://localhost:3000",
        "OAUTH_API_RESOURCE": f"{BASE}/api", "OAUTH_MCP_RESOURCE": f"{BASE}/mcp",
        "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
        "LLM_LOCALE_VALIDATION_MODE": "enforce", "NO_PROXY": "127.0.0.1,localhost",
        "ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
    })
    log = (OUT / "backend.log").open("w", encoding="utf-8")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "18701", "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    evidence: dict = {"base": BASE, "database": str(db_path), "checks": {}}
    callers: list[MCPCaller] = []
    try:
        wait_http(f"{BASE}/api/health")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=40.0) as api:
            reg = api.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
            assert reg.status_code == 200, reg.text
            login = api.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
            assert login.status_code == 200, login.text
            redirect_uri = f"{BASE}/oauth/callback"
            client_all = register_oauth_client(api, redirect_uri)
            token_all = issue_token(api, BASE, client_all, redirect_uri, ALL_SCOPES, "all", [])
            owner = MCPCaller(BASE, token_all["access"])
            callers.append(owner)
            tools = owner.list_tools()
            evidence["discovery"] = {"count": len(tools), "names": sorted(t["name"] for t in tools)}

            context = owner.call("get_connection_context")
            evidence["checks"]["account_connection_context"] = {"ok": context["ok"], "body": context["body"]}

            projects = []
            for index in range(3):
                created = owner.call("create_project", {
                    "name": f"Tool Completeness Project {index + 1}",
                    "initial_intent": "isolated tool completeness business verification",
                    "description": "synthetic isolated project",
                    "idempotency_key": f"tool-project-{index}-{secrets.token_hex(4)}",
                })
                assert created["ok"], created
                body = created["body"]
                projects.append({"project_ref": body.get("project_ref"), "branch_ref": body.get("branch_ref"), "body": body})
            evidence["checks"]["projects_created"] = [
                {"project_ref": p["project_ref"], "branch_ref": p["branch_ref"]} for p in projects
            ]

            # Pagination across all three synthetic projects.
            pages = []
            cursor = None
            seen = []
            for _ in range(10):
                args = {"limit": 1}
                if cursor:
                    args["cursor"] = cursor
                page = owner.call("list_projects", args)
                pages.append({"ok": page["ok"], "body_keys": sorted((page["body"] or {}).keys()), "body": page["body"]})
                if not page["ok"]:
                    break
                items = page["body"].get("items") or []
                seen.extend(item.get("project_ref") for item in items)
                pagination = page["body"].get("pagination") or {}
                cursor = (pagination.get("next_cursor") or pagination.get("nextCursor")) if pagination.get("has_more", True) else None
                if not cursor or not items:
                    break
            evidence["checks"]["project_list_pagination"] = {
                "pages": pages,
                "seen_refs": seen,
                "unique_count": len(set(seen)),
                "has_all_created": all(p["project_ref"] in seen for p in projects),
                "page_count": len(pages),
            }

            # Selected-project scope: only P1 is visible; P2 must be denied by the real backend.
            project_a, project_b = projects[0], projects[1]
            client_selected = register_oauth_client(api, redirect_uri)
            token_selected = issue_token(api, BASE, client_selected, redirect_uri, ALL_SCOPES, "selected", [project_a["project_ref"]])
            selected = MCPCaller(BASE, token_selected["access"])
            callers.append(selected)
            selected_ctx = selected.call("get_connection_context")
            selected_projects = selected.call("list_projects", {"limit": 20})
            selected_items = selected_projects["body"].get("items") or [] if selected_projects["ok"] else []
            selected_b = selected.call("get_workspace_context", {"project_ref": project_b["project_ref"], "branch_ref": project_b["branch_ref"]})
            selected_a = selected.call("get_workspace_context", {"project_ref": project_a["project_ref"], "branch_ref": project_a["branch_ref"]})
            evidence["checks"]["project_scope_restriction"] = {
                "context_ok": selected_ctx["ok"], "context_body": selected_ctx["body"],
                "list_ok": selected_projects["ok"],
                "listed_refs": [item.get("project_ref") for item in selected_items],
                "only_selected_project": [item.get("project_ref") for item in selected_items] == [project_a["project_ref"]],
                "selected_project_read_ok": selected_a["ok"],
                "other_project_read_ok": selected_b["ok"],
                "other_project_error": selected_b.get("error") or selected_b.get("is_error"),
            }

            # Revoke that OAuth connection; the same access token must stop authenticating.
            connections = api.get("/api/oauth/connections").json().get("connections") or []
            target_connection = next((c for c in connections if (c.get("clientId") or c.get("client_id")) == client_selected), None)
            revoke = api.delete(f"/api/oauth/connections/{target_connection['id']}") if target_connection else None
            try:
                after_revoke = selected.call("list_projects", {"limit": 20})
            except Exception as error:
                after_revoke = {"ok": False, "error": repr(error), "exception": type(error).__name__}
            # Real HTTP evidence for revocation: the old bearer token must be rejected with 401.
            # Timeout / connection errors are not caught here on purpose; they must fail the probe.
            revoked_http = httpx.post(
                f"{BASE}/mcp/",
                headers={
                    "Authorization": f"Bearer {token_selected['access']}",
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                trust_env=False,
                timeout=15.0,
            )
            evidence["checks"]["oauth_revocation"] = {
                "connection_found": target_connection is not None,
                "revoke_status": revoke.status_code if revoke else None,
                "after_revoke_ok": after_revoke["ok"],
                "after_revoke_error": after_revoke.get("error") or after_revoke.get("is_error") or after_revoke.get("exception"),
                "after_revoke_http_status": revoked_http.status_code,
                "after_revoke_http_body": revoked_http.text[:1000],
            }
            selected.close()

            # Requirement read/edit/confirm/commit/merge in the isolated test database via real MCP tools.
            project_ref, branch_ref = project_a["project_ref"], project_a["branch_ref"]

            def hydrate() -> dict:
                return api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()

            def revision() -> int:
                return int(hydrate()["modelRevision"])

            def head() -> str | None:
                return hydrate().get("headCommitPublicId")

            def write(tool: str, fields: dict, operation: str = "create", object_ref: str | None = None) -> dict:
                args = {
                    "operation": operation, "project_ref": project_ref, "branch_ref": branch_ref,
                    "fields": fields, "expected_model_revision": revision(),
                    "idempotency_key": f"tool-business-{tool}-{secrets.token_hex(4)}",
                }
                if object_ref is not None:
                    args["object_ref"] = object_ref
                result = owner.call(tool, args)
                if not result["ok"]:
                    raise RuntimeError(f"{tool} failed: {result}")
                refs = result["body"].get("refs") or {}
                return refs.get("input") or {}

            before = owner.call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True})
            before_revision = revision()
            actor = write("write_actor", {"name": "Student", "description": "isolated tool completeness actor"})
            feature = write("write_feature", {
                "name": "Reserve pickup", "description": "isolated requirement",
                "actors": [{"kind": "actor", "logical_uuid": actor["logical_uuid"]}],
            })
            scenario = write("write_scenario", {
                "name": "Pickup timeout", "content": "Student reserves a pickup and does not collect in 24 hours.",
                "feature": {"kind": "feature", "logical_uuid": feature["logical_uuid"]},
                "actor": {"kind": "actor", "logical_uuid": actor["logical_uuid"]},
            })
            criterion = write("write_acceptance_criterion", {
                "content": "Given a reservation, When 24 hours elapse without pickup, Then the reservation is released",
                "scenario": {"kind": "scenario", "logical_uuid": scenario["logical_uuid"]},
            })
            after_edit = owner.call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True})
            body = after_edit["body"] or {}
            revision_after_edit = (body.get("project") or {}).get("model_revision") or revision()
            confirmed = owner.call("update_node_status", {
                "project_ref": project_ref, "branch_ref": branch_ref, "node_kind": "actor",
                "node_id": actor.get("id"), "confirmation_status": "confirmed",
                "expected_model_revision": revision_after_edit, "idempotency_key": f"tool-business-confirm-{secrets.token_hex(4)}",
            })
            after_confirm = owner.call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True})
            commit = owner.call("create_commit", {
                "project_ref": project_ref, "branch_ref": branch_ref, "message": "Tool completeness isolated commit",
                "expected_model_revision": revision(), "expected_head_commit_public_id": head(),
                "idempotency_key": f"tool-business-commit-{secrets.token_hex(4)}",
            })
            branches = owner.call("list_branches", {"project_ref": project_ref})
            branch_items = branches["body"].get("items") or [] if branches["ok"] else []
            main_ref = next((item.get("branch_ref") for item in branch_items if item.get("name") == "main"), None)
            mr = owner.call("create_merge_request", {
                "project_ref": project_ref, "title": "Tool completeness isolated merge",
                "source_branch_public_id": branch_ref, "target_branch_public_id": main_ref,
                "idempotency_key": f"tool-business-mr-{secrets.token_hex(4)}",
            })
            mr_ref = (mr["body"] or {}).get("mr_ref")
            preview = owner.call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "view": "preview"})
            prev = (preview["body"] or {}).get("result") or {}
            merged = owner.call("merge_merge_request", {
                "project_ref": project_ref, "mr_ref": mr_ref,
                "payload": {
                    "resolutions": [], "merge_base_public_id": prev.get("merge_base_public_id"),
                    "source_head_public_id": prev.get("source_head_public_id"),
                    "target_head_public_id": prev.get("target_head_public_id"),
                    "target_model_revision": prev.get("target_model_revision"),
                    "policy_revision": prev.get("policy_revision"),
                },
                "idempotency_key": f"tool-business-merge-{secrets.token_hex(4)}",
            })
            main_ws = owner.call("get_workspace_context", {"project_ref": project_ref, "branch_ref": main_ref, "include_objects": True})
            main_objects = (main_ws["body"] or {}).get("objects") or []
            evidence["checks"]["requirement_business_flow"] = {
                "before_read_ok": before["ok"],
                "before_objects": len((before["body"] or {}).get("objects") or []),
                "actor": actor, "feature": feature, "scenario": scenario, "criterion": criterion,
                "after_edit_ok": after_edit["ok"],
                "after_edit_revision": revision_after_edit,
                "before_model_revision": before_revision,
                "revision_delta": revision_after_edit - before_revision,
                "after_edit_contains": {
                    "student": any(obj.get("name") == "Student" for obj in (body.get("objects") or [])),
                    "feature": any(obj.get("name") == "Reserve pickup" for obj in (body.get("objects") or [])),
                    "scenario": any(obj.get("name") == "Pickup timeout" for obj in (body.get("objects") or [])),
                },
                "confirm_ok": confirmed["ok"],
                "confirm_error": confirmed.get("error"),
                "confirmed_actor_status": next((obj.get("confirmation_status") for obj in ((after_confirm["body"] or {}).get("objects") or []) if obj.get("logical_uuid") == actor.get("logical_uuid")), None),
                "commit_ok": commit["ok"], "commit_error": commit.get("error"),
                "commit_body": commit["body"],
                "branch_count": len(branch_items), "main_ref": main_ref,
                "mr_ok": mr["ok"], "mr_error": mr.get("error"), "mr_ref": mr_ref,
                "preview_ok": preview["ok"], "preview_keys": sorted(prev.keys()),
                "merge_ok": merged["ok"], "merge_error": merged.get("error"), "merge_body": merged["body"],
                "main_read_ok": main_ws["ok"],
                "main_objects": len(main_objects),
                "main_has": {
                    "student": any(obj.get("name") == "Student" for obj in main_objects),
                    "feature": any(obj.get("name") == "Reserve pickup" for obj in main_objects),
                    "scenario": any(obj.get("name") == "Pickup timeout" for obj in main_objects),
                },
            }
            connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                evidence["db_counts"] = {table: int(connection.execute(f"select count(*) from {table}").fetchone()[0]) for table in TABLES}
            finally:
                connection.close()
            (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            assert_expectations(evidence)
            print(json.dumps(evidence["checks"], ensure_ascii=False, indent=2)[:12000])
    finally:
        for caller in callers:
            try:
                caller.close()
            except Exception:
                pass
        backend.terminate()
        try:
            backend.wait(timeout=15)
        except Exception:
            backend.kill()
        log.close()
        if not (OUT / "evidence.json").exists():
            (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
