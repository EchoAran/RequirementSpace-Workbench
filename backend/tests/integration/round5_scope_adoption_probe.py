"""Round 5 real Scope draft adoption/head/ownership/replay probe.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/round5_scope_adoption_probe.py

The evidence directory is always a fresh timestamped directory under
ROUND2_EVIDENCE_ROOT (default: E:/CodexTemp/RequirementSpace-Workbench/
progress_r3_evidence_20261222). A fresh SQLite database and backend port are
used. Only the scope/Kano model outputs are controlled.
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
    "E:/CodexTemp/RequirementSpace-Workbench/progress_r5_evidence_20261222",
))
OUT = EVIDENCE_ROOT / (
    "round5-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = 53941
FRONTEND_PORT = 51641
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND = f"http://127.0.0.1:{FRONTEND_PORT}"
EMAIL = "round2-probe@example.test"
PASSWORD = "round2-probe-password"
PAUSE_FILE = OUT / "pause.flag"
FAIL_FILE = OUT / "fail.flag"
DUPLICATE_FILE = OUT / "duplicate.flag"
FAIL_STRATEGY_FILE = OUT / "fail-strategy.flag"

SERVER_CODE = r'''import asyncio, hashlib, os, time, uvicorn
from pathlib import Path
from backend.main import app
from backend.integration.skill_backed_services.scope_generation_service import BackendLLMKanoSkill
from backend.core.generators.scopes_generator import ScopesGenerator
pause_file = os.environ.get("KANO_PROBE_PAUSE_FILE")
fail_file = os.environ.get("KANO_PROBE_FAIL_FILE")
duplicate_file = os.environ.get("KANO_PROBE_DUPLICATE_FILE")
fail_strategy_file = os.environ.get("KANO_PROBE_FAIL_STRATEGY_FILE")
async def fake_scope_generate(self, generator_input):
    if fail_file and os.path.exists(fail_file):
        raise RuntimeError("synthetic scope model failure")
    if pause_file and os.path.exists(pause_file):
        await asyncio.sleep(float(Path(pause_file).read_text() or "5"))
    feedback = getattr(generator_input, "user_feedback", "") or ""
    if fail_strategy_file and os.path.exists(fail_strategy_file):
        fail_marker = Path(fail_strategy_file).read_text(encoding="utf-8").strip()
        if fail_marker and fail_marker in feedback:
            raise RuntimeError("synthetic single-candidate scope model failure")
    if duplicate_file and os.path.exists(duplicate_file):
        tag = "duplicate-output"
    else:
        tag = hashlib.sha256(feedback.encode("utf-8")).hexdigest()[:12]
    scopes = []
    for feature in getattr(generator_input, "features", []) or []:
        fid = getattr(feature, "featureId", None) or getattr(feature, "feature_id", None)
        scopes.append({"feature_id": fid, "scope_status": "current", "reason": f"synthetic scope output {tag}"})
    return {"scopes": scopes}
ScopesGenerator.generate = fake_scope_generate
def fake_analyze(self, requirement_text, feature_tree):
    if fail_file and os.path.exists(fail_file):
        raise RuntimeError("synthetic Kano model failure")
    if pause_file and os.path.exists(pause_file):
        time.sleep(float(Path(pause_file).read_text() or "5"))
    if fail_strategy_file and os.path.exists(fail_strategy_file):
        fail_marker = Path(fail_strategy_file).read_text(encoding="utf-8").strip()
        if fail_marker and fail_marker in requirement_text:
            raise ValueError("synthetic single-candidate validation failure")
    if duplicate_file and os.path.exists(duplicate_file):
        strategy = "duplicate"
    elif "全面版" in requirement_text:
        strategy = "comprehensive"
    elif "精简版" in requirement_text:
        strategy = "minimal"
    elif "风控版" in requirement_text:
        strategy = "risk_averse"
    elif "流程优先版" in requirement_text:
        strategy = "workflow_first"
    else:
        strategy = "balanced"
    results = []
    for index, feature in enumerate(feature_tree.get("features", [])):
        category, better, worse = "O", 0.8, -0.7
        if strategy == "comprehensive":
            category, better, worse = "A", 0.5, -0.4
        elif strategy == "minimal":
            category, better, worse = "R", 0.2, -0.2
        elif strategy == "risk_averse":
            category, better, worse = ("O", 0.8, -0.7) if index % 2 == 0 else ("A", 0.5, -0.4)
        elif strategy == "workflow_first":
            category, better, worse = ("R", 0.2, -0.2) if index % 2 == 0 else ("O", 0.8, -0.7)
        results.append({
            "feature": feature["name"], "kano_category": category,
            "kano_category_name": "Performance",
            "better_worse": {"Better": better, "Worse": worse},
            "reason_summary": {"functional_viewpoint": "it helps"},
            "satisfaction_distribution": {"functional": {}, "dysfunctional": {}},
        })
    return {"participant_count": 5, "results": results}
BackendLLMKanoSkill.analyze = fake_analyze
uvicorn.run(app, host="127.0.0.1", port=int(os.environ["ROUND2_BACKEND_PORT"]), log_level="warning")
'''


def issue_token(api, client_id, redirect_uri, audience="mcp"):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": " ".join(ALL_SCOPES), "state": "round2",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": f"{BASE}/{audience}",
    }
    decision = api.post("/api/oauth/authorization-decision", json={
        **params, "decision": "approve", "grantedScopes": ALL_SCOPES,
        "projectAccessMode": "all", "projectIds": [],
    })
    assert decision.status_code == 200, decision.text
    code = parse_qs(urlparse(decision.json()["redirectTo"]).query)["code"][0]
    exchange = api.post("/oauth/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{BASE}/{audience}",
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
        "KANO_PROBE_DUPLICATE_FILE": str(DUPLICATE_FILE),
        "KANO_PROBE_FAIL_STRATEGY_FILE": str(FAIL_STRATEGY_FILE),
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


            def call(client, tool, args):
                try:
                    a = client.call(tool, args)
                    return {'ok': a.get('ok'), 'body': a.get('body'), 'text': str(a.get('content_texts', ''))[:340]}
                except Exception as exc:
                    return {'ok': False, 'exc': type(exc).__name__}

            def fixture(tag):
                p = make_project("R5 " + tag)
                write("write_feature", p['project_ref'], p['branch_ref'], {
                    'name': 'R5 feature ' + tag,
                    'description': 'adoption fixture ' + tag,
                })
                return p['project_ref'], p['branch_ref']

            def create_draft(pr, br, client=None):
                c = client or api
                r = c.post('/api/scope_generation_drafts', params={'branch': br}, json={'project_id': pr})
                return {'status': r.status_code, 'body': r.json() if r.text else None}

            def state(pr, br):
                s = db_state(pr, br)
                with db_conn() as db:
                    project_id = s['ws']['project_id']
                    ws_id = s['ws']['id']
                    rows = db.execute(
                        "select draft_id, owner_user_id, draft_type, payload, created_at, updated_at "
                        "from generative_drafts where project_id=? order by id asc",
                        (project_id,),
                    ).fetchall()
                    drafts = [dict(row) for row in rows]
                    head = db.execute(
                        "select head_commit_id from requirement_branches where public_id=?",
                        (br,),
                    ).fetchone()[0]
                    scopes = db.execute(
                        "select count(*) from feature_scopes where workspace_id=?",
                        (ws_id,),
                    ).fetchone()[0]
                    receipts = db.execute("select count(*) from operation_receipts").fetchone()[0]
                    activity_rows = db.execute(
                        "select sequence, event_type, actor_user_id, requires_projection "
                        "from activity_events where scope_type='workspace' and scope_id=? order by sequence",
                        (ws_id,),
                    ).fetchall()
                    audit_rows = db.execute(
                        "select count(*) from audit_logs where project_id=?",
                        (project_id,),
                    ).fetchone()[0]
                return {
                    'ws': s['ws'],
                    'head': head,
                    'drafts': drafts,
                    'counts': s['counts'],
                    'feature_scopes': scopes,
                    'receipts': receipts,
                    'audit_logs': audit_rows,
                    'workspace_events': [dict(row) for row in activity_rows],
                }

            def create_commit(pr, br, label):
                before = state(pr, br)
                res = owner.call('create_commit', {
                    'project_ref': pr, 'branch_ref': br, 'message': label,
                    'expected_model_revision': before['ws']['model_revision'],
                    'idempotency_key': f'r5-commit-{secrets.token_hex(8)}',
                })
                assert res['ok'], res
                return before, state(pr, br)

            def new_user_participant(prefix, pr, role):
                email = f"r5-{prefix.lower()}-{secrets.token_hex(3)}@example.test"
                c = httpx.Client(base_url=BASE, trust_env=False, timeout=60.0)
                for op in ('register', 'login'):
                    assert c.post('/api/auth/' + op, json={'email': email, 'password': PASSWORD}).status_code == 200
                assert c.put('/api/account/llm-config', json={
                    'api_url': BASE + '/local-synthetic', 'api_key': 'test-only', 'model_name': 'test',
                }).status_code == 200
                added = api.post(f'/api/projects/{pr}/members', json={'email': email, 'role': role})
                assert added.status_code in (200, 201), added.text
                member = added.json()
                mcp = MCPCaller(BASE, issue_token(c, client_id, redirect_uri))
                return c, member, mcp

            def transfer(pr, br, user_id):
                r = owner.call('transfer_branch_responsibility', {
                    'project_ref': pr, 'branch_ref': br, 'responsible_user_id': user_id,
                    'idempotency_key': f'r5-transfer-{secrets.token_hex(8)}',
                })
                assert r['ok'], r

            def http_confirm(client, pr, br, draft_id, revision, key, branch=None):
                return client.post(
                    '/api/scope_generation_drafts/' + draft_id + '/confirm',
                    params={'branch': branch if branch is not None else br},
                    headers={'X-Model-Revision': str(revision), 'Idempotency-Key': key},
                )

            def mcp_confirm(client, pr, br, draft_id, revision, key, branch=None):
                return call(client, 'confirm_generation_draft', {
                    'kind': 'scope', 'project_ref': pr,
                    'branch_ref': branch if branch is not None else br,
                    'draft_id': draft_id, 'expected_model_revision': revision,
                    'idempotency_key': key,
                })

            def error_of(result):
                return (result.get('body') or {}).get('error') or {}

            def make_other_branch(pr, source_ref, label):
                res = owner.call('create_branch', {
                    'project_ref': pr, 'name': label,
                    'source_branch_public_id': source_ref,
                    'idempotency_key': f'r5-branch-{secrets.token_hex(8)}',
                })
                assert res['ok'], res
                return res['body']['branch_ref']

            # 1) Old HEAD, owner, HTTP first then MCP; two independent HEAD advances.
            pr_a, br_a = fixture('A')
            draft_a = create_draft(pr_a, br_a)['body']['draftId']
            create_commit(pr_a, br_a, 'R5 A advance 1')
            pre_a = state(pr_a, br_a)
            rev_a = pre_a['ws']['model_revision']
            h_a = http_confirm(api, pr_a, br_a, draft_a, rev_a, 'r5-a-http-' + secrets.token_hex(8))
            post_ha = state(pr_a, br_a)
            assert h_a.status_code == 409 and h_a.json().get('detail') == 'branch_drift_detected', h_a.text
            assert post_ha == pre_a
            m_a = mcp_confirm(owner, pr_a, br_a, draft_a, rev_a, 'r5-a-mcp-' + secrets.token_hex(8))
            post_ma = state(pr_a, br_a)
            assert not m_a['ok'] and error_of(m_a).get('status') == 409 and error_of(m_a).get('code') == 'branch_drift_detected', m_a
            assert post_ma == pre_a
            create_commit(pr_a, br_a, 'R5 A advance 2')
            pre_a2 = state(pr_a, br_a)
            rev_a2 = pre_a2['ws']['model_revision']
            h_a2 = http_confirm(api, pr_a, br_a, draft_a, rev_a2, 'r5-a2-http-' + secrets.token_hex(8))
            assert h_a2.status_code == 409 and h_a2.json().get('detail') == 'branch_drift_detected', h_a2.text
            assert state(pr_a, br_a) == pre_a2
            m_a2 = mcp_confirm(owner, pr_a, br_a, draft_a, rev_a2, 'r5-a2-mcp-' + secrets.token_hex(8))
            assert not m_a2['ok'] and error_of(m_a2).get('status') == 409 and error_of(m_a2).get('code') == 'branch_drift_detected', m_a2
            assert state(pr_a, br_a) == pre_a2
            record('r5_head', 'owner_http_then_mcp_two_advances', {
                'draft': draft_a,
                'initial_draft_head': json.loads(pre_a['drafts'][-1]['payload'])['head_commit_id'],
                'after_first_commit': {'head': pre_a['head'], 'model_revision': rev_a},
                'after_second_commit': {'head': pre_a2['head'], 'model_revision': rev_a2},
                'http_1': {'status': h_a.status_code, 'detail': h_a.json().get('detail')},
                'mcp_1': error_of(m_a),
                'http_2': {'status': h_a2.status_code, 'detail': h_a2.json().get('detail')},
                'mcp_2': error_of(m_a2),
                'no_side_effects': post_ha == pre_a and post_ma == pre_a and state(pr_a, br_a) == pre_a2,
            })

            # 2) Old HEAD, owner, MCP first then HTTP (independent fixture).
            pr_b, br_b = fixture('B')
            draft_b = create_draft(pr_b, br_b)['body']['draftId']
            create_commit(pr_b, br_b, 'R5 B advance')
            pre_b = state(pr_b, br_b)
            rev_b = pre_b['ws']['model_revision']
            m_b = mcp_confirm(owner, pr_b, br_b, draft_b, rev_b, 'r5-b-mcp-' + secrets.token_hex(8))
            assert not m_b['ok'] and error_of(m_b).get('status') == 409 and error_of(m_b).get('code') == 'branch_drift_detected', m_b
            assert state(pr_b, br_b) == pre_b
            h_b = http_confirm(api, pr_b, br_b, draft_b, rev_b, 'r5-b-http-' + secrets.token_hex(8))
            assert h_b.status_code == 409 and h_b.json().get('detail') == 'branch_drift_detected', h_b.text
            assert state(pr_b, br_b) == pre_b
            record('r5_head', 'owner_mcp_then_http', {
                'mcp': error_of(m_b),
                'http': {'status': h_b.status_code, 'detail': h_b.json().get('detail')},
                'draft_head': json.loads(pre_b['drafts'][-1]['payload'])['head_commit_id'],
                'current_head': pre_b['head'],
                'no_side_effects': True,
            })

            # 3) Current HEAD owner adoption success: HTTP and MCP independent fixtures.
            def assert_owner_success(label, mode):
                pr, br = fixture(label)
                draft = create_draft(pr, br)['body']['draftId']
                pre = state(pr, br)
                rev = pre['ws']['model_revision']
                key = f'r5-{label}-{secrets.token_hex(8)}'
                if mode == 'http':
                    r = http_confirm(api, pr, br, draft, rev, key)
                    assert r.status_code == 200, r.text
                    response = r.json()
                    response_kind = 'http'
                else:
                    r = mcp_confirm(owner, pr, br, draft, rev, key)
                    assert r['ok'], r
                    response = r['body']
                    response_kind = 'mcp'
                post = state(pr, br)
                assert all(d['draft_id'] != draft for d in post['drafts'])
                assert post['feature_scopes'] == pre['feature_scopes'] + 1
                assert post['ws']['kano_status'] == 'generated'
                assert post['ws']['model_revision'] == rev + 1
                assert post['head'] == pre['head']
                assert post['audit_logs'] > pre['audit_logs']
                assert post['receipts'] > pre['receipts']
                assert post['counts']['activity_events'] > pre['counts']['activity_events']
                record('r5_success', label, {
                    'mode': mode, 'draft': draft,
                    'before': pre, 'after': post, 'response': response,
                })
                return pr, br, draft, pre, rev, key, post

            pr_c, br_c, draft_c, pre_c, rev_c, key_c, post_c = assert_owner_success('C', 'http')
            pr_d, br_d, draft_d, pre_d, rev_d, key_d, post_d = assert_owner_success('D', 'mcp')

            # 4) Old model revision while HEAD is current: both entrances reject, no side effects.
            pr_g, br_g = fixture('G')
            draft_g = create_draft(pr_g, br_g)['body']['draftId']
            pre_g = state(pr_g, br_g)
            stale_g = pre_g['ws']['model_revision'] - 1
            assert stale_g >= 1
            h_g = http_confirm(api, pr_g, br_g, draft_g, stale_g, 'r5-g-http-' + secrets.token_hex(8))
            assert h_g.status_code >= 400, h_g.text
            assert state(pr_g, br_g) == pre_g
            m_g = mcp_confirm(owner, pr_g, br_g, draft_g, stale_g, 'r5-g-mcp-' + secrets.token_hex(8))
            assert not m_g['ok'], m_g
            assert state(pr_g, br_g) == pre_g
            record('r5_revision', 'old_revision_current_head', {
                'http': {'status': h_g.status_code, 'detail': h_g.json().get('detail')},
                'mcp': error_of(m_g),
                'draft_head': json.loads(pre_g['drafts'][-1]['payload'])['head_commit_id'],
                'current_head': pre_g['head'],
                'current_revision': pre_g['ws']['model_revision'],
                'no_side_effects': True,
            })

            # 5) Wrong branch: source workspace/HEAD derived from draft; both reject.
            pr_h, br_h = fixture('H')
            draft_h = create_draft(pr_h, br_h)['body']['draftId']
            other_br_h = make_other_branch(pr_h, br_h, 'r5-other-branch')
            pre_h = state(pr_h, br_h)
            rev_h = pre_h['ws']['model_revision']
            h_h = http_confirm(api, pr_h, br_h, draft_h, rev_h, 'r5-h-http-' + secrets.token_hex(8), branch=other_br_h)
            assert h_h.status_code == 400 and h_h.json().get('detail') == 'draft_branch_mismatch', h_h.text
            assert state(pr_h, br_h) == pre_h
            m_h = mcp_confirm(owner, pr_h, br_h, draft_h, rev_h, 'r5-h-mcp-' + secrets.token_hex(8), branch=other_br_h)
            assert not m_h['ok'] and error_of(m_h).get('status') == 400 and error_of(m_h).get('code') == 'draft_branch_mismatch', m_h
            assert state(pr_h, br_h) == pre_h
            record('r5_branch', 'wrong_branch', {
                'http': {'status': h_h.status_code, 'detail': h_h.json().get('detail')},
                'mcp': error_of(m_h), 'no_side_effects': True,
            })

            # Helpers for editor-owned branches / cross-user / responsibility.
            def editor_fixture(label):
                pr, br = fixture(label)
                editor, member, editor_mcp = new_user_participant(label, pr, 'editor')
                transfer(pr, br, member['userId'])
                draft = create_draft(pr, br, editor)['body']['draftId']
                return pr, br, editor, member, editor_mcp, draft

            # 6) Editor self adoption succeeds via HTTP (fresh fixture).
            pr_e, br_e, editor_e, member_e, editor_mcp_e, draft_e = editor_fixture('E')
            pre_e = state(pr_e, br_e)
            rev_e = pre_e['ws']['model_revision']
            h_e = http_confirm(editor_e, pr_e, br_e, draft_e, rev_e, 'r5-e-http-' + secrets.token_hex(8))
            assert h_e.status_code == 200, h_e.text
            post_e = state(pr_e, br_e)
            assert all(d['draft_id'] != draft_e for d in post_e['drafts'])
            assert post_e['feature_scopes'] == pre_e['feature_scopes'] + 1
            assert post_e['ws']['kano_status'] == 'generated'
            assert post_e['ws']['model_revision'] == rev_e + 1
            record('r5_success', 'editor_self_http', {'draft': draft_e, 'response': h_e.json(), 'before': pre_e, 'after': post_e})

            # 7) Editor self adoption succeeds via MCP; owner non-holder denied both ends before it.
            pr_f, br_f, editor_f, member_f, editor_mcp_f, draft_f = editor_fixture('F')
            pre_f = state(pr_f, br_f)
            rev_f = pre_f['ws']['model_revision']
            owner_h_f = http_confirm(api, pr_f, br_f, draft_f, rev_f, 'r5-f-owner-http-' + secrets.token_hex(8))
            owner_m_f = mcp_confirm(owner, pr_f, br_f, draft_f, rev_f, 'r5-f-owner-mcp-' + secrets.token_hex(8))
            assert owner_h_f.status_code == 403 and owner_h_f.json().get('detail') == 'draft_not_owned', owner_h_f.text
            assert not owner_m_f['ok'] and error_of(owner_m_f).get('status') == 403 and error_of(owner_m_f).get('code') == 'draft_not_owned', owner_m_f
            assert state(pr_f, br_f) == pre_f
            m_f = mcp_confirm(editor_mcp_f, pr_f, br_f, draft_f, rev_f, 'r5-f-editor-mcp-' + secrets.token_hex(8))
            assert m_f['ok'], m_f
            post_f = state(pr_f, br_f)
            assert all(d['draft_id'] != draft_f for d in post_f['drafts'])
            assert post_f['feature_scopes'] == pre_f['feature_scopes'] + 1
            assert post_f['ws']['kano_status'] == 'generated'
            assert post_f['ws']['model_revision'] == rev_f + 1
            record('r5_success', 'editor_self_mcp_owner_denied', {
                'owner_http': {'status': owner_h_f.status_code, 'detail': owner_h_f.json().get('detail')},
                'owner_mcp': error_of(owner_m_f),
                'editor_mcp_response': m_f['body'],
                'before': pre_f, 'after': post_f,
            })

            # 8) Branch responsibility transferred away: draft holder no longer writable; both reject.
            pr_i, br_i, editor_i, member_i, editor_mcp_i, draft_i = editor_fixture('I')
            second_i, second_member_i, second_mcp_i = new_user_participant('i2', pr_i, 'editor')
            transfer(pr_i, br_i, second_member_i['userId'])
            pre_i = state(pr_i, br_i)
            rev_i = pre_i['ws']['model_revision']
            h_i = http_confirm(editor_i, pr_i, br_i, draft_i, rev_i, 'r5-i-http-' + secrets.token_hex(8))
            m_i = mcp_confirm(editor_mcp_i, pr_i, br_i, draft_i, rev_i, 'r5-i-mcp-' + secrets.token_hex(8))
            assert h_i.status_code == 403 and h_i.json().get('detail') == 'branch_read_only', h_i.text
            assert not m_i['ok'] and error_of(m_i).get('status') == 403 and error_of(m_i).get('code') == 'branch_read_only', m_i
            assert state(pr_i, br_i) == pre_i
            record('r5_denied', 'responsibility_transferred', {
                'http': {'status': h_i.status_code, 'detail': h_i.json().get('detail')},
                'mcp': error_of(m_i), 'no_side_effects': True,
            })

            # 9) HTTP success then same-key MCP replay; permission change rejects replay.
            pr_k, br_k, editor_k, member_k, editor_mcp_k, draft_k = editor_fixture('K')
            pre_k = state(pr_k, br_k)
            rev_k = pre_k['ws']['model_revision']
            key_k = 'r5-k-key-' + secrets.token_hex(8)
            h_k = http_confirm(editor_k, pr_k, br_k, draft_k, rev_k, key_k)
            assert h_k.status_code == 200, h_k.text
            post_k = state(pr_k, br_k)
            replay_mcp_k = mcp_confirm(editor_mcp_k, pr_k, br_k, draft_k, rev_k, key_k)
            assert replay_mcp_k['ok'], replay_mcp_k
            state_replay_k = state(pr_k, br_k)
            assert state_replay_k == post_k
            record('r5_replay', 'http_then_mcp_same_key', {
                'http_response': h_k.json(),
                'mcp_replay_response': replay_mcp_k['body'],
                'after_first': post_k, 'after_replay': state_replay_k,
                'no_new_writes': state_replay_k == post_k,
            })
            second_k, second_member_k, _ = new_user_participant('k2', pr_k, 'editor')
            transfer(pr_k, br_k, second_member_k['userId'])
            after_perm_k = state(pr_k, br_k)
            mcp_replay_denied_k = mcp_confirm(editor_mcp_k, pr_k, br_k, draft_k, rev_k, key_k)
            assert not mcp_replay_denied_k['ok'] and error_of(mcp_replay_denied_k).get('status') == 403, mcp_replay_denied_k
            assert state(pr_k, br_k) == after_perm_k
            # restore responsibility then downgrade to viewer; replay must still be rejected.
            transfer(pr_k, br_k, member_k['userId'])
            patch_k = api.patch(
                f"/api/projects/{pr_k}/members/{member_k['memberId']}",
                json={'role': 'viewer', 'status': 'active'},
            )
            assert patch_k.status_code == 200, patch_k.text
            after_downgrade_k = state(pr_k, br_k)
            http_replay_denied_k = http_confirm(editor_k, pr_k, br_k, draft_k, rev_k, key_k)
            assert http_replay_denied_k.status_code == 403, http_replay_denied_k.text
            assert state(pr_k, br_k) == after_downgrade_k
            record('r5_replay', 'permission_changed_rejects_replay', {
                'after_success_branch_replay': error_of(mcp_replay_denied_k),
                'after_downgrade_http': {'status': http_replay_denied_k.status_code, 'detail': http_replay_denied_k.json().get('detail')},
                'no_new_writes': state(pr_k, br_k) == after_downgrade_k,
            })

            # 10) MCP success then same-key HTTP replay; permission change rejects replay.
            pr_l, br_l, editor_l, member_l, editor_mcp_l, draft_l = editor_fixture('L')
            pre_l = state(pr_l, br_l)
            rev_l = pre_l['ws']['model_revision']
            key_l = 'r5-l-key-' + secrets.token_hex(8)
            m_l = mcp_confirm(editor_mcp_l, pr_l, br_l, draft_l, rev_l, key_l)
            assert m_l['ok'], m_l
            post_l = state(pr_l, br_l)
            replay_http_l = http_confirm(editor_l, pr_l, br_l, draft_l, rev_l, key_l)
            assert replay_http_l.status_code == 200, replay_http_l.text
            assert state(pr_l, br_l) == post_l
            record('r5_replay', 'mcp_then_http_same_key', {
                'mcp_response': m_l['body'],
                'http_replay_status': replay_http_l.status_code,
                'http_replay_response': replay_http_l.json(),
                'after_first': post_l, 'after_replay': state(pr_l, br_l),
                'no_new_writes': state(pr_l, br_l) == post_l,
            })
            second_l, second_member_l, _ = new_user_participant('l2', pr_l, 'editor')
            transfer(pr_l, br_l, second_member_l['userId'])
            after_perm_l = state(pr_l, br_l)
            http_replay_denied_l = http_confirm(editor_l, pr_l, br_l, draft_l, rev_l, key_l)
            assert http_replay_denied_l.status_code == 403, http_replay_denied_l.text
            assert state(pr_l, br_l) == after_perm_l
            record('r5_replay', 'permission_changed_rejects_http_replay_after_mcp_success', {
                'status': http_replay_denied_l.status_code, 'detail': http_replay_denied_l.json().get('detail'),
                'no_new_writes': True,
            })

            print('done')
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
