"""Round 4 real scope draft authorization/activity cross-surface probe.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/round4_scope_draft_probe.py

The evidence directory is always a fresh timestamped directory under
ROUND2_EVIDENCE_ROOT (default: E:/CodexTemp/RequirementSpace-Workbench/
progress_r4_evidence_20261222). A fresh SQLite database, backend port, Vite
port and Playwright browser are used. Only the scope/Kano model outputs are
controlled.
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
    "E:/CodexTemp/RequirementSpace-Workbench/progress_r4_evidence_20261222",
))
OUT = EVIDENCE_ROOT / (
    "round4-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = int(os.environ.get("ROUND2_BACKEND_PORT", "53911"))
FRONTEND_PORT = int(os.environ.get("ROUND2_FRONTEND_PORT", "51611"))
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND = f"http://127.0.0.1:{FRONTEND_PORT}"
EMAIL = "round2-probe@example.test"
PASSWORD = "round2-probe-password"
PAUSE_FILE = OUT / "pause.flag"
FAIL_FILE = OUT / "fail.flag"
DUPLICATE_FILE = OUT / "duplicate.flag"
FAIL_STRATEGY_FILE = OUT / "fail-strategy.flag"
MODEL_CALL_FILE = OUT / "model-calls.log"

SERVER_CODE = r'''import asyncio, hashlib, os, time, uvicorn
from pathlib import Path
from backend.main import app
from backend.integration.skill_backed_services.scope_generation_service import BackendLLMKanoSkill
from backend.core.generators.scopes_generator import ScopesGenerator
pause_file = os.environ.get("KANO_PROBE_PAUSE_FILE")
fail_file = os.environ.get("KANO_PROBE_FAIL_FILE")
duplicate_file = os.environ.get("KANO_PROBE_DUPLICATE_FILE")
fail_strategy_file = os.environ.get("KANO_PROBE_FAIL_STRATEGY_FILE")
model_call_file = os.environ.get("KANO_PROBE_MODEL_CALL_FILE")
async def fake_scope_generate(self, generator_input):
    if model_call_file:
        with open(model_call_file, "a", encoding="utf-8") as fh:
            fh.write("scope\\n")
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
    if model_call_file:
        with open(model_call_file, "a", encoding="utf-8") as fh:
            fh.write("analyze\\n")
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


def issue_token(
    api,
    client_id,
    redirect_uri,
    *,
    scopes=None,
    project_access_mode="all",
    project_ids=None,
):
    granted = list(scopes) if scopes is not None else ALL_SCOPES
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": " ".join(granted), "state": "round2",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": f"{BASE}/mcp",
    }
    decision = api.post("/api/oauth/authorization-decision", json={
        **params, "decision": "approve", "grantedScopes": granted,
        "projectAccessMode": project_access_mode,
        "projectIds": list(project_ids or []),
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
        "KANO_PROBE_DUPLICATE_FILE": str(DUPLICATE_FILE),
        "KANO_PROBE_FAIL_STRATEGY_FILE": str(FAIL_STRATEGY_FILE),
        "KANO_PROBE_MODEL_CALL_FILE": str(MODEL_CALL_FILE),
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


            pr,br=p03['project_ref'],p03['branch_ref']
            def snap():
                a=draft_state(pr,br)
                return {'counts':a['counts'],'drafts':[{k:d[k] for k in ('draft_id','owner_user_id','created_at','updated_at')} | {'reason':json.loads(d['payload'])['scopes'][0].get('reason')} for d in a['drafts']], 'ids':[d['draft_id'] for d in a['drafts']], 'ws':a['ws'], 'events':len(a['workspace_events'])}

            def call(client,tool,args):
                try:
                    a=client.call(tool,args)
                    return {'ok':a.get('ok'),'body':a.get('body'),'text':str(a.get('content_texts',''))[:340]}
                except Exception as e:
                    return {'ok':False,'exc':type(e).__name__}
            def regen(client,aid,branch):
                return call(client,'generate_requirement_draft',dict(kind='scope',project_ref=pr,branch_ref=branch,mode='regenerate',draft_id=aid,user_feedback='second pass'))
            own={'start':snap()}
            orig=call(owner,'generate_requirement_draft',dict(kind='scope',mode='create',project_ref=pr,branch_ref=br))
            own['created']=orig['ok']
            own['after_create']=snap()
            if orig['ok'] and own['after_create']['ids']:
                did=own['after_create']['ids'][0]
                own['regen']=regen(owner,did,br)['ok']
                own['after_regen']=snap()
                own['http']=api.post('/api/scope_generation_drafts/'+did+'/regenerate',params={'branch':br},json={'user_feedback':'control'}).status_code
                own['after_http']=snap()
            record('extra','cursor',own)
            group=call(owner,'generate_candidate_group',{'project_ref':pr,'branch_ref':br,'generation_type':'scope','idempotency_key':secrets.token_hex(12)})
            record('extra','default_group',group)
            a=create_draft(pr,br)['body']['draftId']
            rec={'initial':snap(),'id':a}
            rec['mcp']=call(owner,'discard_generation_draft',dict(kind='scope',draft_id=a))
            rec['after_mcp']=snap()
            if a in snap()['ids']:
                rec['http']=api.delete('/api/scope_generation_drafts/'+a).status_code
            rec['after_http']=snap()
            record('extra','discard',rec)
            a=create_draft(pr,br)['body']['draftId']
            rec={'initial':snap(),'id':a}
            PAUSE_FILE.write_text("4")
            def pause():
                rec['mcp']=regen(owner,a,br)
            t=threading.Thread(target=pause)
            t.start()
            for _ in range(70):
                if snap()['ws']['kano_generation_status']=='generating' or not t.is_alive():break
                time.sleep(.05)
            time.sleep(.35)
            rec['running']=t.is_alive()
            rec['during']=snap()
            rec['discard']=api.delete('/api/scope_generation_drafts/'+a).status_code
            rec['post']=snap()
            PAUSE_FILE.unlink(missing_ok=True)
            t.join()
            rec['after']=snap()
            record('extra','invalidate',rec)
            a=create_draft(pr,br)['body']['draftId']
            rec={'initial':snap(),'id':a}
            rec['http']=api.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'control'}).status_code
            rec['mcp']=regen(owner,a,br)
            assert api.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'control'}).status_code==200
            rec['after']=snap()
            record('extra','control',rec)
            email='r3-test-editor@example.test'
            viewer_api=httpx.Client(base_url=BASE,trust_env=False,timeout=60.0)
            for op in ('register','login'):
                assert viewer_api.post('/api/auth/'+op,json={'email':email,'password':PASSWORD}).status_code==200
            assert api.post(f'/api/projects/{pr}/members',json={'email':email,'role':'editor'}).status_code in (200,201)
            assert viewer_api.put('/api/account/llm-config',json={'api_url':BASE+'/local-synthetic','api_key':'test-only','model_name':'test'}).status_code==200
            second=MCPCaller(BASE,issue_token(viewer_api,client_id,redirect_uri))
            rec={'before':snap()}
            rec['http']=viewer_api.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'second pass'}).status_code
            rec['after_http']=snap()
            rec['mcp']=regen(second,a,br)
            rec['after_mcp']=snap()
            record('extra','role_parity',rec)
            second.close()

            # ── R4 positive coverage: current principal, delegation, draft ownership,
            # branch write/responsibility, missing scope, discard and activity. ──
            pr4 = make_project("R4 Draft Auth Activity")
            br4 = pr4["branch_ref"]
            write("write_feature", pr4["project_ref"], br4, {
                "name": "R4 reserve pickup", "description": "scope draft auth probe",
            })
            other_project = make_project("R4 Other Project")

            def new_user_client(prefix):
                email = f"r4-{prefix}-{secrets.token_hex(3)}@example.test"
                c = httpx.Client(base_url=BASE, trust_env=False, timeout=60.0)
                assert c.post('/api/auth/register', json={'email': email, 'password': PASSWORD}).status_code == 200
                assert c.post('/api/auth/login', json={'email': email, 'password': PASSWORD}).status_code == 200
                assert c.put('/api/account/llm-config', json={
                    'api_url': BASE + '/local-synthetic', 'api_key': 'test-only', 'model_name': 'test',
                }).status_code == 200
                return email, c

            editor_a_email, editor_a = new_user_client("editor-a")
            editor_b_email, editor_b = new_user_client("editor-b")
            viewer_email, viewer = new_user_client("viewer")
            api_clients = [editor_a, editor_b, viewer]
            def add_member(email, role):
                r = api.post(f"/api/projects/{pr4['project_ref']}/members", json={"email": email, "role": role})
                assert r.status_code in (200, 201), r.text
                return r.json()
            member_a = add_member(editor_a_email, "editor")
            member_b = add_member(editor_b_email, "editor")
            member_viewer = add_member(viewer_email, "viewer")
            editor_a_id = member_a["userId"]
            editor_b_id = member_b["userId"]
            other_member = api.post(
                f"/api/projects/{other_project['project_ref']}/members",
                json={"email": editor_a_email, "role": "editor"},
            )
            assert other_member.status_code in (200, 201), other_member.text

            branch_created = owner.call('create_branch', {
                'project_ref': pr4['project_ref'],
                'name': 'r4-editor-branch',
                'source_branch_public_id': br4,
                'idempotency_key': f'r4-branch-{secrets.token_hex(5)}',
            })
            assert branch_created['ok'], branch_created
            ebr = branch_created['body']['branch_ref']
            transfer = owner.call('transfer_branch_responsibility', {
                'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                'responsible_user_id': editor_a_id,
                'idempotency_key': f'r4-transfer-{secrets.token_hex(5)}',
            })
            assert transfer['ok'], transfer
            mcp_a = MCPCaller(BASE, issue_token(editor_a, client_id, redirect_uri))
            mcp_b = MCPCaller(BASE, issue_token(editor_b, client_id, redirect_uri))
            mcp_viewer = MCPCaller(BASE, issue_token(viewer, client_id, redirect_uri))
            write_editor_branch = mcp_a.call('write_feature', {
                'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                'operation': 'create', 'expected_model_revision': revision(pr4['project_ref'], ebr),
                'idempotency_key': f'r4-editor-feature-{secrets.token_hex(4)}',
                'fields': {'name': 'R4 editor scope feature', 'description': 'editor branch feature'},
            })
            assert write_editor_branch['ok'], write_editor_branch
            no_generate_token = issue_token(
                editor_a, client_id, redirect_uri, scopes=["requirements:write"],
            )
            mcp_a_no_generate = MCPCaller(BASE, no_generate_token)
            no_write_token = issue_token(
                editor_a, client_id, redirect_uri, scopes=["generation:invoke"],
            )
            mcp_a_no_write = MCPCaller(BASE, no_write_token)
            mcp_a_selected = MCPCaller(BASE, issue_token(
                editor_a, client_id, redirect_uri,
                project_access_mode="selected",
                project_ids=[other_project['project_ref']],
            ))
            mcp_clients = [mcp_a, mcp_b, mcp_viewer, mcp_a_no_generate, mcp_a_no_write, mcp_a_selected]

            def model_calls():
                return len(MODEL_CALL_FILE.read_text(encoding='utf-8').splitlines()) if MODEL_CALL_FILE.exists() else 0

            def branch_drafts(project_ref, branch_ref, owner_user_id=None):
                state = draft_state(project_ref, branch_ref)
                ws_id = state['ws']['id']
                rows = []
                for row in state['drafts']:
                    payload = json.loads(row['payload']) if isinstance(row['payload'], str) else row['payload']
                    if payload.get('workspace_id') != ws_id:
                        continue
                    if owner_user_id is not None and row['owner_user_id'] != owner_user_id:
                        continue
                    rows.append(row)
                return rows

            def digest(project_ref, branch_ref):
                state = draft_state(project_ref, branch_ref)
                return {
                    'ids': [d['draft_id'] for d in state['drafts']],
                    'drafts': state['drafts'],
                    'ws': state['ws'],
                    'counts': state['counts'],
                    'events': len(state['workspace_events']),
                }

            def ws_events(workspace_id, after_sequence=0):
                with db_conn() as db:
                    rows = db.execute(
                        "select sequence,event_type,actor_user_id,requires_projection,resource_refs "
                        "from activity_events where scope_type='workspace' and scope_id=? "
                        "and sequence>? order by sequence asc",
                        (workspace_id, after_sequence),
                    ).fetchall()
                return [dict(row) for row in rows]

            def mcp_regen4(client, draft_id, branch_ref, project_ref=pr4['project_ref']):
                return call(client, 'generate_requirement_draft', {
                    'kind': 'scope', 'project_ref': project_ref,
                    'branch_ref': branch_ref, 'mode': 'regenerate',
                    'draft_id': draft_id, 'user_feedback': 'r4-regenerate',
                })

            def http_regen4(client, draft_id, branch_ref, project_ref=pr4['project_ref']):
                return client.post(
                    '/api/scope_generation_drafts/' + draft_id + '/regenerate',
                    params={'branch': branch_ref},
                    json={'user_feedback': 'r4-http-regenerate'},
                )

            def create_draft_mcp4(client, branch_ref, project_ref=pr4['project_ref']):
                return call(client, 'generate_requirement_draft', {
                    'kind': 'scope', 'project_ref': project_ref,
                    'branch_ref': branch_ref, 'mode': 'create',
                })

            def denial_case(label, project_ref, branch_ref, draft_id, action):
                before = digest(project_ref, branch_ref)
                calls_before = model_calls()
                if action == 'mcp_regen':
                    client = mcp_a
                    if label == 'owner_on_editor_draft':
                        client = owner
                    elif label == 'editor_b_on_editor_draft':
                        client = mcp_b
                    elif label == 'viewer':
                        client = mcp_viewer
                    result = mcp_regen4(client, draft_id, branch_ref, project_ref)
                    status = (result.get('body') or {}).get('error', {}).get('status')
                    code = (result.get('body') or {}).get('error', {}).get('code')
                    assert not result['ok'], result
                    assert status in (401, 403, 404, 409), result
                elif action == 'http_regen':
                    client = editor_a
                    if label == 'owner_on_editor_draft':
                        client = api
                    elif label == 'editor_b_on_editor_draft':
                        client = editor_b
                    elif label == 'viewer':
                        client = viewer
                    r = http_regen4(client, draft_id, branch_ref, project_ref)
                    status, code = r.status_code, r.text[:200]
                    assert status in (401, 403, 404, 409), r.text
                elif action == 'mcp_discard':
                    client = mcp_a
                    if label == 'owner_on_editor_draft':
                        client = owner
                    elif label == 'editor_b_on_editor_draft':
                        client = mcp_b
                    elif label == 'viewer':
                        client = mcp_viewer
                    result = call(client, 'discard_generation_draft', {'kind': 'scope', 'draft_id': draft_id})
                    status = (result.get('body') or {}).get('error', {}).get('status')
                    code = (result.get('body') or {}).get('error', {}).get('code')
                    assert not result['ok'], result
                    assert status in (401, 403, 404, 409), result
                elif action == 'http_discard':
                    client = editor_a
                    if label == 'owner_on_editor_draft':
                        client = api
                    elif label == 'editor_b_on_editor_draft':
                        client = editor_b
                    elif label == 'viewer':
                        client = viewer
                    r = client.delete('/api/scope_generation_drafts/' + draft_id, params={'branch': branch_ref})
                    status, code = r.status_code, r.text[:200]
                    assert status in (401, 403, 404, 409), r.text
                after = digest(project_ref, branch_ref)
                calls_after = model_calls()
                assert before == after, (label, action, before, after)
                assert calls_after == calls_before, (label, action, calls_before, calls_after)
                record('r4_denied', f'{label}:{action}', {
                    'status': status, 'code': code,
                    'model_calls_unchanged': calls_after == calls_before,
                    'snapshot_unchanged': before == after,
                })

            # Owner creates and regenerates own draft on owner branch.
            owner_before = digest(pr4['project_ref'], br4)
            owner_ws_id = owner_before['ws']['id']
            owner_seq = owner_before['ws']['activity_sequence']
            owner_create = create_draft_mcp4(owner, br4)
            assert owner_create['ok'], owner_create
            owner_draft = branch_drafts(pr4['project_ref'], br4, owner_user_id=1)[-1]['draft_id']
            owner_after_create = digest(pr4['project_ref'], br4)
            owner_create_events = ws_events(owner_ws_id, owner_seq)
            assert len(owner_create_events) == 2, owner_create_events
            assert all(e['requires_projection'] == 0 for e in owner_create_events)
            assert owner_after_create['ws']['model_revision'] == owner_before['ws']['model_revision']
            owner_http_regen = http_regen4(api, owner_draft, br4)
            assert owner_http_regen.status_code == 200, owner_http_regen.text
            owner_after_http = digest(pr4['project_ref'], br4)
            owner_http_events = ws_events(owner_ws_id, owner_after_create['ws']['activity_sequence'])
            assert len(owner_http_events) == 2, owner_http_events
            owner_mcp_regen = mcp_regen4(owner, owner_draft, br4)
            assert owner_mcp_regen['ok'], owner_mcp_regen
            owner_after_mcp = digest(pr4['project_ref'], br4)
            owner_mcp_events = ws_events(owner_ws_id, owner_after_http['ws']['activity_sequence'])
            assert len(owner_mcp_events) == 2, owner_mcp_events
            record('r4_owner', 'create_http_mcp', {
                'owner_draft': owner_draft,
                'create_events': owner_create_events,
                'http_events': owner_http_events,
                'mcp_events': owner_mcp_events,
                'event_types_equal': [e['event_type'] for e in owner_create_events] == ['post.create_scope_generation_draft'] * 2,
                'model_revision_unchanged': owner_before['ws']['model_revision'] == owner_after_mcp['ws']['model_revision'],
            })

            # Editor responsible for the branch creates and regenerates own draft.
            editor_before = digest(pr4['project_ref'], ebr)
            editor_ws_id = editor_before['ws']['id']
            editor_seq = editor_before['ws']['activity_sequence']
            editor_create = create_draft_mcp4(mcp_a, ebr)
            assert editor_create['ok'], editor_create
            editor_draft = branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)[-1]['draft_id']
            editor_after_create = digest(pr4['project_ref'], ebr)
            editor_create_events = ws_events(editor_ws_id, editor_seq)
            assert len(editor_create_events) == 2 and editor_create_events[0]['actor_user_id'] == editor_a_id
            editor_http = http_regen4(editor_a, editor_draft, ebr)
            assert editor_http.status_code == 200, editor_http.text
            editor_mcp = mcp_regen4(mcp_a, editor_draft, ebr)
            assert editor_mcp['ok'], editor_mcp
            editor_after = digest(pr4['project_ref'], ebr)
            editor_events = ws_events(editor_ws_id, editor_after_create['ws']['activity_sequence'])
            assert len(editor_events) == 4 and all(e['actor_user_id'] == editor_a_id for e in editor_events)
            assert editor_after['ws']['model_revision'] == editor_before['ws']['model_revision']
            record('r4_editor', 'owner_and_branch_responsible_editor', {
                'editor_draft': editor_draft,
                'create_http_mcp_ok': True,
                'events': editor_events,
            })

            # Non-owner, branch read-only, branch mismatch, viewer, downgrade, removal.
            denial_case('owner_on_editor_draft', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('owner_on_editor_draft', pr4['project_ref'], ebr, editor_draft, 'http_regen')
            denial_case('editor_b_on_editor_draft', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('editor_b_on_editor_draft', pr4['project_ref'], ebr, editor_draft, 'http_regen')
            denial_case('viewer', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('viewer', pr4['project_ref'], ebr, editor_draft, 'http_regen')

            transfer_away = owner.call('transfer_branch_responsibility', {
                'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                'responsible_user_id': editor_b_id,
                'idempotency_key': f'r4-transfer-away-{secrets.token_hex(5)}',
            })
            assert transfer_away['ok'], transfer_away
            denial_case('branch_not_writable', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('branch_not_writable', pr4['project_ref'], ebr, editor_draft, 'http_regen')
            transfer_back = owner.call('transfer_branch_responsibility', {
                'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                'responsible_user_id': editor_a_id,
                'idempotency_key': f'r4-transfer-back-{secrets.token_hex(5)}',
            })
            assert transfer_back['ok'], transfer_back

            before_mismatch = digest(pr4['project_ref'], ebr)
            calls_before_mismatch = model_calls()
            mismatch_mcp = call(mcp_a, 'generate_requirement_draft', {
                'kind': 'scope', 'project_ref': pr4['project_ref'], 'branch_ref': br4,
                'mode': 'regenerate', 'draft_id': editor_draft, 'user_feedback': 'wrong branch',
            })
            assert not mismatch_mcp['ok'] and (mismatch_mcp.get('body') or {}).get('error', {}).get('status') == 409, mismatch_mcp
            mismatch_http = editor_a.post(
                '/api/scope_generation_drafts/' + editor_draft + '/regenerate',
                params={'branch': br4}, json={'user_feedback': 'wrong branch'},
            )
            assert mismatch_http.status_code == 409, mismatch_http.text
            assert digest(pr4['project_ref'], ebr) == before_mismatch
            assert model_calls() == calls_before_mismatch
            record('r4_denied', 'branch_mismatch', {
                'mcp': mismatch_mcp.get('body', {}).get('error'),
                'http': mismatch_http.status_code, 'snapshot_unchanged': True,
            })

            # Downgrade editor_a to viewer, then restore.
            downgrade = api.patch(f"/api/projects/{pr4['project_ref']}/members/{member_a['memberId']}", json={'role': 'viewer', 'status': 'active'})
            assert downgrade.status_code == 200, downgrade.text
            denial_case('downgraded', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('downgraded', pr4['project_ref'], ebr, editor_draft, 'http_regen')
            restore_role = api.patch(f"/api/projects/{pr4['project_ref']}/members/{member_a['memberId']}", json={'role': 'editor', 'status': 'active'})
            assert restore_role.status_code == 200, restore_role.text

            removed = api.delete(f"/api/projects/{pr4['project_ref']}/members/{member_a['memberId']}")
            assert removed.status_code == 200, removed.text
            denial_case('member_removed', pr4['project_ref'], ebr, editor_draft, 'mcp_regen')
            denial_case('member_removed', pr4['project_ref'], ebr, editor_draft, 'http_regen')
            restored = api.post(f"/api/projects/{pr4['project_ref']}/members", json={'email': editor_a_email, 'role': 'editor'})
            assert restored.status_code in (200, 201), restored.text
            member_a = restored.json()
            editor_a_restored_http = http_regen4(editor_a, editor_draft, ebr)
            assert editor_a_restored_http.status_code == 200, editor_a_restored_http.text
            mcp_a.close()
            mcp_a = MCPCaller(BASE, issue_token(editor_a, client_id, redirect_uri))
            assert mcp_regen4(mcp_a, editor_draft, ebr)['ok']
            record('r4_editor', 'restored_after_removal', {'http': 200, 'mcp': True, 'member': member_a})

            # Selected project delegation and missing OAuth scopes reject before model/write.
            # Selected project delegation excludes this project.
            before_selected = digest(pr4['project_ref'], ebr)
            calls_before_selected = model_calls()
            selected_result = mcp_regen4(mcp_a_selected, editor_draft, ebr)
            assert not selected_result['ok'], selected_result
            assert (selected_result.get('body') or {}).get('error', {}).get('status') in (403, 404), selected_result
            assert digest(pr4['project_ref'], ebr) == before_selected
            assert model_calls() == calls_before_selected
            record('r4_denied', 'selected_not_project', {
                'error': selected_result.get('body', {}).get('error'),
                'snapshot_unchanged': True, 'model_calls_unchanged': True,
            })
            before_scope = digest(pr4['project_ref'], ebr)
            calls_before_scope = model_calls()
            def raw_mcp_call(token, tool, arguments):
                return api.post(
                    '/mcp/',
                    json={
                        'jsonrpc': '2.0', 'id': 21, 'method': 'tools/call',
                        'params': {'name': tool, 'arguments': arguments},
                    },
                    headers={
                        'Authorization': 'Bearer ' + token,
                        'Accept': 'application/json, text/event-stream',
                    },
                )

            no_generate = raw_mcp_call(
                no_generate_token, 'generate_requirement_draft',
                {
                    'kind': 'scope', 'project_ref': pr4['project_ref'],
                    'branch_ref': ebr, 'mode': 'regenerate',
                    'draft_id': editor_draft, 'user_feedback': 'missing scope',
                },
            )
            no_generate_body = no_generate.json()
            assert no_generate.status_code == 403, (no_generate.status_code, no_generate.text)
            assert no_generate_body.get('required_scope') == 'generation:invoke', no_generate_body
            assert no_generate_body.get('error') == 'insufficient_scope', no_generate_body
            no_write_discard = raw_mcp_call(
                no_write_token, 'discard_generation_draft',
                {'kind': 'scope', 'draft_id': editor_draft},
            )
            no_write_body = no_write_discard.json()
            assert no_write_discard.status_code == 403, (no_write_discard.status_code, no_write_discard.text)
            assert no_write_body.get('required_scope') == 'requirements:write', no_write_body
            assert no_write_body.get('error') == 'insufficient_scope', no_write_body
            assert digest(pr4['project_ref'], ebr) == before_scope
            assert model_calls() == calls_before_scope
            record('r4_denied', 'missing_scope', {
                'regenerate_without_generation_invoke': no_generate_body,
                'discard_without_requirements_write': no_write_body,
                'snapshot_unchanged': True, 'model_calls_unchanged': True,
            })

            # R4-02: single scope draft discard via MCP (actual owner) and HTTP.
            before_discards = digest(pr4['project_ref'], ebr)
            second_create = create_draft_mcp4(mcp_a, ebr)
            assert second_create['ok'], second_create
            draft_ids_now = [d['draft_id'] for d in branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)]
            assert editor_draft in draft_ids_now and len(draft_ids_now) == 2, draft_ids_now
            current_ws_draft = draft_state(pr4['project_ref'], ebr)['ws']['kano_generation_draft_id']
            other_editor_draft = next(did for did in draft_ids_now if did != current_ws_draft)
            mcp_discard_ok = call(mcp_a, 'discard_generation_draft', {'kind': 'scope', 'draft_id': current_ws_draft})
            assert mcp_discard_ok['ok'], mcp_discard_ok
            after_mcp_discard = digest(pr4['project_ref'], ebr)
            assert current_ws_draft not in after_mcp_discard['ids']
            assert other_editor_draft in after_mcp_discard['ids']
            assert after_mcp_discard['ws']['kano_status'] == before_discards['ws']['kano_status']
            assert after_mcp_discard['ws']['kano_generation_status'] is None
            assert after_mcp_discard['ws']['model_revision'] == before_discards['ws']['model_revision']
            record('r4_discard', 'mcp_owner_dual_drafts', {
                'response': mcp_discard_ok.get('body'),
                'discarded': current_ws_draft, 'kept': other_editor_draft,
                'after': after_mcp_discard,
            })
            # Unauthorized MCP/HTTP discards leave the other draft and workspace untouched.
            for label, d_action in [
                ('owner_on_editor_draft', 'mcp_discard'), ('owner_on_editor_draft', 'http_discard'),
                ('editor_b_on_editor_draft', 'mcp_discard'), ('viewer', 'mcp_discard'),
            ]:
                denial_case(label, pr4['project_ref'], ebr, other_editor_draft, d_action)
            # HTTP owner discard of remaining draft and stable result.
            http_discard = editor_a.delete('/api/scope_generation_drafts/' + other_editor_draft, params={'branch': ebr})
            assert http_discard.status_code == 200, http_discard.text
            assert other_editor_draft not in digest(pr4['project_ref'], ebr)['ids']
            record('r4_discard', 'http_owner', {'status': http_discard.status_code, 'body': http_discard.json()})

            # Old callback after MCP discard -> stable 409, no resurrection.
            a = create_draft_mcp4(mcp_a, ebr)
            assert a['ok']
            regen_draft = branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)[-1]['draft_id']
            regen_result = {}
            mcp_a_paused = MCPCaller(BASE, issue_token(editor_a, client_id, redirect_uri))
            PAUSE_FILE.write_text('8', encoding='utf-8')
            def paused_mcp_regen():
                regen_result.update(mcp_regen4(mcp_a_paused, regen_draft, ebr))
            t = threading.Thread(target=paused_mcp_regen)
            t.start()
            for _ in range(120):
                if digest(pr4['project_ref'], ebr)['ws']['kano_generation_status'] == 'generating':
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            assert t.is_alive()
            discard_paused = call(mcp_a, 'discard_generation_draft', {'kind': 'scope', 'draft_id': regen_draft})
            assert discard_paused['ok'], discard_paused
            PAUSE_FILE.unlink(missing_ok=True)
            t.join(timeout=20)
            err = (regen_result.get('body') or {}).get('error', {})
            assert not regen_result.get('ok') and err.get('status') == 409 and err.get('code') == 'generation_run_invalidated', regen_result
            after_invalidated = digest(pr4['project_ref'], ebr)
            assert regen_draft not in after_invalidated['ids']
            assert after_invalidated['ws']['kano_status'] == before_discards['ws']['kano_status']
            record('r4_discard', 'old_callback_after_mcp_discard', {
                'discard': discard_paused.get('body'), 'old_callback': err,
                'after': after_invalidated,
            })

            # Old callback after adoption -> stable 409; formal generated preserved.
            adopt_create = create_draft_mcp4(mcp_a, ebr)
            assert adopt_create['ok']
            adopt_draft = branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)[-1]['draft_id']
            adopt_result = {}
            mcp_a_adopt_paused = MCPCaller(BASE, issue_token(editor_a, client_id, redirect_uri))
            PAUSE_FILE.write_text('8', encoding='utf-8')
            def paused_adopt_regen():
                adopt_result.update(mcp_regen4(mcp_a_adopt_paused, adopt_draft, ebr))
            t2 = threading.Thread(target=paused_adopt_regen)
            t2.start()
            for _ in range(120):
                if digest(pr4['project_ref'], ebr)['ws']['kano_generation_status'] == 'generating':
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            assert t2.is_alive()
            rev = hydrate(pr4['project_ref'], ebr)['modelRevision']
            confirm = editor_a.post(
                '/api/scope_generation_drafts/' + adopt_draft + '/confirm',
                params={'branch': ebr}, headers={'X-Model-Revision': str(rev)},
            )
            assert confirm.status_code == 200, confirm.text
            PAUSE_FILE.unlink(missing_ok=True)
            t2.join(timeout=20)
            adopt_err = (adopt_result.get('body') or {}).get('error', {})
            assert not adopt_result.get('ok') and adopt_err.get('status') == 409 and adopt_err.get('code') == 'generation_run_invalidated', adopt_result
            after_adopt = digest(pr4['project_ref'], ebr)
            assert adopt_draft not in after_adopt['ids']
            assert after_adopt['ws']['kano_status'] == 'generated'
            record('r4_discard', 'old_callback_after_adoption', {
                'confirm': confirm.json(), 'old_callback': adopt_err,
                'formal': after_adopt['ws']['kano_status'], 'after': after_adopt,
            })

            # discard_candidate_group remains a separate working capability.
            group = call(owner, 'generate_candidate_group', {
                'project_ref': pr4['project_ref'], 'branch_ref': br4,
                'generation_type': 'scope', 'candidate_count': 2,
                'idempotency_key': f'r4-group-{secrets.token_hex(5)}',
            })
            assert group['ok'], group
            group_body = group['body']
            group_id = group_body.get('id') or (group_body.get('result') or {}).get('id')
            discard_group = call(owner, 'discard_candidate_group', {
                'project_ref': pr4['project_ref'], 'branch_ref': br4,
                'group_id': int(group_id),
                'idempotency_key': f'r4-discard-group-{secrets.token_hex(5)}',
            })
            assert discard_group['ok'], discard_group
            record('r4_discard', 'discard_candidate_group_regression', {
                'generate_ok': group['ok'], 'discard_ok': discard_group['ok'],
            })

            # R4-03: unified HTTP/MCP metadata activity for create, regenerate, failure, discard.
            p_act = make_project("R4 Activity Matrix")
            pr_act = p_act['project_ref']; br_act = p_act['branch_ref']
            write("write_feature", pr_act, br_act, {
                'name': 'R4 activity feature', 'description': 'activity probe feature',
            })
            other_branch_res = owner.call('create_branch', {
                'project_ref': pr_act, 'name': 'r4-other-branch',
                'source_branch_public_id': br_act,
                'idempotency_key': f'r4-other-branch-{secrets.token_hex(5)}',
            })
            assert other_branch_res['ok'], other_branch_res
            other_br = other_branch_res['body']['branch_ref']
            initial_act = digest(pr_act, br_act)
            other_initial = digest(pr_act, other_br)
            act_ws = initial_act['ws']['id']
            act_rev = initial_act['ws']['model_revision']
            activity_summary = {'initial': {'ws': initial_act['ws'], 'other': other_initial['ws']}}

            def events_since(seq):
                return ws_events(act_ws, seq)

            def private_draft_exposure(events, private_draft_ids):
                blob = json.dumps(events, ensure_ascii=False)
                for private_id in private_draft_ids:
                    assert private_id not in blob, (private_id, blob)
                for token in ('"payload"', '"reason"', '"scopes"', '"raw_kano"', '"user_feedback"'):
                    assert token not in blob, (token, blob)
                return True

            # MCP create -> start + complete events.
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            mc = create_draft_mcp4(owner, br_act, pr_act)
            assert mc['ok'], mc
            mc_draft = branch_drafts(pr_act, br_act, owner_user_id=1)[-1]['draft_id']
            mc_events = events_since(seq0)
            assert [e['event_type'] for e in mc_events] == ['post.create_scope_generation_draft'] * 2, mc_events
            assert all(e['requires_projection'] == 0 and e['actor_user_id'] == 1 for e in mc_events)
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            assert private_draft_exposure(mc_events, [mc_draft])
            activity_summary['mcp_create'] = mc_events
            # HTTP create -> same protocol.
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            hc = api.post('/api/scope_generation_drafts', params={'branch': br_act}, json={'project_id': pr_act})
            assert hc.status_code == 200, hc.text
            hc_draft = branch_drafts(pr_act, br_act, owner_user_id=1)[-1]['draft_id']
            hc_events = events_since(seq0)
            assert [e['event_type'] for e in hc_events] == ['post.create_scope_generation_draft'] * 2, hc_events
            assert all(e['requires_projection'] == 0 for e in hc_events)
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            assert private_draft_exposure(hc_events, [hc_draft])
            activity_summary['http_create'] = hc_events
            # MCP regenerate -> start + complete.
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            mr = mcp_regen4(owner, mc_draft, br_act, pr_act)
            assert mr['ok'], mr
            mr_events = events_since(seq0)
            assert [e['event_type'] for e in mr_events] == ['post.regenerate_scope_generation_draft'] * 2, mr_events
            assert all(e['requires_projection'] == 0 for e in mr_events)
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            assert private_draft_exposure(mr_events, [mc_draft])
            activity_summary['mcp_regenerate'] = mr_events
            # HTTP regenerate -> same.
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            hr = http_regen4(api, mc_draft, br_act, pr_act)
            assert hr.status_code == 200, hr.text
            hr_events = events_since(seq0)
            assert [e['event_type'] for e in hr_events] == ['post.regenerate_scope_generation_draft'] * 2, hr_events
            assert all(e['requires_projection'] == 0 for e in hr_events)
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['http_regenerate'] = hr_events

            # MCP regenerate failure -> start + failed metadata events; no model revision.
            FAIL_FILE.write_text('1', encoding='utf-8')
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            failed_mcp = mcp_regen4(owner, mc_draft, br_act, pr_act)
            assert not failed_mcp['ok'], failed_mcp
            failed_mcp_events = events_since(seq0)
            FAIL_FILE.unlink(missing_ok=True)
            assert len(failed_mcp_events) == 2 and [e['event_type'] for e in failed_mcp_events] == ['post.regenerate_scope_generation_draft'] * 2, failed_mcp_events
            assert all(e['requires_projection'] == 0 for e in failed_mcp_events)
            assert digest(pr_act, br_act)['ws']['kano_generation_status'] == 'failed'
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['mcp_failure'] = failed_mcp_events
            # HTTP regenerate failure -> same.
            FAIL_FILE.write_text('1', encoding='utf-8')
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            failed_http = http_regen4(api, mc_draft, br_act, pr_act)
            failed_http_events = events_since(seq0)
            FAIL_FILE.unlink(missing_ok=True)
            assert failed_http.status_code >= 500, failed_http.text
            assert len(failed_http_events) == 2 and [e['event_type'] for e in failed_http_events] == ['post.regenerate_scope_generation_draft'] * 2, failed_http_events
            assert all(e['requires_projection'] == 0 for e in failed_http_events)
            assert digest(pr_act, br_act)['ws']['kano_generation_status'] == 'failed'
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['http_failure'] = failed_http_events

            # MCP create failure -> start + failed events, no draft creation.
            FAIL_FILE.write_text('1', encoding='utf-8')
            before_fail_create_ids = digest(pr_act, br_act)['ids']
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            failed_create_mcp = create_draft_mcp4(owner, br_act, pr_act)
            failed_create_events = events_since(seq0)
            FAIL_FILE.unlink(missing_ok=True)
            assert not failed_create_mcp['ok'], failed_create_mcp
            assert digest(pr_act, br_act)['ids'] == before_fail_create_ids
            assert len(failed_create_events) == 2 and [e['event_type'] for e in failed_create_events] == ['post.create_scope_generation_draft'] * 2, failed_create_events
            assert all(e['requires_projection'] == 0 for e in failed_create_events)
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['mcp_create_failure'] = failed_create_events

            # Discard current draft via MCP and HTTP -> one metadata event each.
            # Restore a successful current run first (the failed runs left the
            # workspace pointing at the failed, never-saved create attempt).
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            restore_http = http_regen4(api, mc_draft, br_act, pr_act)
            assert restore_http.status_code == 200, restore_http.text
            activity_summary['http_regenerate_after_failure'] = events_since(seq0)
            mcp_discard_act = call(owner, 'discard_generation_draft', {'kind': 'scope', 'draft_id': mc_draft})
            assert mcp_discard_act['ok'], mcp_discard_act
            after_act_discard = digest(pr_act, br_act)
            assert after_act_discard['ws']['kano_generation_status'] is None
            # isolate the discard event by its type (all prior events are recorded above)
            all_act_events = ws_events(act_ws, 0)
            discard_mcp_events = [e for e in all_act_events if e['event_type'] == 'delete.discard_scope_generation_draft'][-1:]
            assert len(discard_mcp_events) == 1 and discard_mcp_events[0]['requires_projection'] == 0
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['mcp_discard'] = discard_mcp_events
            # Make the remaining HTTP-created draft current so discarding it
            # also changes real workspace metadata.
            hr2 = http_regen4(api, hc_draft, br_act, pr_act)
            assert hr2.status_code == 200, hr2.text
            seq0 = digest(pr_act, br_act)['ws']['activity_sequence']
            http_discard_act = api.delete('/api/scope_generation_drafts/' + hc_draft, params={'branch': br_act})
            assert http_discard_act.status_code == 200, http_discard_act.text
            http_discard_events = events_since(seq0)
            assert len(http_discard_events) == 1 and http_discard_events[0]['event_type'] == 'delete.discard_scope_generation_draft', http_discard_events
            assert http_discard_events[0]['requires_projection'] == 0
            assert digest(pr_act, br_act)['ws']['model_revision'] == act_rev
            activity_summary['http_discard'] = http_discard_events
            activity_summary['other_branch_unchanged'] = (
                digest(pr_act, other_br)['ws'] == other_initial['ws']
            )
            assert activity_summary['other_branch_unchanged']
            record('r4_activity', 'matrix', activity_summary)

            # Long-task publish recheck: revoke branch write / membership while
            # the model is running; old result must not publish.
            def paused_revocation_case(label, revoke, restore):
                create = create_draft_mcp4(mcp_a, ebr)
                assert create['ok'], create
                target = branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)[-1]
                target_id = target['draft_id']
                original_payload = json.loads(target['payload'])
                formal_before = digest(pr4['project_ref'], ebr)['ws']['kano_status']
                result_holder = {}
                thread_mcp = MCPCaller(BASE, issue_token(editor_a, client_id, redirect_uri))
                PAUSE_FILE.write_text('8', encoding='utf-8')
                def run():
                    result_holder.update(mcp_regen4(thread_mcp, target_id, ebr))
                t = threading.Thread(target=run)
                t.start()
                for _ in range(150):
                    if digest(pr4['project_ref'], ebr)['ws']['kano_generation_status'] == 'generating':
                        break
                    time.sleep(0.05)
                time.sleep(0.3)
                assert t.is_alive()
                during = digest(pr4['project_ref'], ebr)
                revoke()
                PAUSE_FILE.unlink(missing_ok=True)
                t.join(timeout=25)
                after = digest(pr4['project_ref'], ebr)
                err = (result_holder.get('body') or {}).get('error', {})
                assert not result_holder.get('ok'), result_holder
                assert err.get('status') in (403, 404), result_holder
                assert after['ids'] == during['ids'] and target_id in after['ids']
                draft_after = next(d for d in after['drafts'] if d['draft_id'] == target_id)
                assert json.loads(draft_after['payload'])['scopes'] == original_payload['scopes']
                assert draft_after['created_at'] == target['created_at']
                assert after['ws']['kano_status'] == formal_before
                assert after['ws']['kano_generation_status'] == 'failed'
                assert after['ws']['kano_generation_run_id'] is None
                assert after['ws']['model_revision'] == during['ws']['model_revision']
                record('r4_revoked_publish', label, {
                    'old_callback_error': err,
                    'draft_before': original_payload['scopes'][0].get('reason'),
                    'draft_after': json.loads(draft_after['payload'])['scopes'][0].get('reason'),
                    'formal': after['ws']['kano_status'],
                    'generation_status': after['ws']['kano_generation_status'],
                    'run_id': after['ws']['kano_generation_run_id'],
                    'revision_unchanged': after['ws']['model_revision'] == during['ws']['model_revision'],
                })
                restore()
                thread_mcp.close()
                # A fresh authorized run can still succeed afterwards.
                new_run = mcp_regen4(mcp_a, target_id, ebr)
                assert new_run['ok'], new_run
                restored_state = digest(pr4['project_ref'], ebr)
                assert restored_state['ws']['kano_generation_status'] == 'draft_ready'
                assert restored_state['ws']['kano_status'] == formal_before
                record('r4_revoked_publish', label + ':retry_after_restore', {
                    'ok': new_run['ok'], 'formal': restored_state['ws']['kano_status'],
                    'generation_status': restored_state['ws']['kano_generation_status'],
                })

            def revoke_branch_write():
                r = owner.call('transfer_branch_responsibility', {
                    'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                    'responsible_user_id': editor_b_id,
                    'idempotency_key': f'r4-transfer-revoke-{secrets.token_hex(5)}',
                })
                assert r['ok'], r

            def restore_branch_write():
                r = owner.call('transfer_branch_responsibility', {
                    'project_ref': pr4['project_ref'], 'branch_ref': ebr,
                    'responsible_user_id': editor_a_id,
                    'idempotency_key': f'r4-transfer-restore-{secrets.token_hex(5)}',
                })
                assert r['ok'], r

            paused_revocation_case('branch_write_transferred', revoke_branch_write, restore_branch_write)

            def revoke_membership():
                r = api.delete(f"/api/projects/{pr4['project_ref']}/members/{member_a['memberId']}")
                assert r.status_code == 200, r.text

            def restore_membership():
                r = api.post(f"/api/projects/{pr4['project_ref']}/members", json={'email': editor_a_email, 'role': 'editor'})
                assert r.status_code in (200, 201), r.text

            paused_revocation_case('membership_removed', revoke_membership, restore_membership)

            # Long-task publish recheck: revoke the delegated OAuth connection
            # itself while the model call is running.
            connections_before = editor_a.get('/api/oauth/connections')
            assert connections_before.status_code == 200, connections_before.text
            before_conn_ids = {c['id'] for c in connections_before.json()['connections']}
            revoked_token = issue_token(editor_a, client_id, redirect_uri)
            connections_after = editor_a.get('/api/oauth/connections')
            assert connections_after.status_code == 200, connections_after.text
            new_connection = next(
                c for c in connections_after.json()['connections']
                if c['id'] not in before_conn_ids
            )
            conn_create = create_draft_mcp4(mcp_a, ebr)
            assert conn_create['ok'], conn_create
            conn_target = branch_drafts(pr4['project_ref'], ebr, owner_user_id=editor_a_id)[-1]['draft_id']
            conn_before = next(
                d for d in digest(pr4['project_ref'], ebr)['drafts']
                if d['draft_id'] == conn_target
            )
            conn_original_reason = json.loads(conn_before['payload'])['scopes'][0]['reason']
            conn_thread_mcp = MCPCaller(BASE, revoked_token)
            conn_result = {}
            PAUSE_FILE.write_text('8', encoding='utf-8')
            def run_conn_revoked():
                conn_result.update(mcp_regen4(conn_thread_mcp, conn_target, ebr))
            t_revoke = threading.Thread(target=run_conn_revoked)
            t_revoke.start()
            for _ in range(150):
                if digest(pr4['project_ref'], ebr)['ws']['kano_generation_status'] == 'generating':
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            assert t_revoke.is_alive()
            revoked_connection = editor_a.delete(f"/api/oauth/connections/{new_connection['id']}")
            assert revoked_connection.status_code == 200, revoked_connection.text
            PAUSE_FILE.unlink(missing_ok=True)
            t_revoke.join(timeout=25)
            conn_err = (conn_result.get('body') or {}).get('error', {})
            assert not conn_result.get('ok'), conn_result
            assert conn_err.get('status') in (401, 403), conn_result
            conn_after = digest(pr4['project_ref'], ebr)
            conn_draft_after = next(d for d in conn_after['drafts'] if d['draft_id'] == conn_target)
            assert json.loads(conn_draft_after['payload'])['scopes'][0]['reason'] == conn_original_reason
            assert conn_after['ws']['kano_status'] == 'generated'
            assert conn_after['ws']['kano_generation_status'] == 'failed'
            assert conn_after['ws']['kano_generation_run_id'] is None
            record('r4_revoked_publish', 'delegated_connection_revoked', {
                'old_callback_error': conn_err,
                'connection': new_connection['id'],
                'formal': conn_after['ws']['kano_status'],
                'generation_status': conn_after['ws']['kano_generation_status'],
            })
            conn_thread_mcp.close()

            # R4-03 browser: same-page ActivityStreamSync receives HTTP/MCP
            # create/regenerate/failure/discard metadata via SSE, with cursor
            # continuation and no events on a non-target branch.
            baseline_browser = digest(pr_act, br_act)
            assert branch_drafts(pr_act, br_act) == [], baseline_browser
            baseline_cursor = (
                f"workspace:{baseline_browser['ws']['public_id']}:"
                f"{baseline_browser['ws']['activity_sequence']}"
            )
            other_before_browser = digest(pr_act, other_br)
            npm = shutil.which('npm.cmd') or shutil.which('npm')
            assert npm
            frontend_env = os.environ.copy()
            frontend_env.update({'VITE_API_URL': BASE, 'BROWSER': 'none'})
            frontend = subprocess.Popen(
                [npm, 'run', 'dev', '--', '--port', str(FRONTEND_PORT), '--strictPort'],
                cwd=str(WORKSPACE / 'frontend'), env=frontend_env,
                stdout=frontend_log, stderr=subprocess.STDOUT,
            )
            wait_http(FRONTEND + '/')
            from playwright.sync_api import sync_playwright
            playwright = sync_playwright().start()
            local_playwright = Path(os.environ.get('LOCALAPPDATA', '')) / 'ms-playwright'
            chrome_candidates = sorted(local_playwright.glob('chromium-*/chrome-win64/chrome.exe'))
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=str(chrome_candidates[-1]) if chrome_candidates else None,
            )
            browser_context = browser.new_context(locale='zh-CN', viewport={'width': 1440, 'height': 1000})
            page = browser_context.new_page()
            page.set_default_timeout(30000)
            page.add_init_script(
                "window.__r4Activity=[]; window.__r4Ready=[];"
                "window.addEventListener('workspace-activity', e=>window.__r4Activity.push(e.detail));"
                "window.addEventListener('workspace-sync-ready', e=>window.__r4Ready.push(e.detail));"
            )
            page.goto(FRONTEND + '/', wait_until='domcontentloaded')
            browser_login = page.evaluate(
                """async ({base,email,password}) => {
                    const r=await fetch(base+'/api/auth/login',{method:'POST',credentials:'include',
                        headers:{'Content-Type':'application/json'},
                        body:JSON.stringify({email,password})}); return r.status;}""",
                {'base': BASE, 'email': EMAIL, 'password': PASSWORD},
            )
            assert browser_login == 200, browser_login
            page.goto(
                f"{FRONTEND}/projects/{pr_act}/scope?branch={br_act}",
                wait_until='domcontentloaded',
            )
            page.wait_for_function(
                "() => Array.isArray(window.__r4Ready) && window.__r4Ready.length > 0",
                timeout=30000,
            )
            page_events_snapshot = lambda: page.evaluate("() => window.__r4Activity || []")
            browser_records = {
                'baseline_cursor': baseline_cursor,
                'baseline': baseline_browser['ws'],
                'other_branch_before': other_before_browser['ws'],
            }

            # 1) MCP create while paused: page must show generating and receive SSE.
            PAUSE_FILE.write_text('8', encoding='utf-8')
            mcp_bg = MCPCaller(BASE, issue_token(api, client_id, redirect_uri))
            bg_create_result = {}
            def bg_mcp_create():
                bg_create_result.update(create_draft_mcp4(mcp_bg, br_act, pr_act))
            browser_thread = threading.Thread(target=bg_mcp_create)
            browser_thread.start()
            for _ in range(160):
                if digest(pr_act, br_act)['ws']['kano_generation_status'] == 'generating':
                    break
                time.sleep(0.05)
            page.wait_for_function(
                "() => document.body.innerText.includes('AI 正在评估中，请稍候...')",
                timeout=20000,
            )
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 1", timeout=20000,
            )
            page.screenshot(path=str(OUT / 'r4-sse-generating.png'), full_page=False)
            browser_records['creating'] = {
                'body_contains_generating': 'AI 正在评估中，请稍候...' in page.locator('body').inner_text(),
                'events': page_events_snapshot(),
            }
            PAUSE_FILE.unlink(missing_ok=True)
            browser_thread.join(timeout=25)
            assert bg_create_result.get('ok'), bg_create_result
            browser_draft = branch_drafts(pr_act, br_act, owner_user_id=1)[-1]['draft_id']
            page.wait_for_function(
                "() => !document.body.innerText.includes('AI 正在评估中，请稍候...')",
                timeout=20000,
            )
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 2", timeout=20000,
            )
            page.screenshot(path=str(OUT / 'r4-sse-created.png'), full_page=False)
            browser_records['created'] = {
                'draft_id': browser_draft,
                'body_tail': page.locator('body').inner_text()[:1600],
                'events': page_events_snapshot(),
            }
            record('r4_browser_sse', 'progress_created', {
                'events': page_events_snapshot(),
            })

            # 2) HTTP regenerate while paused: same-page SSE shows generating again.
            PAUSE_FILE.write_text('8', encoding='utf-8')
            http_thread_client = httpx.Client(
                base_url=BASE, trust_env=False, timeout=60.0, cookies=api.cookies,
            )
            bg_http_result = {}
            def bg_http_regen():
                r = http_thread_client.post(
                    '/api/scope_generation_drafts/' + browser_draft + '/regenerate',
                    params={'branch': br_act}, json={'user_feedback': 'r4-browser-http'},
                )
                bg_http_result.update(status=r.status_code, body=r.text[:300])
            browser_http_thread = threading.Thread(target=bg_http_regen)
            browser_http_thread.start()
            for _ in range(160):
                if digest(pr_act, br_act)['ws']['kano_generation_status'] == 'generating':
                    break
                time.sleep(0.05)
            page.wait_for_function(
                "() => document.body.innerText.includes('AI 正在评估中，请稍候...')",
                timeout=20000,
            )
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 3", timeout=20000,
            )
            browser_records['regenerating_http'] = {
                'events': page_events_snapshot(),
                'body_contains_generating': 'AI 正在评估中，请稍候...' in page.locator('body').inner_text(),
            }
            record('r4_browser_sse', 'progress_regenerating_http', {
                'events': page_events_snapshot(),
            })
            PAUSE_FILE.unlink(missing_ok=True)
            browser_http_thread.join(timeout=25)
            http_thread_client.close()
            assert bg_http_result.get('status') == 200, bg_http_result
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 4", timeout=20000,
            )
            page.wait_for_function(
                "() => !document.body.innerText.includes('AI 正在评估中，请稍候...')",
                timeout=20000,
            )

            # 3) MCP regenerate failure: SSE shows failed state and stays on same page.
            FAIL_FILE.write_text('1', encoding='utf-8')
            browser_mcp_failure = mcp_regen4(owner, browser_draft, br_act, pr_act)
            FAIL_FILE.unlink(missing_ok=True)
            assert not browser_mcp_failure['ok'], browser_mcp_failure
            for _ in range(80):
                if digest(pr_act, br_act)['ws']['kano_generation_status'] == 'failed':
                    break
                time.sleep(0.05)
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 6", timeout=20000,
            )
            page.wait_for_function(
                "() => document.body.innerText.includes('Kano 分析失败，请重试或重置后重新生成。')",
                timeout=20000,
            )
            page.screenshot(path=str(OUT / 'r4-sse-failed.png'), full_page=False)
            browser_records['failed'] = {
                'error': browser_mcp_failure.get('body', {}).get('error'),
                'events': page_events_snapshot(),
                'body_tail': page.locator('body').inner_text()[:1600],
            }
            record('r4_browser_sse', 'progress_failed', {
                'events': page_events_snapshot(),
            })

            # 4) MCP discard current draft: one more SSE metadata event.
            browser_discard = call(owner, 'discard_generation_draft', {
                'kind': 'scope', 'draft_id': browser_draft,
            })
            assert browser_discard['ok'], browser_discard
            for _ in range(80):
                if digest(pr_act, br_act)['ws']['kano_generation_status'] is None:
                    break
                time.sleep(0.05)
            page.wait_for_function(
                "() => (window.__r4Activity || []).length >= 7", timeout=20000,
            )
            page.screenshot(path=str(OUT / 'r4-sse-discarded.png'), full_page=False)
            browser_records['discarded'] = {
                'events': page_events_snapshot(),
                'body_tail': page.locator('body').inner_text()[:1600],
            }

            final_browser = digest(pr_act, br_act)
            db_browser_events = ws_events(act_ws, baseline_browser['ws']['activity_sequence'])
            page_activity = page_events_snapshot()
            page_sequences = [e.get('sequence') for e in page_activity]
            assert page_sequences == [e['sequence'] for e in db_browser_events], (
                page_sequences, [e['sequence'] for e in db_browser_events], page_activity,
            )
            assert len(page_sequences) == len(set(page_sequences))
            page_types = [e.get('eventType') for e in page_activity]
            expected_types = [e['event_type'] for e in db_browser_events]
            assert page_types == expected_types, (page_types, expected_types)
            assert all(e.get('requiresProjection') is False for e in page_activity), page_activity
            assert all(e.get('actorUserId') == 1 for e in page_activity), page_activity
            assert final_browser['ws']['model_revision'] == baseline_browser['ws']['model_revision']
            assert branch_drafts(pr_act, br_act) == []
            browser_records['final'] = {
                'ws': final_browser['ws'],
                'db_event_types': expected_types,
                'page_sequences': page_sequences,
                'model_revision_unchanged': final_browser['ws']['model_revision'] == baseline_browser['ws']['model_revision'],
            }

            # Old cursor continues with exactly the new events; the new cursor
            # yields no duplicate activity. Both are real browser EventSources.
            stream_url = f"{BASE}/api/projects/{pr_act}/events?branch={br_act}"
            stream_js = """async ({url, after, maxEvents, timeoutMs}) => await new Promise(resolve => {
                const out={ready:null,activities:[],cursor:null,expired:null};
                const es=new EventSource(url+'&after='+encodeURIComponent(after),{withCredentials:true});
                let timer=setTimeout(finish,timeoutMs);
                let doneTimer=null;
                function finish(){clearTimeout(timer); if(doneTimer)clearTimeout(doneTimer);
                    es.close(); resolve(out);}
                es.addEventListener('ready',e=>{out.ready=JSON.parse(e.data);});
                es.addEventListener('activity',e=>{
                    out.activities.push(JSON.parse(e.data));
                    if(maxEvents>0 && out.activities.length>=maxEvents){
                        if(doneTimer)clearTimeout(doneTimer); doneTimer=setTimeout(finish,150);
                    }
                });
                es.addEventListener('cursor',e=>{out.cursor=JSON.parse(e.data);});
                es.addEventListener('cursor_expired',e=>{out.expired=JSON.parse(e.data);finish();});
                es.onerror=()=>{};
            })"""
            old_resume = page.evaluate(stream_js, {
                'url': stream_url, 'after': baseline_cursor,
                'maxEvents': len(db_browser_events), 'timeoutMs': 9000,
            })
            assert [e['sequence'] for e in old_resume['activities']] == [e['sequence'] for e in db_browser_events], old_resume
            assert len({e['sequence'] for e in old_resume['activities']}) == len(old_resume['activities'])
            assert old_resume['expired'] is None, old_resume
            browser_records['old_cursor_resume'] = old_resume
            final_cursor = f"workspace:{final_browser['ws']['public_id']}:{final_browser['ws']['activity_sequence']}"
            new_resume = page.evaluate(stream_js, {
                'url': stream_url, 'after': final_cursor, 'maxEvents': 0, 'timeoutMs': 2200,
            })
            assert new_resume['activities'] == [], new_resume
            assert new_resume['ready']['cursor'] == final_cursor, new_resume
            browser_records['new_cursor_no_duplicate'] = new_resume
            assert digest(pr_act, other_br)['ws'] == other_before_browser['ws'], 'non-target branch moved'
            browser_records['other_branch_unchanged'] = True
            browser_records['screenshots'] = [
                str(OUT / 'r4-sse-generating.png'), str(OUT / 'r4-sse-created.png'),
                str(OUT / 'r4-sse-failed.png'), str(OUT / 'r4-sse-discarded.png'),
            ]
            evidence['screenshots'].extend(browser_records['screenshots'])
            record('r4_browser_sse', 'same_page', browser_records)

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
