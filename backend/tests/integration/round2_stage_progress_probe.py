"""Round 2 real cross-surface probe.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/round2_stage_progress_probe.py

The evidence directory is always a fresh timestamped directory under
ROUND2_EVIDENCE_ROOT (default: E:/CodexTemp/RequirementSpace-Workbench/
progress_round2_evidence_20261221). A fresh SQLite database, backend port and
Vite port are used. Only the Kano model's analyze() output is controlled.
"""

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
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

WORKSPACE = Path.cwd()
sys.path.insert(0, str(WORKSPACE / "plugin" / "scripts"))
from b03_r1_helpers import ALL_SCOPES, MCPCaller, register_oauth_client, wait_http

EVIDENCE_ROOT = Path(os.environ.get(
    "ROUND2_EVIDENCE_ROOT",
    "E:/CodexTemp/RequirementSpace-Workbench/progress_round2_evidence_20261221",
))
OUT = EVIDENCE_ROOT / (
    "round2-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = int(os.environ.get("ROUND2_BACKEND_PORT", "53841"))
FRONTEND_PORT = int(os.environ.get("ROUND2_FRONTEND_PORT", "51541"))
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND = f"http://127.0.0.1:{FRONTEND_PORT}"
EMAIL = "round2-probe@example.test"
PASSWORD = "round2-probe-password"
PAUSE_FILE = OUT / "pause.flag"
FAIL_FILE = OUT / "fail.flag"

SERVER_CODE = r'''import asyncio, os, time, uvicorn
from pathlib import Path
from backend.main import app
from backend.integration.skill_backed_services.scope_generation_service import BackendLLMKanoSkill
from backend.core.generators.scopes_generator import ScopesGenerator
pause_file = os.environ.get("KANO_PROBE_PAUSE_FILE")
fail_file = os.environ.get("KANO_PROBE_FAIL_FILE")
async def fake_scope_generate(self, generator_input):
    if fail_file and os.path.exists(fail_file):
        raise RuntimeError("synthetic scope model failure")
    if pause_file and os.path.exists(pause_file):
        await asyncio.sleep(float(Path(pause_file).read_text() or "5"))
    scopes = []
    for feature in getattr(generator_input, "features", []) or []:
        fid = getattr(feature, "featureId", None) or getattr(feature, "feature_id", None)
        scopes.append({"feature_id": fid, "scope_status": "current", "reason": "synthetic scope model output"})
    return {"scopes": scopes}
ScopesGenerator.generate = fake_scope_generate
def fake_analyze(self, requirement_text, feature_tree):
    if fail_file and os.path.exists(fail_file):
        raise RuntimeError("synthetic Kano model failure")
    if pause_file and os.path.exists(pause_file):
        time.sleep(float(Path(pause_file).read_text() or "5"))
    results = []
    for feature in feature_tree.get("features", []):
        results.append({
            "feature": feature["name"], "kano_category": "O",
            "kano_category_name": "Performance",
            "better_worse": {"Better": 0.8, "Worse": -0.7},
            "reason_summary": {"functional_viewpoint": "it helps"},
            "satisfaction_distribution": {"functional": {}, "dysfunctional": {}},
        })
    return {"participant_count": 5, "results": results}
BackendLLMKanoSkill.analyze = fake_analyze
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["ROUND2_BACKEND_PORT"]), log_level="warning")
'''


def issue_token(api, client_id, redirect_uri):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": " ".join(ALL_SCOPES), "state": "round2",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": f"{BASE}/mcp",
    }
    decision = api.post("/api/oauth/authorization-decision", json={
        **params, "decision": "approve", "grantedScopes": ALL_SCOPES,
        "projectAccessMode": "all", "projectIds": [],
    })
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
    exchange = api.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{BASE}/mcp",
    })
    assert exchange.status_code == 200, exchange.text
    return exchange.json()["access_token"]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=False)
    db_path = OUT / "round2.db"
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
        "ROUND2_BACKEND_PORT": str(BACKEND_PORT),
        "KANO_PROBE_PAUSE_FILE": str(PAUSE_FILE),
        "KANO_PROBE_FAIL_FILE": str(FAIL_FILE),
    })
    (OUT / "knowledge").mkdir()
    backend_log = (OUT / "backend.log").open("w", encoding="utf-8")
    frontend_log = (OUT / "frontend.log").open("w", encoding="utf-8")
    backend = frontend = browser = playwright = viewer_api = other_viewer_api = owner = None
    evidence: dict = {
        "base": BASE, "frontend": FRONTEND, "database": str(db_path),
        "checks": {}, "screenshots": [],
    }
    try:
        backend = subprocess.Popen(
            [sys.executable, "-c", SERVER_CODE], cwd=str(WORKSPACE), env=env,
            stdout=backend_log, stderr=subprocess.STDOUT,
        )
        wait_http(f"{BASE}/api/health")
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        frontend_env = os.environ.copy()
        frontend_env.update({"VITE_API_URL": BASE, "BROWSER": "none"})
        frontend = subprocess.Popen(
            [npm, "run", "dev", "--", "--port", str(FRONTEND_PORT), "--strictPort"],
            cwd=str(WORKSPACE / "frontend"), env=frontend_env,
            stdout=frontend_log, stderr=subprocess.STDOUT,
        )
        wait_http(FRONTEND + "/")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=60.0) as api:
            assert api.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD}).status_code == 200
            assert api.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 200
            redirect_uri = f"{BASE}/oauth/callback"
            client_id = register_oauth_client(api, redirect_uri)
            owner = MCPCaller(BASE, issue_token(api, client_id, redirect_uri))
            assert len(owner.list_tools()) == 156
            cfg = api.put("/api/account/llm-config", json={
                "api_url": BASE + "/local-synthetic",
                "api_key": "synthetic_only", "model_name": "test",
            })
            assert cfg.status_code == 200, cfg.text

            def hydrate(project_ref: str, branch_ref: str | None = None) -> dict:
                r = api.get(f"/api/projects/{project_ref}/hydrate",
                            params={"branch": branch_ref} if branch_ref else None)
                assert r.status_code == 200, r.text
                return r.json()

            def detail(project_ref: str, branch_ref: str) -> dict:
                r = api.get(f"/api/projects/{project_ref}", params={"branch": branch_ref})
                assert r.status_code == 200, r.text
                return r.json()

            def listing_item(project_ref: str) -> dict:
                r = api.get("/api/projects")
                assert r.status_code == 200, r.text
                return next(row for row in r.json() if row["projectId"] == project_ref)

            def revision(project_ref: str, branch_ref: str) -> int:
                return int(hydrate(project_ref, branch_ref)["modelRevision"])

            def read_stage(project_ref: str, branch_ref: str) -> dict:
                r = api.get(f"/api/projects/{project_ref}/stage-progress",
                            params={"branch": branch_ref})
                assert r.status_code == 200, r.text
                return r.json()

            def camel(key: str) -> str:
                parts = key.split("_")
                return parts[0] + "".join(part.title() for part in parts[1:])

            def v(item: dict, key: str):
                return item.get(camel(key), item.get(key))

            def stage(data: dict, name: str) -> dict:
                return next(item for item in data["stages"] if item["stage"] == name)

            def write(tool_name: str, project_ref: str, branch_ref: str, fields: dict | None,
                      operation: str = "create", object_ref: str | None = None) -> dict:
                args = {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "operation": operation, "fields": fields or {},
                    "expected_model_revision": revision(project_ref, branch_ref),
                    "idempotency_key": f"round2-{tool_name}-{secrets.token_hex(4)}",
                }
                if object_ref:
                    args["object_ref"] = object_ref
                result = owner.call(tool_name, args)
                assert result["ok"], (tool_name, result)
                body = result["body"] or {}
                return (body.get("refs") or {}).get("input") or body

            def make_project(tag: str) -> dict:
                result = owner.call("create_project", {
                    "name": f"Round2 {tag} {secrets.token_hex(2)}",
                    "initial_intent": f"Round2 isolated probe {tag}",
                    "description": f"Round2 isolated probe {tag}",
                    "idempotency_key": f"round2-project-{tag}-{secrets.token_hex(4)}",
                })
                assert result["ok"], result
                body = result["body"]
                project_ref = body.get("project_ref") or body.get("projectId")
                branch_ref = body.get("branch_ref") or body.get("editableBranchId")
                main_ref = body.get("mainBranchId") or body.get("main_branch_id")
                assert project_ref and branch_ref and main_ref, body
                return {"project_ref": project_ref, "branch_ref": branch_ref, "main_ref": main_ref}

            def db_conn():
                connection = sqlite3.connect(db_path, timeout=30)
                connection.row_factory = sqlite3.Row
                return connection

            def db_state(project_ref: str, branch_ref: str) -> dict:
                with db_conn() as db:
                    ws = db.execute(
                        "select bw.id, bw.project_id, bw.model_revision, bw.activity_sequence, bw.unlocked_stages, "
                        "bw.kano_status, bw.kano_generation_status, bw.kano_generation_run_id, "
                        "bw.kano_generation_draft_id, rb.name, rb.public_id "
                        "from branch_workspaces bw join requirement_branches rb on rb.id=bw.branch_id "
                        "join projects p on p.id=bw.project_id "
                        "where p.public_id=? and (rb.public_id=? or rb.name=?)",
                        (project_ref, branch_ref, branch_ref),
                    ).fetchone()
                    assert ws is not None, (project_ref, branch_ref)
                    events = db.execute(
                        "select id, scope_type, scope_id, sequence, event_type, project_id, "
                        "workspace_id, requires_projection, audit_log_id, receipt_id "
                        "from activity_events where scope_type='workspace' and scope_id=? "
                        "order by sequence asc", (ws["id"],),
                    ).fetchall()
                    counts = {
                        "generative_drafts": db.execute(
                            "select count(*) from generative_drafts where project_id=?", (ws["project_id"],)
                        ).fetchone()[0],
                        "feature_scopes": db.execute(
                            "select count(*) from feature_scopes where workspace_id=?", (ws["id"],)
                        ).fetchone()[0],
                        "domain_rules": db.execute(
                            "select count(*) from domain_rules where workspace_id=?", (ws["id"],)
                        ).fetchone()[0],
                        "audit_logs": db.execute(
                            "select count(*) from audit_logs where project_id=?", (ws["project_id"],)
                        ).fetchone()[0],
                        "activity_events": db.execute(
                            "select count(*) from activity_events where project_id=?", (ws["project_id"],)
                        ).fetchone()[0],
                    }
                    cursor_row = db.execute(
                        "select activity_cursor from operation_receipts "
                        "where activity_cursor like ? order by id desc limit 1",
                        (f"workspace:{ws['public_id']}:%",),
                    ).fetchone()
                    return {
                        "ws": dict(ws),
                        "workspace_events": [dict(event) for event in events],
                        "cursor": f"workspace:{ws['public_id']}:{ws['activity_sequence']}",
                        "latest_receipt_cursor": cursor_row["activity_cursor"] if cursor_row else None,
                        "counts": counts,
                    }

            def record(section: str, label: str, data) -> None:
                evidence["checks"].setdefault(section, {})[label] = data
                (OUT / "evidence.json").write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8",
                )

            def sse_read_first_activity(project_ref: str, branch_ref: str, after: str, wait_seconds: float = 4.0) -> dict:
                lines: list[str] = []
                ready: dict | None = None
                try:
                    with api.stream(
                        "GET", f"/api/projects/{project_ref}/events",
                        params={"branch": branch_ref, "after": after},
                        timeout=httpx.Timeout(connect=5.0, read=wait_seconds, write=5.0, pool=5.0),
                    ) as response:
                        event_name = None
                        for line in response.iter_lines():
                            lines.append(line)
                            if line.startswith("event: "):
                                event_name = line[7:]
                            elif line.startswith("data: ") and event_name == "activity":
                                return {"event": "activity", "data": json.loads(line[6:]), "lines": lines[-8:]}
                            elif event_name == "ready" and line.startswith("data: "):
                                ready = {"event": "ready", "data": json.loads(line[6:]), "lines": lines[-8:]}
                except httpx.ReadTimeout:
                    pass
                return ready or {"event": "timeout", "lines": lines[-8:]}

            from playwright.sync_api import sync_playwright

            playwright = sync_playwright().start()
            local_playwright = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            chrome_candidates = sorted(local_playwright.glob("chromium-*/chrome-win64/chrome.exe"))
            browser = playwright.chromium.launch(
                headless=True, executable_path=str(chrome_candidates[-1]) if chrome_candidates else None,
            )
            context = browser.new_context(locale="zh-CN", viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page.set_default_timeout(25000)
            browser_logs: list[str] = []
            page.on("console", lambda message: browser_logs.append(f"console {message.type}: {message.text}"))
            page.on("pageerror", lambda error: browser_logs.append(f"pageerror: {error}"))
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

            def body_text() -> str:
                return page.locator("body").inner_text()

            def wait_nav(text: str, timeout: int = 25000) -> None:
                page.wait_for_function(
                    "text => (document.querySelector('nav')?.innerText || '').includes(text)",
                    arg=text, timeout=timeout,
                )

            def wait_nav_count(text: str, count: int, timeout: int = 25000) -> None:
                page.wait_for_function(
                    "({text,count}) => ((document.querySelector('nav')?.innerText || '').split(text).length - 1) >= count",
                    arg={"text": text, "count": count}, timeout=timeout,
                )

            def wait_nav_item_status(label: str, status: str, timeout: int = 25000) -> None:
                page.wait_for_function(
                    """({label,status}) => {
                        const lines = (document.querySelector('nav')?.innerText || '').split('\\n');
                        const index = lines.findIndex(line => line.includes(label));
                        return index >= 0 && lines.slice(index + 1, index + 4).some(line => line.includes(status));
                    }""",
                    arg={"label": label, "status": status}, timeout=timeout,
                )

            def wait_body(text: str, timeout: int = 25000) -> None:
                page.wait_for_function(
                    "text => (document.body?.innerText || '').includes(text)",
                    arg=text, timeout=timeout,
                )

            def wait_body_absent(text: str, timeout: int = 25000) -> None:
                page.wait_for_function(
                    "text => !(document.body?.innerText || '').includes(text)",
                    arg=text, timeout=timeout,
                )

            def screenshot(name: str) -> None:
                path = OUT / name
                page.screenshot(path=str(path), full_page=False)
                evidence["screenshots"].append(str(path))

            def arm_page() -> None:
                page.evaluate("""() => {
                    window.__round2Marker = 'same-page-marker';
                    window.__round2Sse = [];
                    if (!window.__round2Listeners) {
                        const push = kind => event => window.__round2Sse.push({kind, detail: event.detail, at: Date.now()});
                        window.addEventListener('workspace-activity', push('activity'));
                        window.addEventListener('workspace-sync-ready', push('ready'));
                        window.addEventListener('workspace-sync-reload', push('reload'));
                        window.addEventListener('workspace-sync-revoked', push('revoked'));
                        window.__round2Listeners = true;
                    }
                }""")

            def browser_sse_state() -> dict:
                state = page.evaluate("""() => ({
                    marker: window.__round2Marker || null,
                    url: location.href,
                    events: window.__round2Sse || [],
                    nav: document.querySelector('nav')?.innerText || '',
                })""")
                state["body_excerpt"] = body_text()[:2500]
                return state

            def write_what(project_ref: str, branch_ref: str) -> tuple[str, str]:
                feature_ref = write("write_feature", project_ref, branch_ref, {
                    "name": "Reserve pickup", "description": "pickup reservation capability",
                })
                feature_uuid = feature_ref.get("logical_uuid")
                assert feature_uuid, feature_ref
                actor_ref = write("write_actor", project_ref, branch_ref, {
                    "name": "Student", "description": "student actor",
                })
                actor_uuid = actor_ref.get("logical_uuid")
                assert actor_uuid, actor_ref
                write("write_feature", project_ref, branch_ref, {
                    "name": "Reserve pickup", "description": "pickup reservation capability",
                    "actors": [{"kind": "actor", "logical_uuid": actor_uuid}],
                }, operation="update", object_ref=f"feature:{feature_uuid}")
                scenario_ref = write("write_scenario", project_ref, branch_ref, {
                    "name": "Pickup timeout", "content": "Student reserves pickup and waits.",
                    "feature": {"kind": "feature", "logical_uuid": feature_uuid},
                    "actor": {"kind": "actor", "logical_uuid": actor_uuid},
                })
                scenario_uuid = scenario_ref.get("logical_uuid")
                assert scenario_uuid, scenario_ref
                write("write_acceptance_criterion", project_ref, branch_ref, {
                    "content": "Given a reservation, When 24 hours elapse, Then release it.",
                    "scenario": {"kind": "scenario", "logical_uuid": scenario_uuid},
                })
                return feature_uuid, actor_uuid

            # ============================================================
            # R2-01: project detail / hydrate / list / Overview / LeftNav
            # ============================================================
            p01 = make_project("R2-01 Overview")
            blank_detail = detail(p01["project_ref"], p01["branch_ref"])
            blank_hydrate = hydrate(p01["project_ref"], p01["branch_ref"])
            blank_item = listing_item(p01["project_ref"])
            assert blank_detail["statusCode"] == "not_started"
            assert blank_hydrate["projectDetail"]["statusCode"] == "not_started"
            assert blank_item["statusCode"] == "not_started"
            page.goto(f"{FRONTEND}/projects/{p01['project_ref']}/overview?branch={p01['branch_ref']}", wait_until="domcontentloaded")
            wait_body("当前模型尚未开始构建")
            screenshot("r2-01-blank-overview.png")
            arm_page()
            rule_ref = write("write_domain_rule", p01["project_ref"], p01["branch_ref"], {
                "title": "Reservation expires after 24 hours",
                "statement": "A pickup reservation expires when not collected within 24 hours.",
                "confirmation_status": "needs_confirmation",
            })
            rule_uuid = rule_ref.get("logical_uuid")
            assert rule_uuid, rule_ref
            wait_body_absent("当前模型尚未开始构建")
            ui_rule = browser_sse_state()
            assert ui_rule["marker"] == "same-page-marker"
            assert "当前模型尚未开始构建" not in ui_rule["body_excerpt"]
            detail_rule = detail(p01["project_ref"], p01["branch_ref"])
            hydrate_rule = hydrate(p01["project_ref"], p01["branch_ref"])
            item_rule = listing_item(p01["project_ref"])
            stage_rule = read_stage(p01["project_ref"], p01["branch_ref"])
            assert detail_rule["statusCode"] != "not_started"
            assert hydrate_rule["projectDetail"]["statusCode"] != "not_started"
            assert item_rule["statusCode"] == "not_started"  # list reads empty main
            assert stage(stage_rule, "how")["unlocked"] is False
            assert stage(stage_rule, "how")["hasContent"] is True
            screenshot("r2-01-rule-only-overview.png")
            record("r2_01", "rule_only", {
                "ui": ui_rule, "detail": detail_rule["statusCode"],
                "hydrate": hydrate_rule["projectDetail"]["statusCode"],
                "list_main": item_rule["statusCode"], "how_stage": stage(stage_rule, "how"),
                "db": db_state(p01["project_ref"], p01["branch_ref"]),
                "main_db": db_state(p01["project_ref"], p01["main_ref"]),
            })
            write("write_domain_rule", p01["project_ref"], p01["branch_ref"], None,
                  operation="delete", object_ref=f"domain_rule:{rule_uuid}")
            wait_body("当前模型尚未开始构建")
            assert detail(p01["project_ref"], p01["branch_ref"])["statusCode"] == "not_started"
            record("r2_01", "after_delete_last_rule", {
                "detail": detail(p01["project_ref"], p01["branch_ref"])["statusCode"],
                "hydrate": hydrate(p01["project_ref"], p01["branch_ref"])["projectDetail"]["statusCode"],
                "list_main": listing_item(p01["project_ref"])["statusCode"],
                "db": db_state(p01["project_ref"], p01["branch_ref"]),
            })

            # ============================================================
            # R2-02: live workspace stage/kano events and cursor
            # ============================================================
            p02 = make_project("R2-02 Live Sync")
            feature02, actor02 = write_what(p02["project_ref"], p02["branch_ref"])
            page.goto(f"{FRONTEND}/projects/{p02['project_ref']}/flow?branch={p02['branch_ref']}", wait_until="domcontentloaded")
            wait_nav("已锁定")
            arm_page()
            before_enter_how = db_state(p02["project_ref"], p02["branch_ref"])
            main_before = db_state(p02["project_ref"], p02["main_ref"])
            transition = owner.call("transition_project_stage", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "action": "enter_how", "force": False,
                "idempotency_key": f"round2-enter-how-{secrets.token_hex(4)}",
            })
            assert transition["ok"], transition
            wait_nav("已解锁，尚未开始")
            ui_enter_how = browser_sse_state()
            after_enter_how = db_state(p02["project_ref"], p02["branch_ref"])
            assert ui_enter_how["marker"] == "same-page-marker"
            assert ui_enter_how["url"].endswith(f"/flow?branch={p02['branch_ref']}")
            assert after_enter_how["ws"]["model_revision"] == before_enter_how["ws"]["model_revision"]
            assert after_enter_how["ws"]["activity_sequence"] == before_enter_how["ws"]["activity_sequence"] + 1
            assert any(e["event_type"] == "project.stage.transition" and e["requires_projection"] == 0
                       for e in after_enter_how["workspace_events"][len(before_enter_how["workspace_events"]):])
            screenshot("r2-02-enter-how-live.png")
            record("r2_02", "enter_how", {
                "before": before_enter_how, "after": after_enter_how, "ui": ui_enter_how,
                "mcp": transition["body"],
            })

            # Complete How with a real MCP flow + step + actor link.
            flow_ref = write("write_flow", p02["project_ref"], p02["branch_ref"], {
                "name": "Reserve pickup flow", "description": "Reserve then pick up",
                "features": [{"kind": "feature", "logical_uuid": feature02}],
            })
            flow_uuid = flow_ref.get("logical_uuid")
            assert flow_uuid, flow_ref
            step_result = owner.call("manage_flow_steps", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "flow_ref": f"flow:{flow_uuid}", "operation": "create",
                "fields": {"name": "Reserve pickup", "description": "Reserve and collect",
                           "step_type": "actorAction",
                           "actors": [{"kind": "actor", "logical_uuid": actor02}]},
                "expected_model_revision": revision(p02["project_ref"], p02["branch_ref"]),
                "idempotency_key": f"round2-flow-step-{secrets.token_hex(4)}",
            })
            assert step_result["ok"], step_result
            stage_how_ready = read_stage(p02["project_ref"], p02["branch_ref"])
            how_before_scope = stage(stage_how_ready, "how")
            assert how_before_scope["contentComplete"] is True, how_before_scope
            page.wait_for_timeout(1000)
            arm_page()
            before_enter_scope = db_state(p02["project_ref"], p02["branch_ref"])
            transition = owner.call("transition_project_stage", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "action": "enter_scope", "force": True,
                "idempotency_key": f"round2-enter-scope-{secrets.token_hex(4)}",
            })
            assert transition["ok"], transition
            wait_nav("已解锁，尚未开始")
            ui_enter_scope = browser_sse_state()
            after_enter_scope = db_state(p02["project_ref"], p02["branch_ref"])
            assert ui_enter_scope["marker"] == "same-page-marker"
            assert ui_enter_scope["url"].endswith(f"/flow?branch={p02['branch_ref']}")
            assert after_enter_scope["ws"]["model_revision"] == before_enter_scope["ws"]["model_revision"]
            assert after_enter_scope["ws"]["activity_sequence"] == before_enter_scope["ws"]["activity_sequence"] + 1
            assert any(e["event_type"] == "project.stage.transition" and e["requires_projection"] == 0
                       for e in after_enter_scope["workspace_events"][len(before_enter_scope["workspace_events"]):])
            screenshot("r2-02-enter-scope-live.png")
            record("r2_02", "enter_scope", {
                "before": before_enter_scope, "after": after_enter_scope, "ui": ui_enter_scope,
                "mcp": transition["body"], "how_stage": how_before_scope,
            })

            scope_decision = owner.call("update_feature_scope", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "feature_ref": f"feature:{feature02}",
                "fields": {"status": "current", "reason": "live probe scope decision"},
                "expected_model_revision": revision(p02["project_ref"], p02["branch_ref"]),
                "idempotency_key": f"round2-scope-{secrets.token_hex(4)}",
            })
            assert scope_decision["ok"], scope_decision
            page.goto(f"{FRONTEND}/projects/{p02['project_ref']}/scope?branch={p02['branch_ref']}", wait_until="domcontentloaded")
            wait_body("Reserve pickup")
            arm_page()
            before_skip = db_state(p02["project_ref"], p02["branch_ref"])
            skip = owner.call("set_scope_kano", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "status": "skipped",
                "idempotency_key": f"round2-skip-{secrets.token_hex(4)}",
            })
            assert skip["ok"], skip
            wait_body("已跳过 Kano 分析")
            ui_skip = browser_sse_state()
            after_skip = db_state(p02["project_ref"], p02["branch_ref"])
            assert ui_skip["marker"] == "same-page-marker"
            assert after_skip["ws"]["kano_status"] == "skipped"
            assert after_skip["ws"]["model_revision"] == before_skip["ws"]["model_revision"]
            assert after_skip["ws"]["activity_sequence"] == before_skip["ws"]["activity_sequence"] + 1
            assert any(e["event_type"] == "requirement.scope.kano.skip" and e["requires_projection"] == 0
                       for e in after_skip["workspace_events"][len(before_skip["workspace_events"]):])
            screenshot("r2-02-kano-skip-live.png")
            record("r2_02", "kano_skip", {
                "before": before_skip, "after": after_skip, "ui": ui_skip, "mcp": skip["body"],
            })

            arm_page()
            before_reset = db_state(p02["project_ref"], p02["branch_ref"])
            reset = owner.call("set_scope_kano", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "status": "missing",
                "idempotency_key": f"round2-reset-{secrets.token_hex(4)}",
            })
            assert reset["ok"], reset
            wait_body_absent("已跳过 Kano 分析")
            ui_reset = browser_sse_state()
            after_reset = db_state(p02["project_ref"], p02["branch_ref"])
            assert ui_reset["marker"] == "same-page-marker"
            assert after_reset["ws"]["kano_status"] == "missing"
            assert after_reset["ws"]["model_revision"] == before_reset["ws"]["model_revision"]
            assert after_reset["ws"]["activity_sequence"] == before_reset["ws"]["activity_sequence"] + 1
            assert any(e["event_type"] == "requirement.scope.kano.reset" and e["requires_projection"] == 0
                       for e in after_reset["workspace_events"][len(before_reset["workspace_events"]):])
            screenshot("r2-02-kano-reset-live.png")
            record("r2_02", "kano_reset", {
                "before": before_reset, "after": after_reset, "ui": ui_reset, "mcp": reset["body"],
            })

            # Same model revision, two cursor values (skip then reset). Old
            # cursor replays the reset activity; new cursor waits at latest.
            cursor_old = after_skip["cursor"]
            cursor_new = after_reset["cursor"]
            assert after_skip["ws"]["model_revision"] == after_reset["ws"]["model_revision"]
            old_cursor_read = sse_read_first_activity(p02["project_ref"], p02["branch_ref"], cursor_old)
            new_cursor_read = sse_read_first_activity(p02["project_ref"], p02["branch_ref"], cursor_new)
            assert old_cursor_read["event"] == "activity"
            assert old_cursor_read["data"]["cursor"] == cursor_new
            assert old_cursor_read["data"]["eventType"] == "requirement.scope.kano.reset"
            assert new_cursor_read["event"] == "ready"
            assert new_cursor_read["data"]["cursor"] == cursor_new
            assert read_stage(p02["project_ref"], p02["branch_ref"])["stages"][2]["statusCode"] in ("in_progress", "locked")
            record("r2_02", "same_revision_cross_cursor", {
                "old": cursor_old, "new": cursor_new,
                "model_revision": after_reset["ws"]["model_revision"],
                "old_cursor_read": old_cursor_read, "new_cursor_read": new_cursor_read,
                "latest_hydrate_cursor": hydrate(p02["project_ref"], p02["branch_ref"])["activityCursor"],
            })

            # enter_preview legal transition with Scope complete.
            skip_again = owner.call("set_scope_kano", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "status": "skipped",
                "idempotency_key": f"round2-skip2-{secrets.token_hex(4)}",
            })
            assert skip_again["ok"], skip_again
            wait_body("已跳过 Kano 分析")
            arm_page()
            before_preview = db_state(p02["project_ref"], p02["branch_ref"])
            transition = owner.call("transition_project_stage", {
                "project_ref": p02["project_ref"], "branch_ref": p02["branch_ref"],
                "action": "enter_preview", "force": True,
                "idempotency_key": f"round2-enter-preview-{secrets.token_hex(4)}",
            })
            assert transition["ok"], transition
            wait_nav_item_status("范围与交付", "已就绪")
            ui_preview = browser_sse_state()
            after_preview = db_state(p02["project_ref"], p02["branch_ref"])
            assert ui_preview["marker"] == "same-page-marker"
            assert after_preview["ws"]["model_revision"] == before_preview["ws"]["model_revision"]
            assert after_preview["ws"]["activity_sequence"] == before_preview["ws"]["activity_sequence"] + 1
            screenshot("r2-02-enter-preview-live.png")
            record("r2_02", "enter_preview", {
                "before": before_preview, "after": after_preview, "ui": ui_preview,
                "mcp": transition["body"],
            })
            main_after = db_state(p02["project_ref"], p02["main_ref"])
            assert main_after["ws"]["model_revision"] == main_before["ws"]["model_revision"]
            assert main_after["ws"]["activity_sequence"] == main_before["ws"]["activity_sequence"]
            assert main_after["ws"]["unlocked_stages"] == main_before["ws"]["unlocked_stages"]
            assert main_after["workspace_events"] == main_before["workspace_events"]
            record("r2_02", "branch_isolation", {"main_before": main_before, "main_after": main_after})

            # ============================================================
            # R2-03: Kano formal decision vs draft/generation lifecycle
            # ============================================================
            p03 = make_project("R2-03 Kano Lifecycle")
            feature03 = write("write_feature", p03["project_ref"], p03["branch_ref"], {
                "name": "Reserve pickup", "description": "pickup reservation capability",
            })
            feature03_uuid = feature03.get("logical_uuid")
            assert feature03_uuid, feature03

            def create_draft(project_ref, branch_ref) -> dict:
                r = api.post("/api/scope_generation_drafts", params={"branch": branch_ref},
                             json={"project_id": project_ref})
                return {"status": r.status_code, "body": r.json() if r.text else None}

            def draft_state(project_ref, branch_ref) -> dict:
                state = db_state(project_ref, branch_ref)
                with db_conn() as db:
                    rows = db.execute(
                        "select draft_id, payload, draft_type, owner_user_id, created_at, updated_at "
                        "from generative_drafts order by id asc"
                    ).fetchall()
                state["drafts"] = [dict(row) for row in rows]
                return state

            first_draft = create_draft(p03["project_ref"], p03["branch_ref"])
            assert first_draft["status"] == 200 and first_draft["body"].get("draftId"), first_draft
            first_draft_id = first_draft["body"]["draftId"]
            state_draft1 = draft_state(p03["project_ref"], p03["branch_ref"])
            assert state_draft1["ws"]["kano_status"] == "missing"
            assert state_draft1["ws"]["kano_generation_status"] == "draft_ready"
            skip03 = owner.call("set_scope_kano", {
                "project_ref": p03["project_ref"], "branch_ref": p03["branch_ref"],
                "status": "skipped",
                "idempotency_key": f"round2-03-skip-{secrets.token_hex(4)}",
            })
            assert skip03["ok"], skip03
            before_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            discard = api.delete(f"/api/scope_generation_drafts/{first_draft_id}")
            assert discard.status_code == 200, discard.text
            after_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_discard["ws"]["kano_status"] == "skipped"
            assert after_discard["ws"]["kano_generation_status"] is None
            assert after_discard["drafts"] == []
            page.goto(f"{FRONTEND}/projects/{p03['project_ref']}/scope?branch={p03['branch_ref']}", wait_until="domcontentloaded")
            wait_body("已跳过 Kano 分析")
            screenshot("r2-03-skipped-survives-draft-discard.png")
            record("r2_03", "old_draft_skip_discard", {
                "after_create": state_draft1, "before_discard": before_discard,
                "after_discard": after_discard,
                "scope_stage": stage(read_stage(p03["project_ref"], p03["branch_ref"]), "scope"),
                "ui": browser_sse_state(),
            })

            # skip -> new draft -> discard; two drafts, discard older only.
            second_draft = create_draft(p03["project_ref"], p03["branch_ref"])
            assert second_draft["status"] == 200, second_draft
            second_id = second_draft["body"]["draftId"]
            after_second = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_second["ws"]["kano_status"] == "skipped"
            assert after_second["ws"]["kano_generation_status"] == "draft_ready"
            discard2 = api.delete(f"/api/scope_generation_drafts/{second_id}")
            assert discard2.status_code == 200, discard2.text
            after_second_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_second_discard["ws"]["kano_status"] == "skipped"
            assert after_second_discard["ws"]["kano_generation_status"] is None
            assert after_second_discard["drafts"] == []
            record("r2_03", "skip_new_draft_discard", {
                "after_second": after_second, "after_second_discard": after_second_discard,
            })
            pair1 = create_draft(p03["project_ref"], p03["branch_ref"])
            pair2 = create_draft(p03["project_ref"], p03["branch_ref"])
            assert pair1["status"] == 200 and pair2["status"] == 200
            pair1_id, pair2_id = pair1["body"]["draftId"], pair2["body"]["draftId"]
            before_pair_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            assert before_pair_discard["ws"]["kano_status"] == "skipped"
            assert before_pair_discard["ws"]["kano_generation_draft_id"] == pair2_id
            assert len(before_pair_discard["drafts"]) == 2
            discard_older = api.delete(f"/api/scope_generation_drafts/{pair1_id}")
            assert discard_older.status_code == 200, discard_older.text
            after_older_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_older_discard["ws"]["kano_status"] == "skipped"
            assert after_older_discard["ws"]["kano_generation_status"] == "draft_ready"
            assert after_older_discard["ws"]["kano_generation_draft_id"] == pair2_id
            assert len(after_older_discard["drafts"]) == 1
            discard_newer = api.delete(f"/api/scope_generation_drafts/{pair2_id}")
            assert discard_newer.status_code == 200, discard_newer.text
            after_newer_discard = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_newer_discard["ws"]["kano_status"] == "skipped"
            assert after_newer_discard["ws"]["kano_generation_status"] is None
            assert after_newer_discard["drafts"] == []
            record("r2_03", "two_drafts_discard_one", {
                "before_pair_discard": before_pair_discard,
                "after_older_discard": after_older_discard,
                "after_newer_discard": after_newer_discard,
            })

            # Pause generation -> new formal skip while paused -> release old result.
            pre_pause_reset = owner.call("set_scope_kano", {
                "project_ref": p03["project_ref"], "branch_ref": p03["branch_ref"],
                "status": "missing",
                "idempotency_key": f"round2-03-pre-pause-reset-{secrets.token_hex(4)}",
            })
            assert pre_pause_reset["ok"], pre_pause_reset
            PAUSE_FILE.write_text("5", encoding="utf-8")
            paused_result: dict = {}
            def run_paused():
                with httpx.Client(base_url=BASE, trust_env=False, timeout=60.0, cookies=api.cookies) as bg:
                    response = bg.post("/api/scope_generation_drafts",
                                       params={"branch": p03["branch_ref"]},
                                       json={"project_id": p03["project_ref"]})
                    paused_result.update(status=response.status_code, body=response.json() if response.text else None)
            before_paused = draft_state(p03["project_ref"], p03["branch_ref"])
            thread = threading.Thread(target=run_paused, daemon=True)
            thread.start()
            generating_seen = None
            for _ in range(60):
                current = draft_state(p03["project_ref"], p03["branch_ref"])
                if current["ws"]["kano_generation_status"] == "generating":
                    generating_seen = current
                    break
                time.sleep(0.1)
            assert generating_seen is not None, "generation did not enter generating"
            assert generating_seen["ws"]["kano_status"] == "missing"
            during_skip = owner.call("set_scope_kano", {
                "project_ref": p03["project_ref"], "branch_ref": p03["branch_ref"],
                "status": "skipped",
                "idempotency_key": f"round2-03-paused-skip-{secrets.token_hex(4)}",
            })
            assert during_skip["ok"], during_skip
            thread.join(timeout=20)
            assert paused_result.get("status") == 200, paused_result
            PAUSE_FILE.unlink(missing_ok=True)
            after_paused = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_paused["ws"]["kano_status"] == "skipped"
            assert after_paused["ws"]["kano_generation_status"] == "draft_ready"
            assert after_paused["ws"]["kano_generation_run_id"] is None
            assert after_paused["ws"]["model_revision"] == before_paused["ws"]["model_revision"]
            assert any(d["draft_id"] == paused_result["body"]["draftId"] for d in after_paused["drafts"])
            record("r2_03", "paused_then_skip_release", {
                "generating_seen": generating_seen, "during_skip": during_skip["body"],
                "paused_result": paused_result, "after_release": after_paused,
            })

            # Formal adoption, then regenerate failure keeps formal generated.
            adopt_me = create_draft(p03["project_ref"], p03["branch_ref"])
            assert adopt_me["status"] == 200, adopt_me
            adopt_id = adopt_me["body"]["draftId"]
            confirm = api.post(f"/api/scope_generation_drafts/{adopt_id}/confirm",
                               params={"branch": p03["branch_ref"]},
                               headers={"X-Model-Revision": str(revision(p03["project_ref"], p03["branch_ref"]))})
            assert confirm.status_code == 200, confirm.text
            after_confirm = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_confirm["ws"]["kano_status"] == "generated"
            assert after_confirm["ws"]["kano_generation_status"] is None
            regen_me = create_draft(p03["project_ref"], p03["branch_ref"])
            assert regen_me["status"] == 200, regen_me
            regen_id = regen_me["body"]["draftId"]
            before_regen_fail = draft_state(p03["project_ref"], p03["branch_ref"])
            FAIL_FILE.write_text("1", encoding="utf-8")
            regen_fail = api.post(f"/api/scope_generation_drafts/{regen_id}/regenerate",
                                  params={"branch": p03["branch_ref"]}, json={"user_feedback": "retry"})
            FAIL_FILE.unlink(missing_ok=True)
            after_regen_fail = draft_state(p03["project_ref"], p03["branch_ref"])
            assert after_regen_fail["ws"]["kano_status"] == "generated"
            assert after_regen_fail["ws"]["kano_generation_status"] == "failed"
            assert after_regen_fail["ws"]["model_revision"] == before_regen_fail["ws"]["model_revision"]
            assert any(d["draft_id"] == regen_id for d in after_regen_fail["drafts"])
            assert stage(read_stage(p03["project_ref"], p03["branch_ref"]), "scope")["analysisStatus"]["status"] == "failed"
            record("r2_03", "adopted_regenerate_fail", {
                "confirm": confirm.json(), "after_confirm": after_confirm,
                "regenerate_status": regen_fail.status_code,
                "before_failure": before_regen_fail, "after_failure": after_regen_fail,
                "scope_stage": stage(read_stage(p03["project_ref"], p03["branch_ref"]), "scope"),
            })

            # Cross-branch and viewer denial for draft mutation.
            viewer_email = f"round2-viewer-{secrets.token_hex(3)}@example.test"
            viewer_api = httpx.Client(base_url=BASE, trust_env=False, timeout=60.0)
            assert viewer_api.post("/api/auth/register", json={"email": viewer_email, "password": PASSWORD}).status_code == 200
            assert viewer_api.post("/api/auth/login", json={"email": viewer_email, "password": PASSWORD}).status_code == 200
            member = api.post(f"/api/projects/{p03['project_ref']}/members",
                              json={"email": viewer_email, "role": "viewer"})
            assert member.status_code in (200, 201), member.text
            viewer_regen = viewer_api.post(f"/api/scope_generation_drafts/{regen_id}/regenerate",
                                           params={"branch": p03["branch_ref"]}, json={})
            viewer_discard = viewer_api.delete(f"/api/scope_generation_drafts/{regen_id}")
            assert viewer_regen.status_code == 403, viewer_regen.text
            assert viewer_discard.status_code == 403, viewer_discard.text
            main03 = db_state(p03["project_ref"], p03["main_ref"])
            assert main03["ws"]["kano_status"] == "missing"
            assert main03["ws"]["kano_generation_status"] is None
            record("r2_03", "cross_branch_and_viewer", {
                "viewer_regenerate_status": viewer_regen.status_code,
                "viewer_discard_status": viewer_discard.status_code,
                "task_state": db_state(p03["project_ref"], p03["branch_ref"]),
                "main_state": main03,
            })

            # ============================================================
            # R2-04: formal Scope candidate generation -> preview -> accept/discard
            # ============================================================
            p04 = make_project("R2-04 Scope Candidate")
            feature04 = write("write_feature", p04["project_ref"], p04["branch_ref"], {
                "name": "Reserve pickup", "description": "pickup reservation capability",
            })
            assert feature04.get("logical_uuid"), feature04
            before_candidate = db_state(p04["project_ref"], p04["branch_ref"])
            group_response = api.post("/api/generation_choice_groups",
                                      params={"branch": p04["branch_ref"]},
                                      json={"project_id": p04["project_ref"],
                                            "generation_type": "scope", "candidate_count": 1})
            assert group_response.status_code == 200, group_response.text
            group = group_response.json()
            assert group["status"] == "open", group
            assert group["successCount"] >= 1, group
            assert group["failureCount"] == 0, group
            choice = group["choices"][0]
            assert choice["status"] == "candidate", choice
            assert choice["applyMode"] == "draft_payload"
            assert choice["payload"]["scopes"], choice
            assert choice["preview"]["scope_count"] >= 1, choice
            group_id = group["id"]
            choice_id = choice["id"]
            queried = api.get(f"/api/projects/{p04['project_ref']}/choice_groups/{group_id}",
                              params={"branch": p04["branch_ref"]})
            assert queried.status_code == 200, queried.text
            assert queried.json()["successCount"] == group["successCount"]
            after_candidate = db_state(p04["project_ref"], p04["branch_ref"])
            assert after_candidate["counts"]["feature_scopes"] == 0
            assert after_candidate["ws"]["kano_status"] == before_candidate["ws"]["kano_status"] == "missing"
            assert after_candidate["ws"]["unlocked_stages"] == before_candidate["ws"]["unlocked_stages"]
            record("r2_04", "candidate_generated", {
                "group": group, "queried": queried.json(),
                "before": before_candidate, "after": after_candidate,
            })
            page.goto(f"{FRONTEND}/projects/{p04['project_ref']}/overview?branch={p04['branch_ref']}", wait_until="domcontentloaded")
            wait_body("范围分析方案决策")
            arm_page()
            page.locator("button").filter(has_text="范围分析方案决策").first.click()
            wait_body("采纳当前选中方案")
            preview_ui = browser_sse_state()
            assert "采纳当前选中方案" in preview_ui["body_excerpt"]
            screenshot("r2-04-candidate-preview.png")
            record("r2_04", "preview_ui", {"ui": preview_ui, "choice": choice})
            page.get_by_role("button", name="采纳当前选中方案").first.click()
            wait_body_absent("采纳当前选中方案")
            wait_body_absent("范围分析方案决策")
            accepted_ui = browser_sse_state()
            assert accepted_ui["marker"] == "same-page-marker"
            assert accepted_ui["url"].endswith(f"/overview?branch={p04['branch_ref']}")
            after_accept = db_state(p04["project_ref"], p04["branch_ref"])
            assert after_accept["counts"]["feature_scopes"] == 1
            assert after_accept["ws"]["kano_status"] == "generated"
            assert after_accept["ws"]["unlocked_stages"] == before_candidate["ws"]["unlocked_stages"]
            scope_after_accept = stage(read_stage(p04["project_ref"], p04["branch_ref"]), "scope")
            assert scope_after_accept["hasContent"] is True
            assert scope_after_accept["contentComplete"] is True, scope_after_accept
            assert scope_after_accept["unlocked"] is False
            screenshot("r2-04-accepted-live.png")
            record("r2_04", "accepted", {
                "via": "browser_ui", "ui": accepted_ui,
                "after": after_accept, "scope_stage": scope_after_accept,
            })

            # Discard path while a formal decision already exists: candidate
            # generation and discard must not overwrite formal Kano or unlock.
            formal_skip = owner.call("set_scope_kano", {
                "project_ref": p04["project_ref"], "branch_ref": p04["branch_ref"],
                "status": "skipped",
                "idempotency_key": f"round2-04-skip-{secrets.token_hex(4)}",
            })
            assert formal_skip["ok"], formal_skip
            before_discard_group = db_state(p04["project_ref"], p04["branch_ref"])
            group2_response = api.post("/api/generation_choice_groups",
                                       params={"branch": p04["branch_ref"]},
                                       json={"project_id": p04["project_ref"],
                                             "generation_type": "scope", "candidate_count": 1})
            assert group2_response.status_code == 200, group2_response.text
            group2 = group2_response.json()
            assert group2["status"] == "open" and group2["successCount"] >= 1, group2
            after_group2 = db_state(p04["project_ref"], p04["branch_ref"])
            assert after_group2["ws"]["kano_status"] == "skipped"
            assert after_group2["counts"]["feature_scopes"] == before_discard_group["counts"]["feature_scopes"]
            time.sleep(0.2)
            wait_body("范围分析方案决策")
            arm_page()
            page.locator("button").filter(has_text="范围分析方案决策").first.click()
            wait_body("采纳当前选中方案")
            screenshot("r2-04-discard-preview.png")
            page.get_by_role("button", name="丢弃全部方案").first.click()
            wait_body_absent("丢弃全部方案")
            wait_body_absent("范围分析方案决策")
            discard_check = api.get(
                f"/api/projects/{p04['project_ref']}/choice_groups/{group2['id']}",
                params={"branch": p04["branch_ref"]},
            )
            assert discard_check.status_code == 200, discard_check.text
            assert discard_check.json()["status"] in ("discarded", "resolved")
            discard_ui = browser_sse_state()
            after_discard_group = db_state(p04["project_ref"], p04["branch_ref"])
            assert discard_ui["marker"] == "same-page-marker"
            assert after_discard_group["ws"]["kano_status"] == "skipped"
            assert after_discard_group["counts"]["feature_scopes"] == before_discard_group["counts"]["feature_scopes"]
            assert after_discard_group["ws"]["unlocked_stages"] == before_discard_group["ws"]["unlocked_stages"]
            assert stage(read_stage(p04["project_ref"], p04["branch_ref"]), "scope")["unlocked"] is False
            screenshot("r2-04-discarded-live.png")
            record("r2_04", "discarded", {
                "group2": group2, "after_group2": after_group2,
                "via": "browser_ui", "discard_check": discard_check.json(), "ui": discard_ui,
                "after_discard": after_discard_group,
                "scope_stage": stage(read_stage(p04["project_ref"], p04["branch_ref"]), "scope"),
            })

            evidence["browser_logs"] = browser_logs[-200:]
            (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            (OUT / "browser.log").write_text("\n".join(browser_logs), encoding="utf-8")
            print(json.dumps({"run_dir": str(OUT), "result": "ok"}, ensure_ascii=False))
    finally:
        for obj in (owner, viewer_api, other_viewer_api):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass
        for proc in (frontend, backend):
            if proc is not None:
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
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
