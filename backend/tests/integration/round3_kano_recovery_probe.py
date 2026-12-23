"""Round 3 real interrupted-Kano recovery probe.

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
    "E:/CodexTemp/RequirementSpace-Workbench/progress_r3_evidence_20261222",
))
OUT = EVIDENCE_ROOT / (
    "recovery-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
)
BACKEND_PORT = int(os.environ.get("ROUND2_BACKEND_PORT", "53881"))
FRONTEND_PORT = int(os.environ.get("ROUND2_FRONTEND_PORT", "51581"))
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND = f"http://127.0.0.1:{FRONTEND_PORT}"
EMAIL = "round2-probe@example.test"
PASSWORD = "round2-probe-password"
PAUSE_FILE = OUT / "pause.flag"
FAIL_FILE = OUT / "fail.flag"

SERVER_CODE = r'''import os, time, uvicorn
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
        import asyncio; await asyncio.sleep(float(Path(pause_file).read_text() or "5"))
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
    if "全面版" in requirement_text:
        strategy = "comprehensive"
    else:
        strategy = "balanced"
    results = []
    for feature in feature_tree.get("features", []):
        category, better, worse = ("A", 0.5, -0.4) if strategy == "comprehensive" else ("O", 0.8, -0.7)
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

            for num in range(3):
                res=api.post('/api/generation_choice_groups',params={'branch':br},json={'project_id':pr,'generation_type':'scope'})
                data=res.json()
                assert res.status_code==200 and data.get('status')=='open' and data.get('successCount')==2 and data.get('failureCount')==0, data
                record('default_candidate',str(num),[res.status_code,data.get('status'),data.get('successCount'),data.get('failureCount'),[c.get('error') for c in data.get('choices',[])]])
            a=owner.call('set_scope_kano',{'project_ref':pr,'branch_ref':br,'status':'skipped','idempotency_key':'preboot-skip'})
            assert a['ok']
            def capture(tag):
                record('interruption',tag,{'db':snap(),'stage':stage(read_stage(pr,br),'scope'),'detail':detail(pr,br).get('kanoGenerationStatus')})
            def assert_recovered(tag, active_state, draft_ids):
                state=snap()
                assert state['ws']['kano_status']=='skipped', state
                assert state['ws']['kano_generation_status']=='failed', state
                assert state['ws']['kano_generation_run_id'] is None, state
                assert state['ws']['model_revision']==active_state['ws']['model_revision'], (tag,state)
                assert state['ws']['activity_sequence']==active_state['ws']['activity_sequence'], (tag,state)
                assert state['events']==active_state['events'], (tag,state)
                assert state['ids']==draft_ids, (tag,state)
                scope=stage(read_stage(pr,br),'scope')
                assert scope['analysisStatus']['status']=='failed', scope
                assert scope['contentComplete'] is False and scope['transitionAvailable'] is False, scope
                assert detail(pr,br).get('kanoGenerationStatus')=='failed'
                hydrated=hydrate(pr,br)
                assert hydrated['stageProgress']['stages'][2]['analysisStatus']['status']=='failed'
                assert hydrated['modelRevision']==active_state['ws']['model_revision']
                record('recovery',tag,{'db':state,'stage':scope,'detail':detail(pr,br),'hydrate_revision':hydrated['modelRevision']})
            capture('pre')
            PAUSE_FILE.write_text('80')
            def gen():
                try:
                    with httpx.Client(base_url=BASE,trust_env=False,timeout=99,cookies=api.cookies) as client:
                        client.post('/api/scope_generation_drafts',params={'branch':br},json={'project_id':pr})
                except httpx.TransportError:
                    pass
            th=threading.Thread(target=gen,daemon=True)
            th.start()
            for _ in range(150):
                if snap()['ws']['kano_generation_status']=='generating':break
                time.sleep(.05)
            assert th.is_alive() and snap()['ws']['kano_generation_status']=='generating'
            capture('active')
            active_create=snap()
            owner.close()
            owner=None
            backend.terminate()
            backend.wait(timeout=15)
            th.join(timeout=10)
            PAUSE_FILE.unlink(missing_ok=True)
            for i in range(2):
                backend=subprocess.Popen([sys.executable,'-c',SERVER_CODE],cwd=str(WORKSPACE),env=env,stdout=backend_log,stderr=subprocess.STDOUT)
                wait_http(BASE+'/api/health')
                assert api.post('/api/auth/login',json={'email':EMAIL,'password':PASSWORD}).status_code==200
                capture('restart'+str(i))
                assert_recovered('restart'+str(i), active_create, [])
                if i==0:
                    backend.terminate()
                    backend.wait(timeout=15)
            # Web hint + real refusal while content is incomplete + explicit retry to success.
            npm=shutil.which('npm.cmd') or shutil.which('npm')
            assert npm
            frontend_env=os.environ.copy(); frontend_env.update({'VITE_API_URL':BASE,'BROWSER':'none'})
            frontend=subprocess.Popen([npm,'run','dev','--','--port',str(FRONTEND_PORT),'--strictPort'],cwd=str(WORKSPACE/'frontend'),env=frontend_env,stdout=frontend_log,stderr=subprocess.STDOUT)
            wait_http(FRONTEND+'/')
            from playwright.sync_api import sync_playwright
            playwright=sync_playwright().start()
            local_playwright=Path(os.environ.get('LOCALAPPDATA',''))/'ms-playwright'
            chrome_candidates=sorted(local_playwright.glob('chromium-*/chrome-win64/chrome.exe'))
            browser=playwright.chromium.launch(headless=True,executable_path=str(chrome_candidates[-1]) if chrome_candidates else None)
            context=browser.new_context(locale='zh-CN',viewport={'width':1440,'height':1000})
            page=context.new_page(); page.set_default_timeout(25000)
            page.goto(FRONTEND+'/',wait_until='domcontentloaded')
            login_status=page.evaluate("""async ({base,email,password}) => {
                const r=await fetch(base+'/api/auth/login',{method:'POST',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify({email,password})}); return r.status;}""",{'base':BASE,'email':EMAIL,'password':PASSWORD})
            assert login_status==200,login_status
            page.goto(f"{FRONTEND}/projects/{pr}/scope?branch={br}",wait_until='domcontentloaded')
            page.wait_for_function("() => (document.body?.innerText || '').includes('Kano 分析失败，请重试或重置后重新生成。')",timeout=30000)
            ui={"url":page.url,"body":page.locator('body').inner_text()[:2200],"nav":page.locator('nav').inner_text()}
            page.screenshot(path=str(OUT/'r3-recovery-web-failed.png'),full_page=False)
            evidence['screenshots'].append(str(OUT/'r3-recovery-web-failed.png'))
            record('recovery','web_hint',ui)
            rejected=api.post(f'/api/projects/{pr}/stage-transition',params={'branch':br},json={'action':'enter_preview','force':False})
            assert rejected.status_code==200,rejected.text
            assert rejected.json().get('status')!='unlocked',rejected.json()
            record('recovery','transition_without_complete_content',rejected.json())
            retry=api.post('/api/scope_generation_drafts',params={'branch':br},json={'project_id':pr})
            assert retry.status_code==200,retry.text
            retry_draft=retry.json()['draftId']
            after_retry=draft_state(pr,br)
            assert after_retry['ws']['kano_status']=='skipped'
            assert after_retry['ws']['kano_generation_status']=='draft_ready'
            assert retry_draft in [d['draft_id'] for d in after_retry['drafts']]
            record('recovery','explicit_retry_create_success',{'status':retry.status_code,'draft':retry.json(),'db':after_retry})
            browser.close(); browser=None
            playwright.stop(); playwright=None
            # Real regeneration interruption: old draft remains until a successful retry.
            baseline_regen=draft_state(pr,br)
            original_draft=next(d for d in baseline_regen['drafts'] if d['draft_id']==retry_draft)
            PAUSE_FILE.write_text('80')
            paused_regen={}
            def gen_regen():
                try:
                    with httpx.Client(base_url=BASE,trust_env=False,timeout=99,cookies=api.cookies) as client:
                        resp=client.post('/api/scope_generation_drafts/'+retry_draft+'/regenerate',params={'branch':br},json={'user_feedback':'recovery-regen'})
                        paused_regen.update(code=resp.status_code)
                except httpx.TransportError:
                    pass
            th2=threading.Thread(target=gen_regen,daemon=True)
            th2.start()
            for _ in range(150):
                if snap()['ws']['kano_generation_status']=='generating':break
                time.sleep(.05)
            assert th2.is_alive() and snap()['ws']['kano_generation_status']=='generating'
            capture('regen_active')
            active_regen=snap()
            backend.terminate(); backend.wait(timeout=15); th2.join(timeout=10)
            PAUSE_FILE.unlink(missing_ok=True)
            for i in range(2):
                backend=subprocess.Popen([sys.executable,'-c',SERVER_CODE],cwd=str(WORKSPACE),env=env,stdout=backend_log,stderr=subprocess.STDOUT)
                wait_http(BASE+'/api/health')
                assert api.post('/api/auth/login',json={'email':EMAIL,'password':PASSWORD}).status_code==200
                capture('regen_restart'+str(i))
                assert_recovered('regen_restart'+str(i),active_regen,[retry_draft])
                # archive the full state on each pass
                record('recovery','regen_restart'+str(i),{'db':snap(),'stage':stage(read_stage(pr,br),'scope'),'detail':detail(pr,br),'draft_before':original_draft,'drafts':draft_state(pr,br)['drafts']})
                if i==0:
                    backend.terminate(); backend.wait(timeout=15)
            regen_retry=api.post('/api/scope_generation_drafts/'+retry_draft+'/regenerate',params={'branch':br},json={'user_feedback':'recovery-regen-second'})
            assert regen_retry.status_code==200,regen_retry.text
            after_regen_retry=draft_state(pr,br)
            assert after_regen_retry['ws']['kano_status']=='skipped'
            assert after_regen_retry['ws']['kano_generation_status']=='draft_ready'
            assert retry_draft in [d['draft_id'] for d in after_regen_retry['drafts']]
            record('recovery','explicit_retry_regenerate_success',{'status':regen_retry.status_code,'body':regen_retry.json(),'db':after_regen_retry})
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
