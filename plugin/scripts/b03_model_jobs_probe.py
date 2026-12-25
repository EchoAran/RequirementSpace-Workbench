"""B03 controlled-model generation, prototype job, restart, and export probe."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03" / "model_jobs"


class ModelHandler(BaseHTTPRequestHandler):
    payload: dict = {}
    received: list[dict] = []
    delay: float = 0.0

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        ModelHandler.received.append({"path": self.path, "body": json.loads(body)})
        if ModelHandler.delay:
            time.sleep(ModelHandler.delay)
        content = json.dumps(ModelHandler.payload, ensure_ascii=False)
        response = json.dumps(
            {
                "id": "b03-model",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        return


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        while time.time() < deadline:
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise RuntimeError(f"service did not start: {url}")


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    model_base = f"http://127.0.0.1:{server.server_address[1]}"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = OUT / "model_jobs.db"
    env = os.environ.copy()
    env.update(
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

    def start():
        log = (OUT / "backend.log").open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(WORKSPACE), env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        wait_http(f"{base}/api/health")
        return proc, log

    def stop(proc, log):
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        log.close()

    evidence: dict = {"checks": {}}
    proc, log = start()
    try:
        with httpx.Client(base_url=base, trust_env=False, timeout=40.0) as api:
            email = f"b03-model-{secrets.token_hex(4)}@example.test"
            password = "b03-model-password"
            assert api.post("/api/auth/register", json={"email": email, "password": password}).status_code == 200
            assert api.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200

            # No-model account fails closed for model-dependent capabilities.
            no_model = api.post("/api/actor_generation_drafts", json={"user_requirements": "Support online ordering"})
            evidence["checks"]["no_model_fails_closed"] = {
                "status": no_model.status_code,
                "error": no_model.json().get("detail") if no_model.headers.get("content-type", "").startswith("application/json") else no_model.text[:200],
            }

            configured = api.put(
                "/api/account/llm-config", json={"api_url": model_base, "api_key": "controlled-key", "model_name": "controlled-model"}
            )
            assert configured.status_code == 200, configured.text

            ModelHandler.payload = {"actors": [{"actor_name": "买家", "actor_description": "提交订单的人"}]}
            actor_inline = api.post("/api/actor_generation_drafts", json={"user_requirements": "Support online ordering"})
            ModelHandler.payload = {
                "scenario_acceptance_criteria": [
                    {"scenario_id": 1, "acceptance_criteria": ["给定用户已登录工作台", "当用户提交结构化场景时，系统返回验收建议", "则建议包含可验证的验收条件"]}
                ]
            }
            ac_inline = api.post(
                "/api/capabilities/generate/acceptance-criteria",
                json={"scenario": {"name": "Submit order", "content": "A buyer submits an order."}, "userRequirements": "Support ordering"},
            )
            projects_after_inline = api.get("/api/projects")
            evidence["checks"]["controlled_model_inline"] = {
                "actor_status": actor_inline.status_code,
                "actor_count": len((actor_inline.json() or {}).get("actors", [])) if actor_inline.headers.get("content-type", "").startswith("application/json") else -1,
                "ac_status": ac_inline.status_code,
                "ac_count": len(((ac_inline.json() or {}).get("result") or {}).get("acceptance_criteria", [])) if ac_inline.status_code == 200 else -1,
                "projects_after": len(projects_after_inline.json()) if projects_after_inline.status_code == 200 else -1,
                "model_calls": len(ModelHandler.received),
            }

            project = api.post("/api/blank_projects", json={"name": "B03 Model Jobs", "initial_intent": "Prototype and job verification"}).json()
            project_ref = project["projectId"]
            branch_ref = project["editableBranchId"]

            def revision() -> int:
                return int(api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()["modelRevision"])

            def write(path: str, payload: dict, method: str = "POST"):
                return api.request(method, f"/api/projects/{project_ref}{path}", params={"branch": branch_ref}, json=payload, headers={"X-Model-Revision": str(revision())})

            actor = write("/actors", {"name": "Buyer", "description": "Submits orders"})
            root = write("/features", {"name": "Ordering", "description": "Order flow"})
            module = write("/features", {"name": "Checkout", "description": "Checkout flow", "parent_id": root.json()["feature_id"]})
            leaf = write("/features", {"name": "Submit order", "description": "Submit order", "parent_id": module.json()["feature_id"]})
            scenario = write("/scenarios", {"feature_id": leaf.json()["feature_id"], "actor_id": actor.json()["actor_id"], "name": "Buy", "content": "Given a buyer, When they pay, Then order succeeds"})
            write(f"/scenarios/{scenario.json()['scenario_id']}/acceptance_criteria", {"content": "Given a buyer, When they pay, Then order succeeds", "scenario_id": scenario.json()["scenario_id"]})

            # Project knowledge upload; background conversion may finish before prototype starts.
            doc_status = None
            try:
                upload = api.post(
                    f"/api/projects/{project_ref}/knowledge/documents",
                    files={"file": ("b03-notes.md", b"# Order rules\nOrders need buyer confirmation.", "text/markdown")},
                )
                doc_status = upload.status_code
                evidence["checks"]["project_knowledge_upload"] = {"status": upload.status_code, "body": upload.text[:400]}
                if upload.status_code in (200, 201):
                    doc = upload.json()
                    for _ in range(40):
                        docs = api.get(f"/api/projects/{project_ref}/knowledge/documents")
                        items = docs.json() if docs.status_code == 200 else []
                        ready = next((d for d in items if d.get("public_id") == doc.get("public_id") and d.get("status") == "ready"), None)
                        if ready or any(d.get("status") == "ready" for d in items):
                            break
                        time.sleep(0.25)
            except Exception as error:
                evidence["checks"]["project_knowledge_upload"] = {"error": repr(error)}

            ModelHandler.payload = {"HTML": "<main>B03 prototype</main>", "Javascript": "", "CSS": ""}
            generated = api.post(
                f"/api/projects/{project_ref}/prototype-preview", params={"branch": branch_ref}, json={"force_regenerate": True}
            )
            evidence["checks"]["prototype_start"] = {"status": generated.status_code, "body": generated.text[:500]}
            job_ref = None
            latest = None
            if generated.status_code == 200:
                start_body = generated.json()
                job_ref = start_body.get("jobRef")
                for _ in range(80):
                    latest = api.get(f"/api/projects/{project_ref}/prototype-preview/latest", params={"branch": branch_ref})
                    if latest.status_code == 200 and (latest.json().get("status") in {"ready", "failed"}):
                        break
                    time.sleep(0.25)
                job = api.get(f"/api/projects/{project_ref}/jobs/{job_ref}") if job_ref else None
                evidence["checks"]["prototype_job"] = {
                    "start_job_ref": job_ref,
                    "latest_status": latest.json().get("status") if latest is not None else None,
                    "latest_source": latest.json().get("source") if latest is not None else None,
                    "latest_html": latest.json().get("html", "")[:100] if latest is not None and latest.status_code == 200 else None,
                    "job_status": job.json().get("status") if job is not None and job.status_code == 200 else None,
                    "job_input_basis": job.json().get("inputBasis") if job is not None and job.status_code == 200 else None,
                    "model_calls_total": len(ModelHandler.received),
                }
                stop(proc, log)
                proc, log = start()
                # New login/session after restart; query the same job.
                relogin = api.post("/api/auth/login", json={"email": email, "password": password})
                job_after = api.get(f"/api/projects/{project_ref}/jobs/{job_ref}") if job_ref and relogin.status_code == 200 else None
                evidence["checks"]["job_after_restart"] = {
                    "relogin": relogin.status_code,
                    "job_query": job_after.status_code if job_after is not None else None,
                    "same_job_ref": (job_after.json().get("jobRef") if job_after is not None and job_after.status_code == 200 else None),
                    "status": (job_after.json().get("status") if job_after is not None and job_after.status_code == 200 else None),
                    "input_basis": (job_after.json().get("inputBasis") if job_after is not None and job_after.status_code == 200 else None),
                }
            export = api.get(f"/api/projects/{project_ref}/export/json", params={"branch": branch_ref})
            evidence["checks"]["export_workspace"] = {"status": export.status_code, "media_type": export.headers.get("content-type"), "keys": sorted(export.json().keys())[:20] if export.status_code == 200 else None}
    finally:
        stop(proc, log)
        server.shutdown()
        server.server_close()
    (OUT / "b03_model_jobs.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
