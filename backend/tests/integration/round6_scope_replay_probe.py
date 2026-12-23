"""Round 6 real Scope receipt identity, delegation, member and response-shape probe.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/round6_scope_replay_probe.py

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
    "E:/CodexTemp/RequirementSpace-Workbench/progress_r6_evidence_20261222",
))
OUT = EVIDENCE_ROOT / (
    "round6-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = 53964
FRONTEND_PORT = 51664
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


def issue_token(api, client_id, redirect_uri, audience="mcp",selected=None):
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
        "projectAccessMode": "selected" if selected else "all", "projectIds": [selected] if selected else [],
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

            def attempt(client, project_ref, branch_ref, draft_id, revision, key):
                result = mcp_confirm(client, project_ref, branch_ref, draft_id, revision, key)
                body = result.get('body') or {}
                fields = {
                    k: v for k, v in body.items()
                    if v is not None and k in ['project_id', 'scope_count', 'projectId', 'scopeCount', 'message']
                }
                return {
                    'ok': result.get('ok'),
                    'body': body,
                    'fields': fields,
                    'error': error_of(result),
                    'replayed': body.get('replayed'),
                    'project_id': body.get('project_id', body.get('projectId')),
                    'request_project': project_ref,
                    'request_branch': branch_ref,
                }

            # 1) HTTP first write, then selected-original replay and selected-other rejection.
            pr1, br1 = fixture('http-first')
            p2, b2 = fixture('second')
            extra_branch = make_other_branch(pr1, br1, 'r6-extra-branch')
            task_alias = state(pr1, br1)['ws']['name']
            selected_original = MCPCaller(BASE, issue_token(api, client_id, redirect_uri, selected=pr1))
            selected_other = MCPCaller(BASE, issue_token(api, client_id, redirect_uri, selected=p2))
            draft1 = create_draft(pr1, br1)['body']['draftId']
            pre1 = {'original': state(pr1, br1), 'other': state(p2, b2)}
            rev1 = pre1['original']['ws']['model_revision']
            key1 = 'r6-http-first-' + secrets.token_hex(12)
            wrong_before = attempt(owner, p2, br1, draft1, rev1, key1)
            assert not wrong_before['ok'] and wrong_before['error']['code'] == 'draft_not_found'
            assert wrong_before['fields'] == {} and wrong_before['project_id'] is None
            assert {'original': state(pr1, br1), 'other': state(p2, b2)} == pre1
            first_http = http_confirm(api, pr1, br1, draft1, rev1, key1)
            assert first_http.status_code == 200, first_http.text
            post1 = {'original': state(pr1, br1), 'other': state(p2, b2)}
            checks1 = {}
            for case, client, p, b in [
                ('selected_original_same', selected_original, pr1, br1),
                ('selected_original_alias', selected_original, pr1, task_alias),
                ('selected_other_same_branch', selected_other, p2, br1),
                ('selected_other_alias', selected_other, p2, task_alias),
                ('selected_other_original_project', selected_other, pr1, br1),
                ('all_other_project', owner, p2, br1),
                ('all_other_pair', owner, p2, b2),
                ('all_other_branch', owner, pr1, extra_branch),
            ]:
                response = attempt(client, p, b, draft1, rev1, key1)
                unchanged = {'original': state(pr1, br1), 'other': state(p2, b2)} == post1
                checks1[case] = {'response': response, 'unchanged': unchanged}
                assert unchanged, case
            for case in ('selected_original_same', 'selected_original_alias'):
                r = checks1[case]['response']
                assert r['ok'] and r['replayed'] is True, (case, r)
                assert r['fields'] == {
                    'project_id': pr1, 'scope_count': 1, 'message': 'scopes_created',
                }, (case, r)
            for case in ('selected_other_same_branch', 'selected_other_alias',
                         'selected_other_original_project', 'all_other_project',
                         'all_other_pair', 'all_other_branch'):
                r = checks1[case]['response']
                assert not r['ok'], (case, r)
                assert r['fields'] == {} and r['project_id'] is None, (case, r)
                assert r['error']['status'] in (403, 404), (case, r)
            record('r6_receipt', 'http_first_selected_matrix', {
                'project': pr1, 'other_project': p2, 'branch': br1,
                'alias': task_alias, 'first_http': first_http.json(),
                'before': pre1, 'after': post1,
                'wrong_before': wrong_before, 'checks': checks1,
            })

            # 2) MCP first write with selected-original delegation; first/replay fields equal.
            pr2, br2 = fixture('mcp-first-selected')
            selected_first = MCPCaller(BASE, issue_token(api, client_id, redirect_uri, selected=pr2))
            draft2 = create_draft(pr2, br2)['body']['draftId']
            pre2 = state(pr2, br2)
            rev2 = pre2['ws']['model_revision']
            key2 = 'r6-mcp-first-' + secrets.token_hex(12)
            first_mcp = attempt(selected_first, pr2, br2, draft2, rev2, key2)
            assert first_mcp['ok'] and first_mcp['replayed'] is False, first_mcp
            assert first_mcp['fields'] == {
                'project_id': pr2, 'scope_count': 1, 'message': 'scopes_created',
            }, first_mcp
            post2 = state(pr2, br2)
            replay_same = attempt(selected_first, pr2, br2, draft2, rev2, key2)
            assert replay_same['ok'] and replay_same['replayed'] is True, replay_same
            assert replay_same['fields'] == first_mcp['fields'], (first_mcp, replay_same)
            assert state(pr2, br2) == post2
            selected_other2 = MCPCaller(BASE, issue_token(api, client_id, redirect_uri, selected=p2))
            replay_other = attempt(selected_other2, p2, br2, draft2, rev2, key2)
            assert not replay_other['ok'] and replay_other['fields'] == {} and replay_other['project_id'] is None
            assert replay_other['error']['status'] in (403, 404), replay_other
            assert state(pr2, br2) == post2
            record('r6_receipt', 'mcp_first_selected_and_shape', {
                'first': first_mcp, 'same_replay': replay_same,
                'other_delegation_replay': replay_other,
                'before': pre2, 'after': post2,
                'fields_equal': first_mcp['fields'] == replay_same['fields'],
            })

            # 3) Member removal after success rejects both replays and returns no business fields.
            pr3, br3 = fixture('member-removal')
            editor3, member3, editor3_mcp = new_user_participant('r6-editor', pr3, 'editor')
            transfer(pr3, br3, member3['userId'])
            draft3 = create_draft(pr3, br3, editor3)['body']['draftId']
            pre3 = state(pr3, br3)
            rev3 = pre3['ws']['model_revision']
            key3 = 'r6-member-' + secrets.token_hex(12)
            first3 = http_confirm(editor3, pr3, br3, draft3, rev3, key3)
            assert first3.status_code == 200, first3.text
            post3 = state(pr3, br3)
            removed3 = api.delete(f"/api/projects/{pr3}/members/{member3['memberId']}")
            assert removed3.status_code == 200, removed3.text
            after_removed = state(pr3, br3)
            replay3_mcp = attempt(editor3_mcp, pr3, br3, draft3, rev3, key3)
            assert not replay3_mcp['ok'] and replay3_mcp['fields'] == {} and replay3_mcp['project_id'] is None, replay3_mcp
            assert replay3_mcp['error']['status'] in (403, 404), replay3_mcp
            assert state(pr3, br3) == after_removed
            replay3_http = http_confirm(editor3, pr3, br3, draft3, rev3, key3)
            assert replay3_http.status_code in (403, 404), replay3_http.text
            assert state(pr3, br3) == after_removed
            record('r6_receipt', 'member_removed_after_success', {
                'first_http': first3.json(),
                'before': pre3, 'after_success': post3,
                'after_removal': after_removed,
                'mcp_replay': replay3_mcp,
                'http_replay': {'status': replay3_http.status_code, 'detail': replay3_http.json().get('detail')},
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
