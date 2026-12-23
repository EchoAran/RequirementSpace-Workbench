"""Real backend + OAuth + MCP SDK + browser probe for stage progress semantics.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/stage_progress_cross_surface_probe.py

Uses a fresh SQLite file, real Uvicorn, real OAuth authorization-code/PKCE,
real MCP SDK, the real Vite/React frontend and Playwright Chromium. Never
touches the formal user database or Codex profile.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

WORKSPACE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(WORKSPACE / "plugin" / "scripts"))
from b03_r1_helpers import ALL_SCOPES, MCPCaller, register_oauth_client, wait_http

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
import base64
import hashlib

OUT = WORKSPACE / "docs" / "analysis_report" / "stage_progress_final_evidence_2026-12-21" / (
    "run-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = 18800
FRONTEND_PORT = 18810
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND = f"http://127.0.0.1:{FRONTEND_PORT}"
EMAIL = "stage-cross@example.test"
PASSWORD = "stage-cross-password"


def issue_token(api, client_id, redirect_uri, access_mode="all", project_ids=None):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": " ".join(ALL_SCOPES), "state": "stage-cross",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": f"{BASE}/mcp",
    }
    decision = api.post("/api/oauth/authorization-decision", json={
        **params, "decision": "approve", "grantedScopes": ALL_SCOPES,
        "projectAccessMode": access_mode, "projectIds": project_ids or [],
    })
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
    exchange = api.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{BASE}/mcp",
    })
    assert exchange.status_code == 200, exchange.text
    return {"access": exchange.json()["access_token"], "client_id": client_id}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=False)
    db_path = OUT / "stage_progress.db"
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
        "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
        "ENV": "development",
        "PUBLIC_BASE_URL": BASE,
        "PUBLIC_WEB_URL": FRONTEND,
        "OAUTH_API_RESOURCE": f"{BASE}/api",
        "OAUTH_MCP_RESOURCE": f"{BASE}/mcp",
        "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
        "LLM_LOCALE_VALIDATION_MODE": "enforce",
        "NO_PROXY": "127.0.0.1,localhost",
        "ALLOWED_ORIGINS": f"{FRONTEND},http://localhost:{FRONTEND_PORT}",
    })
    (OUT / "knowledge").mkdir()
    backend_log = (OUT / "backend.log").open("w", encoding="utf-8")
    frontend_log = (OUT / "frontend.log").open("w", encoding="utf-8")
    backend = None
    frontend = None
    browser = None
    playwright = None
    viewer_api = None
    owner = None
    evidence: dict = {"base": BASE, "frontend": FRONTEND, "database": str(db_path), "checks": {}, "screenshots": []}
    try:
        backend = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(BACKEND_PORT), "--log-level", "warning"],
            cwd=str(WORKSPACE), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
        )
        wait_http(f"{BASE}/api/health")
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        assert npm, "npm not found"
        frontend_env = os.environ.copy()
        frontend_env.update({"VITE_API_URL": BASE, "BROWSER": "none"})
        frontend = subprocess.Popen(
            [npm, "run", "dev", "--", "--port", str(FRONTEND_PORT), "--strictPort"],
            cwd=str(WORKSPACE / "frontend"), env=frontend_env,
            stdout=frontend_log, stderr=subprocess.STDOUT,
        )
        wait_http(FRONTEND + "/")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=60.0) as api:
            reg = api.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
            assert reg.status_code == 200, reg.text
            login = api.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
            assert login.status_code == 200, login.text
            redirect_uri = f"{BASE}/oauth/callback"
            client_id = register_oauth_client(api, redirect_uri)
            token = issue_token(api, client_id, redirect_uri)["access"]
            owner = MCPCaller(BASE, token)
            tools = owner.list_tools()
            assert len(tools) == 156, len(tools)

            def hydrate(project_ref: str, branch_ref: str | None = None) -> dict:
                response = api.get(
                    f"/api/projects/{project_ref}/hydrate",
                    params={"branch": branch_ref} if branch_ref else None,
                )
                assert response.status_code == 200, response.text
                return response.json()

            def revision(project_ref: str, branch_ref: str) -> int:
                return int(hydrate(project_ref, branch_ref)["modelRevision"])

            def read_stage(project_ref: str, branch_ref: str) -> dict:
                response = api.get(
                    f"/api/projects/{project_ref}/stage-progress",
                    params={"branch": branch_ref},
                )
                assert response.status_code == 200, response.text
                return response.json()

            def v(item: dict, key: str):
                """Read camelCase HTTP or snake_case MCP stage fields."""
                parts = key.split("_")
                camel = parts[0] + "".join(part.title() for part in parts[1:])
                return item.get(camel, item.get(key))

            def stage(data: dict, name: str) -> dict:
                return next(item for item in data["stages"] if item["stage"] == name)

            def write(tool_name: str, project_ref: str, branch_ref: str, fields: dict | None, operation: str = "create", object_ref: str | None = None) -> dict:
                args = {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "operation": operation, "fields": fields or {},
                    "expected_model_revision": revision(project_ref, branch_ref),
                    "idempotency_key": f"stage-cross-{tool_name}-{secrets.token_hex(4)}",
                }
                if object_ref:
                    args["object_ref"] = object_ref
                result = owner.call(tool_name, args)
                assert result["ok"], (tool_name, result)
                body = result["body"] or {}
                return (body.get("refs") or {}).get("input") or body

            created = owner.call("create_project", {
                "name": "Stage Progress Cross Surface",
                "initial_intent": "Verify stage activity from real MCP writes and Web readback.",
                "description": "isolated stage-progress cross-surface probe",
                "idempotency_key": f"stage-cross-project-{secrets.token_hex(4)}",
            })
            assert created["ok"], created
            project_ref = created["body"].get("project_ref") or created["body"].get("projectId")
            branch_ref = created["body"].get("branch_ref") or created["body"].get("editableBranchId")
            main_ref = created["body"].get("mainBranchId") or created["body"].get("main_branch_id")
            assert project_ref and branch_ref and main_ref, created
            evidence["project"] = {"project_ref": project_ref, "task_branch_ref": branch_ref, "main_branch_ref": main_ref}

            # OAuth project scope + revocation evidence for the shared stage read path.
            other_project = owner.call("create_project", {
                "name": "Stage Progress Other Project",
                "initial_intent": "OAuth selected-project denial check.",
                "description": "other project for OAuth scope check",
                "idempotency_key": f"stage-cross-other-project-{secrets.token_hex(4)}",
            })
            assert other_project["ok"], other_project
            other_ref = other_project["body"].get("project_ref") or other_project["body"].get("projectId")
            other_branch = other_project["body"].get("branch_ref") or other_project["body"].get("editableBranchId")
            assert other_ref and other_branch
            selected_client = register_oauth_client(api, redirect_uri)
            selected_token = issue_token(
                api, selected_client, redirect_uri, access_mode="selected", project_ids=[project_ref]
            )["access"]
            selected_caller = MCPCaller(BASE, selected_token)
            try:
                selected_first = selected_caller.call("get_project_stage", {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                })
                assert selected_first["ok"], selected_first
                selected_other = selected_caller.call("get_project_stage", {
                    "project_ref": other_ref, "branch_ref": other_branch,
                })
                assert selected_other["ok"] is False, selected_other
                connections = api.get("/api/oauth/connections").json().get("connections") or []
                target_connection = next(
                    c for c in connections
                    if (c.get("clientId") or c.get("client_id")) == selected_client
                )
                revoked = api.delete(f"/api/oauth/connections/{target_connection['id']}")
                assert revoked.status_code == 200, revoked.text
                revoked_http = httpx.post(
                    f"{BASE}/mcp/",
                    headers={
                        "Authorization": f"Bearer {selected_token}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    trust_env=False, timeout=15.0,
                )
                assert revoked_http.status_code == 401, revoked_http.status_code
                evidence["checks"]["oauth_scope_and_revocation"] = {
                    "selected_project_stage_ok": selected_first["ok"],
                    "other_project_stage_ok": selected_other["ok"],
                    "other_project_error": selected_other.get("error"),
                    "revoke_status": revoked.status_code,
                    "revoked_http_status": revoked_http.status_code,
                }
            finally:
                selected_caller.close()

            viewer_email = "stage-viewer@example.test"
            viewer_api = httpx.Client(base_url=BASE, trust_env=False, timeout=60.0)
            assert viewer_api.post("/api/auth/register", json={"email": viewer_email, "password": PASSWORD}).status_code == 200
            assert viewer_api.post("/api/auth/login", json={"email": viewer_email, "password": PASSWORD}).status_code == 200
            member = api.post(
                f"/api/projects/{project_ref}/members",
                json={"email": viewer_email, "role": "viewer"},
            )
            assert member.status_code in (200, 201), member.text

            # What: a single unlinked top-level feature already means started (without actors).
            feature_ref = write("write_feature", project_ref, branch_ref, {
                "name": "Reserve pickup", "description": "pickup reservation capability",
            })
            feature_uuid = feature_ref.get("logical_uuid")
            assert feature_uuid, feature_ref
            what_after_feature = read_stage(project_ref, branch_ref)
            what_initial = stage(what_after_feature, "what")
            evidence["checks"]["what_single_feature"] = {
                "unlocked": v(what_initial, "unlocked"),
                "status_code": v(what_initial, "status_code"),
                "has_content": v(what_initial, "has_content"),
                "failed_checks": [c["code"] for c in v(what_initial, "failed_checks")],
            }
            assert v(what_initial, "status_code") == "in_progress"
            assert v(what_initial, "has_content") is True
            assert "missing_actors" in evidence["checks"]["what_single_feature"]["failed_checks"]

            from playwright.sync_api import sync_playwright

            playwright = sync_playwright().start()
            local_playwright = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            chrome_candidates = sorted(local_playwright.glob("chromium-*/chrome-win64/chrome.exe"))
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=str(chrome_candidates[-1]) if chrome_candidates else None,
            )
            context = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page.set_default_timeout(20000)
            browser_logs: list[str] = []
            page.on("console", lambda message: browser_logs.append(f"console {message.type}: {message.text}"))
            page.on("pageerror", lambda error: browser_logs.append(f"pageerror: {error}"))
            page.on("requestfailed", lambda request: browser_logs.append(
                f"requestfailed: {request.method} {request.url} {request.failure}"
            ))
            page.goto(FRONTEND + "/", wait_until="domcontentloaded")
            login_status = page.evaluate(
                """async ({base,email,password}) => {
                    const r = await fetch(base + '/api/auth/login', {
                        method: 'POST', credentials: 'include',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({email, password}),
                    });
                    return r.status;
                }""",
                {"base": BASE, "email": EMAIL, "password": PASSWORD},
            )
            assert login_status == 200, login_status

            def nav_text() -> str:
                return page.locator("nav").inner_text()

            def wait_nav(text: str, timeout: int = 20000) -> None:
                page.wait_for_function(
                    "text => (document.querySelector('nav')?.innerText || '').includes(text)",
                    arg=text, timeout=timeout,
                )

            def screenshot(name: str) -> None:
                path = OUT / name
                page.screenshot(path=str(path), full_page=False)
                evidence["screenshots"].append(str(path))

            page.goto(f"{FRONTEND}/projects/{project_ref}/what?branch={branch_ref}", wait_until="domcontentloaded")
            wait_nav("进行中")
            page.get_by_text("Reserve pickup").first.wait_for(timeout=30000)
            assert "进行中" in nav_text()
            screenshot("01-what-single-feature.png")

            actor = write("write_actor", project_ref, branch_ref, {"name": "Student", "description": "student actor"})
            actor_uuid = actor.get("logical_uuid")
            assert actor_uuid, actor
            write("write_feature", project_ref, branch_ref, {
                "name": "Reserve pickup", "description": "pickup reservation capability",
                "actors": [{"kind": "actor", "logical_uuid": actor_uuid}],
            }, operation="update", object_ref=f"feature:{feature_uuid}")
            scenario = write("write_scenario", project_ref, branch_ref, {
                "name": "Pickup timeout", "content": "Student reserves pickup and waits.",
                "feature": {"kind": "feature", "logical_uuid": feature_uuid},
                "actor": {"kind": "actor", "logical_uuid": actor_uuid},
            })
            scenario_uuid = scenario.get("logical_uuid")
            assert scenario_uuid, scenario
            write("write_acceptance_criterion", project_ref, branch_ref, {
                "content": "Given a reservation, When 24 hours elapse, Then release it.",
                "scenario": {"kind": "scenario", "logical_uuid": scenario_uuid},
            })
            page.wait_for_function(
                "() => (document.querySelector('nav')?.innerText || '').includes('可进入下一阶段')",
                timeout=20000,
            )
            screenshot("02-what-ready-to-advance.png")
            transition = owner.call("transition_project_stage", {
                "project_ref": project_ref, "branch_ref": branch_ref,
                "action": "enter_how", "force": False,
                "idempotency_key": f"stage-cross-enter-how-{secrets.token_hex(4)}",
            })
            assert transition["ok"], transition
            how_unlocked = read_stage(project_ref, branch_ref)
            evidence["checks"]["after_enter_how"] = [
                {"stage": s["stage"], "status_code": v(s, "status_code"), "unlocked": s["unlocked"], "has_content": v(s, "has_content")}
                for s in how_unlocked["stages"]
            ]
            how_after_transition = stage(how_unlocked, "how")
            assert v(how_after_transition, "unlocked") is True
            assert v(how_after_transition, "status_code") == "unlocked_not_started"
            assert v(how_after_transition, "has_content") is False

            page.goto(f"{FRONTEND}/projects/{project_ref}/flow?branch={branch_ref}", wait_until="domcontentloaded")
            wait_nav("已解锁，尚未开始")
            try:
                page.get_by_text("业务规则与约束").first.wait_for(timeout=30000)
            except Exception:
                (OUT / "03-how-timeout-body.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")
                (OUT / "browser.log").write_text("\n".join(browser_logs), encoding="utf-8")
                page.screenshot(path=str(OUT / "03-how-timeout.png"), full_page=False)
                raise
            screenshot("03-how-initial-not-started.png")
            how_body = page.locator("body").inner_text()
            (OUT / "03-how-body.txt").write_text(how_body, encoding="utf-8")
            assert "系统业务流程" in how_body, how_body[:2000]

            first_rule = write("write_domain_rule", project_ref, branch_ref, {
                "title": "Reservation expires after 24 hours",
                "statement": "A pickup reservation expires when not collected within 24 hours.",
                "confirmation_status": "needs_confirmation",
            })
            page.wait_for_function(
                "() => (document.querySelector('nav')?.innerText || '').includes('进行中')",
                timeout=20000,
            )
            assert "系统业务流程" in page.locator("body").inner_text()
            screenshot("04-how-in-progress-after-first-rule.png")
            evidence["checks"]["how_after_first_rule"] = read_stage(project_ref, branch_ref)["stages"][1]

            for index in range(23):
                write("write_domain_rule", project_ref, branch_ref, {
                    "title": f"Pickup rule {index + 2:02d}",
                    "statement": "Formal unconfirmed rule written through MCP.",
                    "confirmation_status": "needs_confirmation",
                })
            time.sleep(1.0)
            page.wait_for_function(
                "() => (document.querySelector('nav')?.innerText || '').includes('进行中')",
                timeout=20000,
            )
            http_after_24 = read_stage(project_ref, branch_ref)
            mcp_stage = owner.call("get_project_stage", {"project_ref": project_ref, "branch_ref": branch_ref})
            assert mcp_stage["ok"], mcp_stage
            evidence["checks"]["http_after_24_rules"] = http_after_24
            evidence["checks"]["mcp_after_24_rules"] = mcp_stage["body"]
            mcp_result = mcp_stage["body"]["result"]
            assert mcp_result["project_id"] == project_ref
            assert mcp_result["preview_ready"] == v(http_after_24, "preview_ready")
            assert mcp_result["preview_unready_stages"] == v(http_after_24, "preview_unready_stages")
            for http_stage, mcp_item in zip(http_after_24["stages"], mcp_result["stages"]):
                assert mcp_item["stage"] == http_stage["stage"]
                for key in (
                    "status_code", "content_complete", "unlocked", "has_content",
                    "transition_available",
                ):
                    assert mcp_item[key] == v(http_stage, key), (http_stage["stage"], key)
                assert [c["code"] for c in mcp_item["failed_checks"]] == [
                    c["code"] for c in v(http_stage, "failed_checks")
                ]
                assert mcp_item["analysis_status"]["status"] == v(
                    v(http_stage, "analysis_status"), "status"
                )
            evidence["checks"]["http_mcp_parity"] = True
            how_http = next(s for s in http_after_24["stages"] if s["stage"] == "how")
            assert v(how_http, "status_code") == "in_progress"
            assert v(how_http, "unlocked") is True
            assert v(how_http, "has_content") is True
            assert v(how_http, "content_complete") is False
            assert v(how_http, "transition_available") is False
            assert "missing_flows" in {c["code"] for c in v(how_http, "failed_checks")}
            scope_http = next(s for s in http_after_24["stages"] if s["stage"] == "scope")
            assert v(scope_http, "unlocked") is False
            assert v(scope_http, "status_code") == "locked"
            screenshot("05-how-24-unconfirmed-rules.png")

            with sqlite3.connect(db_path) as db:
                db.row_factory = sqlite3.Row
                evidence["checks"]["db_after_24_rules"] = {
                    "domain_rules": db.execute("select count(*) from domain_rules").fetchone()[0],
                    "needs_confirmation_rules": db.execute(
                        "select count(*) from domain_rules where confirmation_status = 'needs_confirmation'"
                    ).fetchone()[0],
                    "flows": db.execute("select count(*) from flows").fetchone()[0],
                    "business_objects": db.execute("select count(*) from business_objects").fetchone()[0],
                    "workspace": dict(db.execute(
                        "select unlocked_stages, kano_status, model_revision from branch_workspaces where branch_id = (select id from requirement_branches where public_id = ?)",
                        (branch_ref,),
                    ).fetchone()),
                }
            assert evidence["checks"]["db_after_24_rules"]["domain_rules"] == 24
            assert evidence["checks"]["db_after_24_rules"]["flows"] == 0
            assert evidence["checks"]["db_after_24_rules"]["business_objects"] == 0
            assert evidence["checks"]["db_after_24_rules"]["workspace"]["unlocked_stages"] == "what"
            assert evidence["checks"]["db_after_24_rules"]["needs_confirmation_rules"] == 24
            viewer_read = viewer_api.get(
                f"/api/projects/{project_ref}/stage-progress", params={"branch": branch_ref}
            )
            assert viewer_read.status_code == 200, viewer_read.text
            viewer_how = next(s for s in viewer_read.json()["stages"] if s["stage"] == "how")
            assert viewer_how["statusCode"] == "in_progress"
            assert viewer_how["hasContent"] is True
            viewer_transition = viewer_api.post(
                f"/api/projects/{project_ref}/stage-transition",
                params={"branch": branch_ref},
                json={"action": "enter_scope", "force": False},
            )
            assert viewer_transition.status_code == 403, viewer_transition.text
            evidence["checks"]["readonly_viewer"] = {
                "stage_progress_status": viewer_read.status_code,
                "how_status": viewer_how["statusCode"],
                "how_has_content": viewer_how["hasContent"],
                "transition_status": viewer_transition.status_code,
            }

            # Switch to main (no rules) and back to the task branch.
            page.goto(f"{FRONTEND}/projects/{project_ref}/flow?branch={main_ref}", wait_until="domcontentloaded")
            wait_nav("已锁定")
            main_stage = read_stage(project_ref, main_ref)
            main_how = next(s for s in main_stage["stages"] if s["stage"] == "how")
            assert v(main_how, "unlocked") is False
            assert v(main_how, "has_content") is False
            assert v(main_how, "status_code") == "locked"
            screenshot("06-other-branch-main-locked.png")
            page.goto(f"{FRONTEND}/projects/{project_ref}/flow?branch={branch_ref}", wait_until="domcontentloaded")
            wait_nav("进行中")
            screenshot("07-back-to-task-branch-in-progress.png")

            # Delete all 24 rules through MCP; the stage must recompute back to not started.
            with sqlite3.connect(db_path) as db:
                rule_uuids = [row[0] for row in db.execute(
                    "select logical_uuid from domain_rules order by id"
                ).fetchall()]
            assert len(rule_uuids) == 24
            for rule_uuid in rule_uuids:
                write("write_domain_rule", project_ref, branch_ref, None, operation="delete", object_ref=f"domain_rule:{rule_uuid}")
            page.wait_for_function(
                "() => (document.querySelector('nav')?.innerText || '').includes('已解锁，尚未开始')",
                timeout=20000,
            )
            page.get_by_text("业务规则与约束").first.wait_for(timeout=30000)
            after_delete = read_stage(project_ref, branch_ref)
            how_deleted = next(s for s in after_delete["stages"] if s["stage"] == "how")
            assert v(how_deleted, "status_code") == "unlocked_not_started"
            assert v(how_deleted, "has_content") is False
            assert "missing_flows" in {c["code"] for c in v(how_deleted, "failed_checks")}
            evidence["checks"]["how_after_deleting_all_rules"] = how_deleted
            screenshot("08-how-after-delete-all-rules.png")

            # Scope minimal loop: formal decision while still locked, then explicit Kano skip.
            # feature_ref is passed explicitly rather than as an object_ref.
            scope_result = owner.call("update_feature_scope", {
                "project_ref": project_ref, "branch_ref": branch_ref,
                "feature_ref": f"feature:{feature_uuid}",
                "fields": {"status": "current", "reason": "cross-surface scope probe"},
                "expected_model_revision": revision(project_ref, branch_ref),
                "idempotency_key": f"stage-cross-scope-{secrets.token_hex(4)}",
            })
            assert scope_result["ok"], scope_result
            page.goto(f"{FRONTEND}/projects/{project_ref}/scope?branch={branch_ref}", wait_until="domcontentloaded")
            page.wait_for_function(
                "() => (document.querySelector('nav')?.innerText || '').includes('已锁定，已有内容')",
                timeout=20000,
            )
            page.get_by_text("Reserve pickup").first.wait_for(timeout=30000)
            scope_after_decision = read_stage(project_ref, branch_ref)
            scope_stage = next(s for s in scope_after_decision["stages"] if s["stage"] == "scope")
            assert v(scope_stage, "unlocked") is False
            assert v(scope_stage, "status_code") == "locked"
            assert v(scope_stage, "has_content") is True
            evidence["checks"]["scope_after_decision"] = scope_stage
            screenshot("09-scope-locked-with-content.png")

            skip_result = owner.call("set_scope_kano", {
                "project_ref": project_ref, "branch_ref": branch_ref,
                "status": "skipped", "idempotency_key": f"stage-cross-skip-{secrets.token_hex(4)}",
            })
            assert skip_result["ok"], skip_result
            time.sleep(0.5)
            scope_after_skip = read_stage(project_ref, branch_ref)
            scope_skipped = next(s for s in scope_after_skip["stages"] if s["stage"] == "scope")
            assert v(scope_skipped, "unlocked") is False
            assert v(scope_skipped, "has_content") is True
            assert v(scope_skipped, "content_complete") is True
            assert v(scope_skipped, "status_code") == "locked"
            evidence["checks"]["scope_after_kano_skip"] = scope_skipped
            screenshot("10-scope-after-kano-skip-still-locked.png")

            evidence["checks"]["final_http"] = after_delete
            evidence["checks"]["final_mcp"] = owner.call("get_project_stage", {
                "project_ref": project_ref, "branch_ref": branch_ref,
            })["body"]
            (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"run_dir": str(OUT), "project": evidence["project"], "result": "ok"}, ensure_ascii=False))
    finally:
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if owner is not None:
            try:
                owner.close()
            except Exception:
                pass
        if viewer_api is not None:
            try:
                viewer_api.close()
            except Exception:
                pass
        for proc in (frontend, backend):
            if proc is not None:
                try:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=20,
                        )
                    else:
                        proc.terminate()
                        proc.wait(timeout=15)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        backend_log.close()
        frontend_log.close()


if __name__ == "__main__":
    main()
