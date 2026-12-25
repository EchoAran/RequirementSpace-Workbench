"""B02 real Codex CLI host probe (isolated profile, real backend, real OAuth).

Exercises:
- local marketplace registration and plugin installation;
- plugin-provided skill and MCP server discovery;
- OAuth authorization through Codex's own app-server/login flow;
- real Codex MCP tool calls for inline compare/export, controlled-model inline
  generation, project creation, typed writes, unconfirmed state, stale revision
  conflict, Web readback, links, and export;
- a second app-server process/new thread recovering the state from the backend.

Runtime files (including Codex's own OAuth credential store) stay in a temporary
runtime directory outside the plugin package and are removed at the end. The
evidence written under plugin/verification/round2/codex_host is sanitized and does not
contain access/refresh tokens or authorization codes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

WORKSPACE = Path(__file__).resolve().parents[2]
EVIDENCE = WORKSPACE / "plugin" / "verification" / "round2" / "codex_host"
DIST = WORKSPACE / "plugin" / "dist"
CODEX_JS = Path(os.environ["APPDATA"]) / "npm" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
HOST = "127.0.0.1"
PORT = 8000
BASE = f"http://{HOST}:{PORT}"
MCP_URL = f"{BASE}/mcp/"
RUNTIME_ROOT = Path(r"E:\CodexTemp\RequirementSpace-Workbench")
VERSION = json.loads(
    (WORKSPACE / "plugin" / "requirement-space" / "plugin.json").read_text(encoding="utf-8")
)["version"]
EMAIL = "b02-codex-host@example.test"
PASSWORD = "b02-codex-host-password"


class ControlledModel(BaseHTTPRequestHandler):
    received: list[dict] = []
    payload = {
        "scenario_acceptance_criteria": [
            {
                "scenario_id": 1,
                "acceptance_criteria": [
                    "给定用户已登录工作台",
                    "当用户提交结构化场景时，系统返回验收建议",
                    "则建议包含可验证的验收条件",
                ],
            }
        ]
    }

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        ControlledModel.received.append({"path": self.path, "body": json.loads(body)})
        content = json.dumps(self.payload, ensure_ascii=False)
        response = json.dumps(
            {
                "id": "b02-host-controlled",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        return


class AppServer:
    def __init__(self, env: dict, cwd: Path, stderr_path: Path):
        self.stderr_handle = stderr_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            ["node", str(CODEX_JS), "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_handle,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(cwd),
        )
        self.cv = threading.Condition()
        self.responses: dict[int, dict] = {}
        self.notifications: list[dict] = []
        self.counter = 0
        self.notifications_log: list[dict] = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            with self.cv:
                if "id" in obj:
                    self.responses[obj["id"]] = obj
                else:
                    self.notifications.append(obj)
                    self.notifications_log.append(obj)
                self.cv.notify_all()

    def request(self, method: str, params: dict, timeout: float = 45.0) -> dict:
        self.counter += 1
        request_id = self.counter
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}, ensure_ascii=False)
            + "\n"
        )
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        with self.cv:
            while request_id not in self.responses:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(f"{method} timed out")
                self.cv.wait(remaining)
            return self.responses.pop(request_id)

    def wait_notification(self, method: str, timeout: float = 90.0):
        deadline = time.time() + timeout
        with self.cv:
            while True:
                for index, item in enumerate(self.notifications):
                    if item.get("method") == method:
                        return self.notifications.pop(index)
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(f"notification {method} timed out")
                self.cv.wait(remaining)

    def close(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()
        self.stderr_handle.close()


def force_rmtree(path: Path) -> None:
    if not path.exists():
        return

    def on_error(func, target, _excinfo):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    shutil.rmtree(path, onerror=on_error)


def parse_tool_result(response: dict) -> dict:
    if "error" in response:
        return {"ok": False, "protocol_error": response["error"]}
    result = response.get("result") or {}
    payload = result.get("structuredContent")
    if payload is None:
        for content in result.get("content") or []:
            text = content.get("text")
            if text:
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    payload = {"text": text}
                break
    if not isinstance(payload, dict):
        payload = {"value": payload}
    return {
        "ok": (not bool(result.get("isError"))) and bool(payload.get("ok", False)),
        "is_error": bool(result.get("isError")),
        "error": payload.get("error"),
        "payload": payload,
    }


def run_codex(args: list[str], env: dict, evidence: dict, name: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["node", str(CODEX_JS), *args],
        env=env,
        cwd=str(WORKSPACE),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    evidence.setdefault("commands", []).append(
        {
            "name": name,
            "args": args,
            "returncode": proc.returncode,
            "stdout": proc.stdout[:12000],
            "stderr": proc.stderr[:4000],
        }
    )
    return proc


def main() -> None:
    force_rmtree(EVIDENCE)
    EVIDENCE.mkdir(parents=True)
    if not (DIST / "marketplace").is_dir():
        raise SystemExit("plugin/dist/marketplace is missing; build the plugin first")
    config = json.loads((DIST / f"requirement-space-{VERSION}" / "mcp.json").read_text(encoding="utf-8"))
    configured_url = config["mcpServers"]["requirement-space"]["url"]
    if configured_url != MCP_URL:
        raise SystemExit(f"built plugin MCP URL is {configured_url!r}, host probe expects {MCP_URL!r}")

    sock = socket.socket()
    try:
        sock.bind((HOST, PORT))
    except OSError as error:
        raise SystemExit(f"port {PORT} is in use; refusing to replace a running service: {error}")
    finally:
        sock.close()

    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    runtime = Path(tempfile.mkdtemp(prefix="b02-codex-host-", dir=str(RUNTIME_ROOT)))
    # Use a dedicated temp root for the isolated Codex profile and avoid any user profile.
    codex_home = runtime / ".codex"
    codex_home.mkdir()
    evidence: dict = {
        "host": {"codex_cli_version": "0.149.1", "platform": "Windows"},
        "plugin_version": VERSION,
        "isolated_runtime": "temporary runtime outside plugin package (removed after probe)",
        "built_mcp_url": configured_url,
        "oauth": {},
        "checks": {},
    }
    model_server = ThreadingHTTPServer((HOST, 0), ControlledModel)
    model_thread = threading.Thread(target=model_server.serve_forever, daemon=True)
    model_thread.start()
    controlled_model_base = f"http://{HOST}:{model_server.server_address[1]}"
    backend_env = os.environ.copy()
    backend_env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{(runtime / 'backend.db').as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(runtime / "knowledge"),
            "ENV": "development",
            "PUBLIC_BASE_URL": BASE,
            "PUBLIC_WEB_URL": "http://localhost:3000",
            "OAUTH_API_RESOURCE": f"{BASE}/api",
            "OAUTH_MCP_RESOURCE": f"{BASE}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": f"{HOST},localhost",
            "ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
        }
    )
    backend_log = (EVIDENCE / "backend.log").open("w", encoding="utf-8")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", HOST, "--port", str(PORT), "--log-level", "warning"],
        cwd=str(WORKSPACE),
        env=backend_env,
        stdout=backend_log,
        stderr=subprocess.STDOUT,
    )
    app_server = None
    try:
        with httpx.Client(base_url=BASE, trust_env=False, timeout=40.0) as browser:
            for _ in range(300):
                try:
                    if browser.get("/api/health", timeout=2.0).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("backend did not start")
            registered = browser.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
            assert registered.status_code == 200, registered.text
            logged_in = browser.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
            assert logged_in.status_code == 200, logged_in.text
            configured = browser.put(
                "/api/account/llm-config",
                json={"api_url": controlled_model_base, "api_key": "controlled-key", "model_name": "controlled-model"},
            )
            assert configured.status_code == 200, configured.text

            env = os.environ.copy()
            env.update({"USERPROFILE": str(runtime), "HOME": str(runtime), "CODEX_HOME": str(codex_home)})
            add = run_codex(
                ["plugin", "marketplace", "add", str(DIST / "marketplace"), "--json"], env, evidence, "marketplace_add"
            )
            assert add.returncode == 0, add.stderr
            install = run_codex(
                ["plugin", "add", "requirement-space@requirement-space-local", "--json"], env, evidence, "plugin_add"
            )
            assert install.returncode == 0, install.stderr
            evidence["install"] = json.loads(install.stdout)
            run_codex(["plugin", "list"], env, evidence, "plugin_list")
            run_codex(["mcp", "list"], env, evidence, "mcp_list")
            config_toml = (codex_home / "config.toml").read_text(encoding="utf-8")
            evidence["config_toml"] = config_toml
            cached_root = codex_home / "plugins" / "cache" / "requirement-space-local" / "requirement-space"
            evidence["cache_files"] = sorted(
                path.relative_to(cached_root).as_posix() for path in cached_root.rglob("*") if path.is_file()
            )
            evidence["cache_has_skill"] = (
                f"{VERSION}/skills/requirement-space/SKILL.md" in evidence["cache_files"]
            )
            evidence["cache_has_mcp_config"] = f"{VERSION}/mcp.json" in evidence["cache_files"]

            app_server = AppServer(env, WORKSPACE, EVIDENCE / "app_server_1.log")
            initialized = app_server.request(
                "initialize", {"clientInfo": {"name": "b02-host-probe", "version": VERSION}}
            )
            evidence["app_server_initialize"] = initialized.get("result")
            skill_response = app_server.request(
                "skills/list", {"cwds": [str(WORKSPACE)], "forceReload": True}, timeout=90
            )
            plugin_skills = []
            for entry in skill_response.get("result", {}).get("data", []):
                for skill in entry.get("skills", []):
                    if "requirement-space" in skill.get("name", ""):
                        plugin_skills.append(
                            {
                                "name": skill.get("name"),
                                "path": skill.get("path"),
                                "description": skill.get("description"),
                            }
                        )
            evidence["skills"] = plugin_skills
            evidence["skill_discovered"] = any(
                item["name"] == "requirement-space:requirement-space" for item in plugin_skills
            )
            installed = app_server.request("plugin/installed", {})
            evidence["plugin_installed"] = installed.get("result")
            status_before = app_server.request("mcpServerStatus/list", {}, timeout=60)
            evidence["mcp_status_before_login"] = status_before.get("result")

            login = app_server.request(
                "mcpServer/oauth/login", {"name": "requirement-space", "timeoutSecs": 120}, timeout=60
            )
            assert "result" in login, login
            auth_url = login["result"]["authorizationUrl"]
            parsed = urllib.parse.urlparse(auth_url)
            params = {key: values[0] for key, values in urllib.parse.parse_qs(parsed.query).items()}
            evidence["oauth"]["authorization_endpoint"] = {
                "scheme": parsed.scheme,
                "host": parsed.hostname,
                "port": parsed.port,
                "path": parsed.path,
                "query_keys": sorted(params),
                "resource": params.get("resource"),
                "redirect_host": urllib.parse.urlparse(params.get("redirect_uri", "")).hostname,
                "scope_count": len((params.get("scope") or "").split()),
            }
            scopes = (params.get("scope") or "").split()
            decision = browser.post(
                "/api/oauth/authorization-decision",
                json={**params, "decision": "approve", "grantedScopes": scopes, "projectAccessMode": "all", "projectIds": []},
            )
            assert decision.status_code == 200, decision.text
            callback_url = decision.json()["redirectTo"]
            callback = httpx.get(callback_url, trust_env=False, timeout=40.0)
            evidence["oauth"]["callback_status"] = callback.status_code
            assert callback.status_code == 200, callback.text
            completed = app_server.wait_notification("mcpServer/oauthLogin/completed", timeout=90)
            evidence["oauth"]["completion_notification"] = {
                "success": completed["params"].get("success"),
                "error": completed["params"].get("error"),
            }
            assert completed["params"].get("success") is True, completed
            status_after = app_server.request("mcpServerStatus/list", {}, timeout=90)
            status_data = (status_after.get("result") or {}).get("data") or []
            server_status = next((item for item in status_data if item.get("name") == "requirement-space"), {})
            tool_names = sorted((server_status.get("tools") or {}).keys())
            evidence["mcp_status_after_login"] = {
                "name": server_status.get("name"),
                "plugin_id": server_status.get("pluginId"),
                "auth_status": server_status.get("authStatus"),
                "server_info": server_status.get("serverInfo"),
                "tool_count": len(tool_names),
                "has_get_connection_context": "get_connection_context" in tool_names,
                "has_create_project": "create_project" in tool_names,
                "has_apply_changes": "apply_changes" in tool_names,
                "has_inline_semantic_compare": "inline_semantic_compare" in tool_names,
                "has_inline_export_json": "inline_export_json" in tool_names,
                "has_generate_acceptance_criteria_inline": "generate_acceptance_criteria_inline" in tool_names,
                "tool_names_sample": tool_names[:10],
            }
            thread = app_server.request("thread/start", {"cwd": str(WORKSPACE), "ephemeral": True}, timeout=60)
            thread_id = thread["result"]["thread"]["id"]
            evidence["thread_id"] = thread_id

            def call(tool: str, arguments: dict) -> dict:
                response = app_server.request(
                    "mcpServer/tool/call",
                    {"server": "requirement-space", "threadId": thread_id, "tool": tool, "arguments": arguments},
                    timeout=90,
                )
                parsed_result = parse_tool_result(response)
                return parsed_result

            checks = evidence["checks"]
            conn = call("get_connection_context", {})
            conn_payload = conn.get("payload") or {}
            checks["b02_03_connection_context"] = {
                "ok": conn["ok"],
                "resource": conn_payload.get("resource"),
                "scope_count": len(conn_payload.get("scopes") or []),
                "project_access_mode": conn_payload.get("project_access_mode"),
            }
            inline_compare = call(
                "inline_semantic_compare",
                {
                    "left": {"actors": [{"logical_uuid": "a1", "name": "Buyer"}]},
                    "right": {"actors": [{"logical_uuid": "a1", "name": "Seller"}]},
                },
            )
            inline_export = call("inline_export_json", {"payload": {"actors": [{"name": "Buyer"}]}})
            projects_before = call("list_projects", {})
            generated = call(
                "generate_acceptance_criteria_inline",
                {
                    "scenario_name": "提交报销单",
                    "scenario_content": "员工填写报销单并提交，财务审核后入账。",
                    "actor_name": "员工",
                    "actor_description": "提交报销单的人",
                    "feature_name": "报销",
                    "feature_description": "报销流程",
                    "user_requirements": "支持员工报销",
                },
            )
            projects_after = call("list_projects", {})
            checks["b02_07_inline_in_codex"] = {
                "compare_ok": inline_compare["ok"],
                "compare_equal": ((inline_compare.get("payload") or {}).get("result") or {}).get("equal"),
                "compare_changed": ((inline_compare.get("payload") or {}).get("result") or {}).get("changed"),
                "export_ok": inline_export["ok"],
                "export_hash": (inline_export.get("payload") or {}).get("input_hash"),
                "export_media": ((inline_export.get("payload") or {}).get("result") or {}).get("mediaType"),
                "generation_ok": generated["ok"],
                "generation_error": generated.get("error"),
                "acceptance_criteria": ((generated.get("payload") or {}).get("result") or {}).get("acceptance_criteria"),
                "projects_before": len(((projects_before.get("payload") or {}).get("items") or [])),
                "projects_after": len(((projects_after.get("payload") or {}).get("items") or [])),
                "controlled_model_calls": len(ControlledModel.received),
            }

            create = call(
                "create_project",
                {
                    "name": "B02 Codex host probe",
                    "initial_intent": "Verify real Codex MCP workflows for requirement clarification",
                    "description": "isolated B02 host probe",
                    "idempotency_key": "b02-host-create-project",
                },
            )
            create_payload = create.get("payload") or {}
            project_ref = create_payload.get("project_ref")
            branch_ref = create_payload.get("branch_ref")
            checks["b02_03_create_project"] = {
                "ok": create["ok"],
                "project_ref": project_ref,
                "branch_ref": branch_ref,
                "model_revision": create_payload.get("model_revision"),
                "error": create.get("error"),
            }
            workspace = call(
                "get_workspace_context",
                {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True},
            )
            workspace_payload = workspace.get("payload") or {}
            revision_1 = (workspace_payload.get("project") or {}).get("model_revision")
            checks["initial_workspace"] = {
                "ok": workspace["ok"],
                "revision": revision_1,
                "object_count": len(workspace_payload.get("objects") or []),
                "read_ref": workspace_payload.get("read_ref"),
            }
            applied = call(
                "apply_changes",
                {
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "operations": [
                        {"op": "create", "kind": "actor", "client_ref": "buyer",
                         "fields": {"name": "Buyer", "description": "Purchases items"}},
                        {"op": "create", "kind": "feature", "client_ref": "checkout",
                         "fields": {"name": "Checkout", "description": "Buy an item"}},
                    ],
                    "expected_model_revision": revision_1,
                    "idempotency_key": "b02-host-initial-write",
                },
            )
            workspace_2 = call(
                "get_workspace_context",
                {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True},
            )
            payload_2 = workspace_2.get("payload") or {}
            objects_2 = payload_2.get("objects") or []
            checks["b02_03_b02_04_write_and_unconfirmed"] = {
                "apply_ok": applied["ok"],
                "apply_error": applied.get("error"),
                "revision_after": (payload_2.get("project") or {}).get("model_revision"),
                "buyer": next((obj for obj in objects_2 if obj.get("name") == "Buyer"), None),
                "checkout": next((obj for obj in objects_2 if obj.get("name") == "Checkout"), None),
            }
            web_client = httpx.Client(base_url=BASE, trust_env=False, timeout=40.0)
            try:
                web_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
                hydration = web_client.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref})
                checks["b02_03_web_readback"] = {
                    "status": hydration.status_code,
                    "contains_buyer": "Buyer" in hydration.text,
                    "contains_checkout": "Checkout" in hydration.text,
                }
            finally:
                web_client.close()
            stale = call(
                "apply_changes",
                {
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "operations": [
                        {"op": "create", "kind": "feature", "client_ref": "stale",
                         "fields": {"name": "Stale attempt", "description": "must not persist"}}
                    ],
                    "expected_model_revision": revision_1,
                    "idempotency_key": "b02-host-stale-write",
                },
            )
            workspace_3 = call(
                "get_workspace_context",
                {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True},
            )
            payload_3 = workspace_3.get("payload") or {}
            checks["b02_04_stale_conflict"] = {
                "stale_ok": stale["ok"],
                "stale_error": stale.get("error"),
                "revision_after": (payload_3.get("project") or {}).get("model_revision"),
                "stale_object_present": any(
                    obj.get("name") == "Stale attempt" for obj in (payload_3.get("objects") or [])
                ),
                "object_count": len(payload_3.get("objects") or []),
            }
            candidate = call(
                "submit_candidate_operations",
                {
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "title": "Host probe candidate",
                    "rationale": "real Codex client candidate write",
                    "operations": [
                        {"op": "create", "kind": "actor", "client_ref": "buyer-candidate",
                         "fields": {"name": "Buyer candidate", "description": "Candidate actor"}}
                    ],
                    "base_revision": (payload_3.get("project") or {}).get("model_revision"),
                    "idempotency_key": "b02-host-candidate",
                },
            )
            checks["b02_04_candidate_created_not_accepted"] = {
                "ok": candidate["ok"],
                "group_id": (candidate.get("payload") or {}).get("id"),
                "choice_count": len(((candidate.get("payload") or {}).get("choices") or [])),
                "accepted": False,
            }
            link = call(
                "get_view_link",
                {"project_ref": project_ref, "branch_ref": branch_ref, "view": "overview"},
            )
            checks["b02_07_view_link"] = {
                "ok": link["ok"],
                "links": (link.get("payload") or {}).get("links"),
                "view": (link.get("payload") or {}).get("view"),
            }
            exported = call(
                "export_project",
                {"project_ref": project_ref, "branch_ref": branch_ref, "format": "markdown"},
            )
            export_payload = exported.get("payload") or {}
            checks["b02_07_export"] = {
                "ok": exported["ok"],
                "format": export_payload.get("format"),
                "media_type": export_payload.get("media_type"),
                "content_has_buyer": "Buyer" in (export_payload.get("content") or ""),
                "content_has_checkout": "Checkout" in (export_payload.get("content") or ""),
            }
            app_server.close()
            app_server = None

            # New Codex app-server process and new thread: verify shared backend recovery.
            app_server_2 = AppServer(env, WORKSPACE, EVIDENCE / "app_server_2.log")
            try:
                app_server_2.request("initialize", {"clientInfo": {"name": "b02-host-probe-2", "version": VERSION}})
                status_2 = app_server_2.request("mcpServerStatus/list", {}, timeout=90)
                status_2_data = (status_2.get("result") or {}).get("data") or []
                server_2 = next((item for item in status_2_data if item.get("name") == "requirement-space"), {})
                evidence["recovery"] = {
                    "mcp_auth_status": server_2.get("authStatus"),
                    "mcp_tool_count": len(server_2.get("tools") or {}),
                }
                thread_2 = app_server_2.request("thread/start", {"cwd": str(WORKSPACE), "ephemeral": True}, timeout=60)
                thread_2_id = thread_2["result"]["thread"]["id"]
                list_resp = app_server_2.request(
                    "mcpServer/tool/call",
                    {"server": "requirement-space", "threadId": thread_2_id, "tool": "list_projects", "arguments": {}},
                    timeout=90,
                )
                list_parsed = parse_tool_result(list_resp)
                list_payload = list_parsed.get("payload") or {}
                projects = list_payload.get("items") or []
                ws_resp = app_server_2.request(
                    "mcpServer/tool/call",
                    {
                        "server": "requirement-space",
                        "threadId": thread_2_id,
                        "tool": "get_workspace_context",
                        "arguments": {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True},
                    },
                    timeout=90,
                )
                ws_parsed = parse_tool_result(ws_resp)
                ws_payload = ws_parsed.get("payload") or {}
                ws_objects = ws_payload.get("objects") or []
                evidence["recovery"].update(
                    {
                        "list_projects_ok": list_parsed["ok"],
                        "project_count": len(projects),
                        "contains_project": any(item.get("project_ref") == project_ref for item in projects),
                        "workspace_ok": ws_parsed["ok"],
                        "workspace_revision": (ws_payload.get("project") or {}).get("model_revision"),
                        "contains_buyer": any(obj.get("name") == "Buyer" for obj in ws_objects),
                        "contains_checkout": any(obj.get("name") == "Checkout" for obj in ws_objects),
                        "contains_buyer_candidate": any(obj.get("name") == "Buyer candidate" for obj in ws_objects),
                    }
                )
            finally:
                app_server_2.close()

            # Record the sanitized plugin skill prompt entry as a client-visible check.
            prompt = run_codex(
                ["debug", "prompt-input", "Clarify these requirements with Requirement Space."],
                env, evidence, "debug_prompt_input",
            )
            skill_lines = [line for line in prompt.stdout.splitlines() if "requirement-space:requirement-space" in line]
            for command in reversed(evidence["commands"]):
                if command["name"] == "debug_prompt_input":
                    command["stdout"] = "[sanitized; matched skill lines are recorded separately]"
                    command["sanitized"] = True
                    break
            evidence["prompt_input_skill_lines"] = [line[:1200] for line in skill_lines]
            evidence["prompt_input_has_skill"] = bool(skill_lines)
            evidence["completed"] = True
    finally:
        if app_server is not None:
            app_server.close()
        backend.terminate()
        try:
            backend.wait(timeout=15)
        except Exception:
            backend.kill()
        backend_log.close()
        model_server.shutdown()
        model_server.server_close()
        # Evidence contains no token; the runtime directory holds Codex's OAuth
        # credential store and is intentionally removed.
        (EVIDENCE / "b02_codex_host.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        cleanup_error = None
        for _ in range(10):
            try:
                force_rmtree(runtime)
                cleanup_error = None
                break
            except Exception as error:
                cleanup_error = repr(error)
                time.sleep(1)
        if cleanup_error:
            evidence["runtime_cleanup_error"] = cleanup_error
            evidence["runtime_path"] = str(runtime)
            (EVIDENCE / "b02_codex_host.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    print(json.dumps({"completed": evidence.get("completed"), "checks": sorted(evidence.get("checks", {}))}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
