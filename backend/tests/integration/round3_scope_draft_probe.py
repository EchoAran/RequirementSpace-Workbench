"""Round 3 real scope-candidate/draft lifecycle probe.

Run from the repository root with the project's venv:
  .venv/Scripts/python.exe backend/tests/integration/round3_scope_draft_probe.py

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
    "E:/CodexTemp/RequirementSpace-Workbench/progress_r3_evidence_20261222",
))
OUT = EVIDENCE_ROOT / (
    "scope-draft-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = int(os.environ.get("ROUND2_BACKEND_PORT", "53871"))
FRONTEND_PORT = int(os.environ.get("ROUND2_FRONTEND_PORT", "51571"))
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


            pr,br=p03['project_ref'],p03['branch_ref']
            def snap():
                a=draft_state(pr,br)
                return {'ids':[d['draft_id'] for d in a['drafts']], 'ws':a['ws'], 'events':len(a['workspace_events'])}
            def post_group(count='omit'):
                body={'project_id':pr,'generation_type':'scope'}
                if count != 'omit':
                    body['candidate_count']=count
                res=api.post('/api/generation_choice_groups',params={'branch':br},json=body)
                return res, res.json()
            # Default candidate count is 2; concurrency must not share the request session.
            for attempt in range(3):
                res,data=post_group('omit')
                assert res.status_code==200 and data.get('status')=='open', data
                assert data.get('successCount')==2 and data.get('failureCount')==0, data
                assert len(data.get('choices',[]))==2, data
                assert all(c.get('status')=='candidate' for c in data['choices']), data
                reasons=[c['payload']['scopes'][0]['reason'] for c in data['choices']]
                assert len(set(reasons))==2, reasons
                record('default_candidate',str(attempt),[res.status_code,data.get('status'),data.get('successCount'),data.get('failureCount'),[c.get('error') for c in data.get('choices',[])],reasons])
            for count in [1,2]:
                res,data=post_group(count)
                assert res.status_code==200 and data.get('status')=='open', data
                assert data.get('successCount')==count and data.get('failureCount')==0, data
                assert all(c.get('status')=='candidate' for c in data['choices']), data
                record('choices',str(count),[res.status_code,data.get('status'),data.get('successCount'),data.get('failureCount'),[c.get('error') for c in data.get('choices',[])],[c['payload']['scopes'][0]['reason'] for c in data['choices']]])
            # Duplicate outputs are still deduplicated, never an IllegalStateChangeError.
            DUPLICATE_FILE.write_text('1',encoding='utf-8')
            res,dup=post_group(2)
            DUPLICATE_FILE.unlink(missing_ok=True)
            assert res.status_code==200 and dup.get('successCount')==1 and dup.get('failureCount')==0, dup
            assert all(c.get('status')!='failed' for c in dup['choices']), dup
            record('round3','duplicate_output',[res.status_code,dup.get('status'),dup.get('successCount'),dup.get('failureCount'),[c.get('error') for c in dup['choices']]])
            # One real candidate failure remains partial success, not a shared-session error.
            FAIL_STRATEGY_FILE.write_text('全面版',encoding='utf-8')
            res,partial=post_group(2)
            FAIL_STRATEGY_FILE.unlink(missing_ok=True)
            assert res.status_code==200 and partial.get('successCount')==1 and partial.get('failureCount')==1, partial
            errors=[c.get('error') for c in partial['choices'] if c.get('error')]
            assert len(errors)==1 and 'synthetic single-candidate' in errors[0]['message'] and 'IllegalState' not in str(errors), errors
            record('round3','single_candidate_failure',[res.status_code,partial.get('status'),partial.get('successCount'),partial.get('failureCount'),errors])
            # Upper bound: enable all five strategies and request more than max.
            for suffix in range(2, 6):
                write("write_feature", pr, br, {
                    "name": f"Reserve pickup extra {suffix}",
                    "description": f"extra pickup capability {suffix}",
                })
            cfg=api.get(f'/api/projects/{pr}/configuration/generation-strategies')
            assert cfg.status_code==200, cfg.text
            cfg_data=cfg.json()
            strategies=cfg_data['strategies']
            for item in strategies:
                item['enabled']=True
            updated_cfg=api.put(f'/api/projects/{pr}/configuration/generation-strategies',json={'enabled':True,'candidate_count':5,'strategies':strategies})
            assert updated_cfg.status_code==200, updated_cfg.text
            res,upper=post_group(99)
            assert res.status_code==200 and upper.get('status')=='open', upper
            assert upper.get('successCount')==5 and upper.get('failureCount')==0, upper
            scope_sets={frozenset((s['feature_id'], str(s['scope_status']).lower()) for s in c['payload']['scopes']) for c in upper['choices']}
            assert len(scope_sets)==5, upper
            record('round3','upper_bound',[res.status_code,upper.get('status'),upper.get('successCount'),upper.get('failureCount'),[c.get('error') for c in upper['choices']]])
            # Regenerate a group through its formal HTTP route (configured count 5).
            regen_group=api.post(f'/api/projects/{pr}/choice_groups/{upper["id"]}/regenerate',params={'branch':br})
            assert regen_group.status_code==200, regen_group.text
            regen_data=regen_group.json()
            assert regen_data.get('successCount')==5 and regen_data.get('failureCount')==0, regen_data
            record('round3','regenerated_group',[regen_group.status_code,regen_data.get('status'),regen_data.get('successCount'),regen_data.get('failureCount')])

            # HTTP and MCP both call the formal scope candidate path; neither changes
            # formal Scope/Kano facts, model revision or stage unlock before adoption.
            before_candidate=snap()
            mcp_group=owner.call('generate_candidate_group',{
                'project_ref':pr,'branch_ref':br,'generation_type':'scope',
                'candidate_count':1,'idempotency_key':f'r3-mcp-group-{secrets.token_hex(4)}',
            })
            assert mcp_group['ok'], mcp_group
            mcp_body=mcp_group['body']
            mcp_group_id=mcp_body.get('id') or (mcp_body.get('result') or {}).get('id')
            mcp_choices=mcp_body.get('choices') or (mcp_body.get('result') or {}).get('choices') or []
            assert mcp_body.get('successCount', mcp_body.get('success_count', (mcp_body.get('result') or {}).get('successCount')))==1, mcp_body
            assert mcp_group_id is not None, mcp_body
            assert len(mcp_choices)==1, mcp_body
            got=owner.call('get_candidate_group',{'project_ref':pr,'branch_ref':br,'group_ref':str(mcp_group_id)})
            assert got['ok'], got
            after_candidate=snap()
            assert after_candidate['ws']['model_revision']==before_candidate['ws']['model_revision']
            assert after_candidate['ws']['unlocked_stages']==before_candidate['ws']['unlocked_stages']
            assert after_candidate['ws']['kano_status']==before_candidate['ws']['kano_status']=='missing'
            assert draft_state(pr,br)['counts']['feature_scopes']==0
            record('round3','http_mcp_unadopted',{'before':before_candidate,'after':after_candidate,'mcp_group':mcp_body,'mcp_get':got['body']})
            # MCP discard one generated group; still no formal scope content.
            mcp_discard=owner.call('discard_candidate_group',{
                'project_ref':pr,'branch_ref':br,'group_id':int(mcp_group_id),
                'idempotency_key':f'r3-mcp-discard-{secrets.token_hex(4)}',
            })
            assert mcp_discard['ok'], mcp_discard
            after_mcp_discard=snap()
            assert after_mcp_discard['ws']['model_revision']==after_candidate['ws']['model_revision']
            assert after_mcp_discard['ws']['unlocked_stages']==after_candidate['ws']['unlocked_stages']
            assert after_mcp_discard['ws']['kano_status']=='missing'
            record('round3','mcp_discard_unadopted',{'after':after_mcp_discard,'discard':mcp_discard['body']})
            for action in ['skipped','skipped','missing','missing']:
                before=snap()
                key='dup-'+secrets.token_hex(6)
                args={'project_ref':pr,'branch_ref':br,'status':action,'idempotency_key':key}
                a=owner.call('set_scope_kano',args)
                b=snap()
                rep=owner.call('set_scope_kano',args)
                record('repeat',key,[action,a['ok'],rep['ok'],before,b,snap()])
            a=create_draft(pr,br)['body']['draftId']
            def test(label,replace):
                paused={}
                def regen():
                    with httpx.Client(base_url=BASE,trust_env=False,timeout=35,cookies=api.cookies) as client:
                        resp=client.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'new'})
                        paused.update(code=resp.status_code,body=resp.text[:330])
                PAUSE_FILE.write_text('6')
                t=threading.Thread(target=regen)
                t.start()
                for _ in range(100):
                    if snap()['ws']['kano_generation_status']=='generating':break
                    time.sleep(.05)
                time.sleep(.5)
                assert t.is_alive()
                obs={'old_id':a,'during':snap()}
                PAUSE_FILE.unlink(missing_ok=True)
                resp=api.delete('/api/scope_generation_drafts/'+a,params={'branch':br})
                obs.update(discard=resp.status_code,after_discard=snap())
                if replace:
                    b=create_draft(pr,br)
                    obs.update(new_id=b['body']['draftId'],after_new=snap())
                obs['was_running']=t.is_alive()
                t.join()
                obs.update(old_callback=paused,final=snap())
                assert obs['old_callback']['code']==409, obs['old_callback']
                assert 'generation_run_invalidated' in obs['old_callback']['body'], obs['old_callback']
                assert a not in obs['final']['ids'], obs['final']
                if replace:
                    assert obs['new_id'] in obs['final']['ids'], obs['final']
                assert obs['final']['ws']['kano_status']=='missing'
                assert obs['final']['ws']['model_revision']==obs['during']['ws']['model_revision']
                record('overlap',label,obs)
            test('discard_new',True)
            a=create_draft(pr,br)['body']['draftId']
            test('discard_only',False)
            # Adoption during regeneration: old callback is invalidated, formal generated wins.
            a=create_draft(pr,br)['body']['draftId']
            paused={}
            def regen_adopt():
                with httpx.Client(base_url=BASE,trust_env=False,timeout=35,cookies=api.cookies) as client:
                    resp=client.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'adopt-new'})
                    paused.update(code=resp.status_code,body=resp.text[:330])
            PAUSE_FILE.write_text('6',encoding='utf-8')
            t=threading.Thread(target=regen_adopt)
            t.start()
            for _ in range(100):
                if snap()['ws']['kano_generation_status']=='generating':break
                time.sleep(.05)
            time.sleep(.3)
            assert t.is_alive()
            PAUSE_FILE.unlink(missing_ok=True)
            confirm=api.post('/api/scope_generation_drafts/'+a+'/confirm',params={'branch':br},headers={'X-Model-Revision':str(revision(pr,br))})
            assert confirm.status_code==200, confirm.text
            after_confirm=snap()
            t.join(timeout=20)
            after_adopt_callback=snap()
            assert paused['code']==409 and 'generation_run_invalidated' in paused['body'], paused
            assert a not in after_adopt_callback['ids'], after_adopt_callback
            assert after_adopt_callback['ws']['kano_status']=='generated'
            assert after_confirm['ws']['kano_status']=='generated'
            record('overlap','adopt_during_regeneration',{
                'old_id':a,'confirm':confirm.json(),'after_confirm':after_confirm,
                'old_callback':paused,'final':after_adopt_callback,
            })
            # Release-before-discard order: old callback succeeds normally, then discard removes it.
            a=create_draft(pr,br)['body']['draftId']
            paused={}
            def regen_complete():
                with httpx.Client(base_url=BASE,trust_env=False,timeout=35,cookies=api.cookies) as client:
                    resp=client.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'complete-first'})
                    paused.update(code=resp.status_code,body=resp.text[:330])
            PAUSE_FILE.write_text('3',encoding='utf-8')
            t=threading.Thread(target=regen_complete)
            t.start()
            for _ in range(100):
                if snap()['ws']['kano_generation_status']=='generating':break
                time.sleep(.05)
            assert t.is_alive()
            PAUSE_FILE.unlink(missing_ok=True)
            t.join(timeout=20)
            released=snap()
            assert paused['code']==200, paused
            released_drafts=draft_state(pr,br)['drafts']
            assert a in [d['draft_id'] for d in released_drafts]
            released_row=next(d for d in released_drafts if d['draft_id']==a)
            released_payload=json.loads(released_row['payload']) if isinstance(released_row['payload'],str) else released_row['payload']
            assert released_payload.get('branch_name')==released['ws']['name']
            assert released_payload.get('head_commit_id') is not None
            assert released_payload.get('workspace_id')==released['ws']['id']
            discarded=api.delete('/api/scope_generation_drafts/'+a,params={'branch':br})
            assert discarded.status_code==200, discarded.text
            final_complete_first=snap()
            assert a not in final_complete_first['ids']
            record('release_order','complete_then_discard',{'released':released,'old_callback':paused,'after_discard':final_complete_first})
            # Consecutive regenerations of the same draft: only the latest run may publish.
            a=create_draft(pr,br)['body']['draftId']
            regen_results={}
            def regen_consecutive(name, feedback):
                with httpx.Client(base_url=BASE,trust_env=False,timeout=35,cookies=api.cookies) as client:
                    resp=client.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':feedback})
                    regen_results[name]=(resp.status_code,resp.text[:330])
            PAUSE_FILE.write_text('6',encoding='utf-8')
            t1=threading.Thread(target=regen_consecutive,args=('first','first-run'))
            t1.start()
            run1=None
            for _ in range(100):
                cur=snap()
                if cur['ws']['kano_generation_status']=='generating' and cur['ws']['kano_generation_run_id']:
                    run1=cur['ws']['kano_generation_run_id']; break
                time.sleep(.05)
            assert run1
            t2=threading.Thread(target=regen_consecutive,args=('second','second-run'))
            t2.start()
            run2=None
            for _ in range(100):
                cur=snap()
                if cur['ws']['kano_generation_run_id'] and cur['ws']['kano_generation_run_id']!=run1:
                    run2=cur['ws']['kano_generation_run_id']; break
                time.sleep(.05)
            assert run2 and run2!=run1
            assert t1.is_alive() and t2.is_alive()
            PAUSE_FILE.unlink(missing_ok=True)
            t1.join(timeout=20); t2.join(timeout=20)
            after_consecutive=snap()
            assert regen_results['first'][0]==409, regen_results
            assert regen_results['second'][0]==200, regen_results
            assert 'generation_run_invalidated' in regen_results['first'][1]
            assert a in after_consecutive['ids']
            record('round3','consecutive_regenerate',{'old_run':run1,'new_run':run2,'first':regen_results['first'],'second':regen_results['second'],'final':after_consecutive})
            # Viewer cannot regenerate/discard a scope draft; draft and main branch remain untouched.
            viewer_email=f"r3-viewer-{secrets.token_hex(3)}@example.test"
            viewer_api=httpx.Client(base_url=BASE,trust_env=False,timeout=60.0)
            assert viewer_api.post('/api/auth/register',json={'email':viewer_email,'password':PASSWORD}).status_code==200
            assert viewer_api.post('/api/auth/login',json={'email':viewer_email,'password':PASSWORD}).status_code==200
            member=api.post(f'/api/projects/{pr}/members',json={'email':viewer_email,'role':'viewer'})
            assert member.status_code in (200,201), member.text
            viewer_regen=viewer_api.post('/api/scope_generation_drafts/'+a+'/regenerate',params={'branch':br},json={'user_feedback':'viewer'})
            viewer_discard=viewer_api.delete('/api/scope_generation_drafts/'+a)
            assert viewer_regen.status_code==403, viewer_regen.text
            assert viewer_discard.status_code==403, viewer_discard.text
            after_viewer=snap()
            assert a in after_viewer['ids']
            main_before=db_state(pr,'main')
            assert db_state(pr,'main')['ws']['kano_status']=='missing'
            record('round3','cross_user_branch',{'viewer_regen':viewer_regen.status_code,'viewer_discard':viewer_discard.status_code,'after':after_viewer,'main':main_before})
            print('completed')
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
