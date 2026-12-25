"""Real Codex Desktop client session probe for Requirement Space split MCP registration.

Uses the installed Codex Desktop CLI (0.179.0-alpha.5.1), an isolated CODEX_HOME,
a fresh Requirement Space backend/SQLite, real OAuth, and a local synthetic
Responses provider to capture the tools actually exposed to the chat request.
No formal Codex configuration or credentials are modified.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

WORKSPACE = Path(__file__).resolve().parents[2]
MODE = sys.argv[1] if len(sys.argv) > 1 else "split"
ALLOWED_MODES = ("split", "natural", "embedded", "negative")
if MODE not in ALLOWED_MODES:
    raise SystemExit(f"unsupported mode {MODE!r}; expected one of {ALLOWED_MODES}")
RUN_STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
RUN_ID = f"{MODE}-{RUN_STAMP}-{secrets.token_hex(3)}"
EVIDENCE = WORKSPACE / "plugin" / "verification" / "tool_completeness" / "runs" / RUN_ID
RUNTIME_ROOT = WORKSPACE / "plugin" / "verification" / "tool_completeness" / "runtime"
EXE = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1215.5372.0_x64__2p2nqsd0c76g0\app\resources\codex.exe")
CATALOG = WORKSPACE / "plugin" / "requirement-space" / "skills" / "requirement-space" / "references" / "tool-catalog.json"
HOST = "127.0.0.1"
BACKEND_PORT = 18700
BASE = f"http://{HOST}:{BACKEND_PORT}"
EMAIL = "tool-completeness@example.test"
PASSWORD = "tool-completeness-password"
VERSION = json.loads((WORKSPACE / "plugin" / "requirement-space" / "plugin.json").read_text(encoding="utf-8"))["version"]


class ResponsesSimulator:
    def __init__(self):
        self.requests: list[dict] = []
        self.final_text = "OK"
        self.server = ThreadingHTTPServer((HOST, 0), self._handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.server.server_address[1]}"

    def _handler(self):
        simulator = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                if self.headers.get("content-encoding") == "zstd":
                    import zstandard
                    body = zstandard.ZstdDecompressor().stream_reader(body).read()
                request = json.loads(body)
                if not self.path.endswith("/responses"):
                    self.send_error(404)
                    return
                index = len(simulator.requests)
                simulator.requests.append(request)
                item = {
                    "type": "message", "role": "assistant", "id": "msg_done",
                    "content": [{"type": "output_text", "text": "OK", "annotations": []}],
                }
                if index == 0:
                    code = (
                        'const m = ALL_TOOLS.filter(t=>t.name.startsWith("mcp__requirement_space__"));'
                        'const missing = m.filter(t=>typeof tools[t.name] !== "function").map(t=>t.name);'
                        'const fn = typeof tools.mcp__requirement_space__list_projects === "function";'
                        'const ctx = typeof tools.mcp__requirement_space__get_connection_context === "function";'
                        'text(JSON.stringify({count:m.length,names:m.map(t=>t.name),missing_functions:missing,list_projects_function:fn,connection_context_function:ctx}));'
                    )
                    item = {
                        "type": "custom_tool_call", "namespace": "functions", "name": "exec",
                        "call_id": "call_tools", "id": "ctc_tools", "input": code, "status": "completed",
                    }
                else:
                    item["content"][0]["text"] = simulator.final_text
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event in [
                    {"type": "response.created", "response": {"id": f"resp_{index}", "status": "in_progress", "output": []}},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": {"id": f"resp_{index}", "status": "completed", "output": [item]}},
                ]:
                    self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())
                self.wfile.flush()

        return Handler


class AppServer:
    def __init__(self, env: dict, cwd: Path, stderr_path: Path):
        self.stderr_handle = stderr_path.open("w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [str(EXE), "app-server", "--stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr_handle,
            text=True, encoding="utf-8", errors="replace", env=env, cwd=str(cwd),
        )
        self.cv = threading.Condition()
        self.responses: dict[int, dict] = {}
        self.notifications: list[dict] = []
        self.counter = 0
        threading.Thread(target=self._read, daemon=True).start()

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
                self.cv.notify_all()

    def request(self, method: str, params: dict, timeout: float = 45.0) -> dict:
        self.counter += 1
        rid = self.counter
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        with self.cv:
            while rid not in self.responses:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError(f"{method} timed out")
                self.cv.wait(remaining)
            return self.responses.pop(rid)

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


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, trust_env=False, timeout=3.0).status_code in (200, 401):
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"service did not start: {url}")


def force_rmtree(path: Path) -> None:
    if not path.exists():
        return
    import stat
    def on_error(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)
    shutil.rmtree(path, onerror=on_error)


def run_codex(args: list[str], env: dict, cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(EXE), *args], env=env, cwd=str(cwd), stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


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
    return {"ok": (not bool(result.get("isError"))) and bool(payload.get("ok", False)), "is_error": bool(result.get("isError")), "error": payload.get("error"), "payload": payload}


def make_config(simulator_url: str, runtime: Path, native_block: str, plugin_block: str) -> str:
    model_block = (
        'model_provider="sim"\nmodel="gpt-5.6-luna"\n'
        '[model_providers.sim]\nname="sim"\n'
        f'base_url="{simulator_url}/v1"\nwire_api="responses"\nrequires_openai_auth=false\nrequest_max_retries=0\n'
    )
    return (
        model_block +
        '[features]\ncode_mode=true\ncode_mode_only=true\n'
        f'{native_block}\n{plugin_block}\n'
        f"[projects.'{runtime.as_posix()}']\ntrust_level=\"trusted\"\n"
    )


def assert_expectations(evidence: dict, catalog_names: list[str]) -> None:
    mode = evidence["mode"]
    assert mode in ALLOWED_MODES, mode
    for command in evidence.get("commands") or []:
        assert command["returncode"] == 0, f"command failed: {command['name']}"
    status = evidence.get("mcp_status_after_login") or {}
    restart = evidence.get("mcp_status_after_restart") or {}
    assert status.get("auth_status", "").lower() == "oauth", status.get("auth_status")
    assert restart.get("auth_status", "").lower() == "oauth", restart.get("auth_status")
    assert status.get("server_count_requirement_space") == 1, "expected exactly one requirement-space server"
    assert restart.get("server_count_requirement_space") == 1, "expected exactly one requirement-space server after restart"
    assert evidence.get("oauth", {}).get("callback_status") == 200
    assert evidence.get("oauth", {}).get("completion", {}).get("success") is True
    assert evidence.get("skill_discovered") is True
    assert evidence.get("truncation_warning") is False, "Skill prompt was truncated"

    expected_restart = 155 if mode == "negative" else 156
    assert restart.get("tool_count") == expected_restart, restart.get("tool_count")
    expected_restart_names = sorted(n for n in catalog_names if mode != "negative" or n != "list_projects")
    assert status.get("tool_names") == expected_restart_names, "login tool names differ from expected full set"
    assert restart.get("tool_names") == expected_restart_names, "restart tool names differ from expected full set"
    js = evidence.get("session_js_result") or {}
    if mode == "embedded":
        assert evidence["discovery_exact_catalog"] is True
        assert evidence["session_mcp_count"] == 91, evidence["session_mcp_count"]
        assert len(evidence["missing_from_session"]) == 65
        assert evidence["extra_in_session"] == []
        assert evidence["session_exact_catalog"] is False
        assert js.get("count") == 91
        assert js.get("missing_functions") == []
        assert js.get("list_projects_function") is False
        assert js.get("connection_context_function") is True
    elif mode == "negative":
        assert evidence["session_mcp_count"] == 155, evidence["session_mcp_count"]
        assert evidence["session_mcp_names"] == sorted(n for n in catalog_names if n != "list_projects")
        assert evidence["missing_from_session"] == ["list_projects"]
        assert evidence["negative_discovery_missing"] == ["list_projects"]
        assert js.get("count") == 155
        assert js.get("missing_functions") == []
        assert js.get("list_projects_function") is False
        assert js.get("connection_context_function") is True
        assert "list_projects" in (evidence.get("assistant_message") or "")
    else:
        assert evidence["discovery_exact_catalog"] is True
        assert evidence["session_mcp_count"] == 156, evidence["session_mcp_count"]
        assert evidence["session_mcp_names"] == catalog_names
        assert evidence["missing_from_session"] == []
        assert evidence["extra_in_session"] == []
        assert evidence["session_exact_catalog"] is True
        assert evidence["discovery_equals_session"] is True
        assert js.get("count") == 156
        assert js.get("missing_functions") == []
        assert js.get("list_projects_function") is True
        assert js.get("connection_context_function") is True
        if mode in ("split", "natural"):
            calls = evidence.get("client_tool_calls") or {}
            assert calls.get("get_connection_context", {}).get("ok") is True
            assert calls.get("list_projects", {}).get("ok") is True

    prompt = evidence.get("skill_prompt") or {}
    if mode != "natural":
        sections = prompt.get("sections_present") or {}
        assert sections and all(sections.values()), f"missing Skill sections: {[k for k, v in sections.items() if not v]}"
        assert prompt.get("missing_lines") == [], f"Skill lines missing from first request: {prompt.get('missing_lines')}"
        assert prompt.get("last_paragraph_present") is True, "Skill final paragraph missing from first request"
        markers = prompt.get("core_rule_markers") or {}
        assert markers and all(markers.values()), f"missing core Skill markers: {[k for k, v in markers.items() if not v]}"
        assert prompt.get("has_skill_prompt") is True, "explicit Skill not in first request"
    else:
        # A synthetic provider cannot autonomously select a skill from natural language; verify the skill is
        # listed/available and the explicit invocation path is covered by the split mode.
        assert evidence.get("skill_discovered") is True


def main() -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=False)
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    simulator = ResponsesSimulator()
    simulator.final_text = (
        "Capability missing: list_projects is not available in this session. "
        "I could not list projects and did not query any local database, credentials, cookies, logs, or another interface."
        if MODE == "negative" else "OK"
    )
    backend_log = (EVIDENCE / "backend.log").open("w", encoding="utf-8")
    backend_env = os.environ.copy()
    backend_env.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{(EVIDENCE / 'requirement_space.db').as_posix()}",
        "KNOWLEDGE_STORAGE_DIR": str(EVIDENCE / "knowledge"),
        "ENV": "development",
        "PUBLIC_BASE_URL": BASE,
        "PUBLIC_WEB_URL": "http://localhost:3000",
        "OAUTH_API_RESOURCE": f"{BASE}/api",
        "OAUTH_MCP_RESOURCE": f"{BASE}/mcp",
        "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
        "LLM_LOCALE_VALIDATION_MODE": "enforce",
        "NO_PROXY": f"{HOST},localhost",
        "ALLOWED_ORIGINS": "http://localhost:3000,http://127.0.0.1:3000",
    })
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", HOST, "--port", str(BACKEND_PORT), "--log-level", "warning"],
        cwd=str(WORKSPACE), env=backend_env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    evidence: dict = {"mode": MODE, "client": "Codex Desktop 26.1215.5372.0 / codex-cli 0.179.0-alpha.5.1", "plugin_version": VERSION, "oauth": {}, "checks": {}}
    runtime: Path | None = None
    runtime_created: Path | None = None
    try:
        wait_http(f"{BASE}/api/health")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=40.0) as browser:
            registered = browser.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
            assert registered.status_code == 200, registered.text
            logged = browser.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
            assert logged.status_code == 200, logged.text

            runtime = Path(tempfile.mkdtemp(prefix=f"client-{MODE}-", dir=str(RUNTIME_ROOT)))
            runtime_created = runtime
            codex_home = runtime / ".codex"
            codex_home.mkdir()
            market_src = WORKSPACE / "plugin" / "dist" / "marketplace"
            market = shutil.copytree(market_src, runtime / "marketplace")
            mcp_json = market / "plugins" / "requirement-space" / "mcp.json"
            mcp_json.write_text(mcp_json.read_text(encoding="utf-8").replace("http://127.0.0.1:8000/mcp/", f"{BASE}/mcp/"), encoding="utf-8")
            catalog = json.loads(CATALOG.read_text(encoding="utf-8-sig"))
            catalog_names = sorted(tool["name"] for tool in catalog["tools"])
            if MODE == "embedded":
                native_block = ""
                plugin_block = ""
            elif MODE == "negative":
                enabled = ", ".join(json.dumps(name) for name in catalog_names if name != "list_projects")
                native_block = f'[mcp_servers.requirement-space]\nurl="{BASE}/mcp/"\nrequired=true\nenabled_tools=[{enabled}]'
                plugin_block = '[plugins."requirement-space@requirement-space-local".mcp_servers.requirement-space]\nenabled=false'
            else:
                native_block = f'[mcp_servers.requirement-space]\nurl="{BASE}/mcp/"\nrequired=true'
                plugin_block = '[plugins."requirement-space@requirement-space-local".mcp_servers.requirement-space]\nenabled=false'
            (codex_home / "config.toml").write_text(make_config(simulator.base_url, runtime, native_block, plugin_block), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "CODEX_HOME": str(codex_home), "USERPROFILE": str(runtime), "HOME": str(runtime),
                "NO_PROXY": f"{HOST},localhost", "APPDATA": str(runtime), "LOCALAPPDATA": str(runtime),
            })
            commands = []
            for name, args in [
                ("marketplace_add", ["plugin", "marketplace", "add", str(market), "--json"]),
                ("plugin_add", ["plugin", "add", "requirement-space@requirement-space-local", "--json"]),
                ("plugin_list", ["plugin", "list"]),
                ("mcp_list", ["mcp", "list"]),
            ]:
                proc = run_codex(args, env, runtime)
                commands.append({"name": name, "args": args, "returncode": proc.returncode, "stdout": proc.stdout[:12000], "stderr": proc.stderr[:4000]})
            evidence["commands"] = commands
            evidence["config_toml"] = (codex_home / "config.toml").read_text(encoding="utf-8")

            app = AppServer(env, runtime, EVIDENCE / "app_server.log")
            try:
                init = app.request("initialize", {"clientInfo": {"name": "tool-completeness-probe", "version": "1"}})
                evidence["initialize"] = init.get("result")
                status_before = app.request("mcpServerStatus/list", {}, timeout=60)
                evidence["mcp_status_before_login"] = status_before.get("result")
                login = app.request("mcpServer/oauth/login", {"name": "requirement-space", "timeoutSecs": 120}, timeout=60)
                assert "result" in login, login
                auth_url = login["result"]["authorizationUrl"]
                parsed = urllib.parse.urlparse(auth_url)
                params = {key: values[0] for key, values in urllib.parse.parse_qs(parsed.query).items()}
                scopes = (params.get("scope") or "").split()
                evidence["oauth"]["authorization_endpoint"] = {
                    "scheme": parsed.scheme, "host": parsed.hostname, "port": parsed.port, "path": parsed.path,
                    "resource": params.get("resource"), "redirect_host": urllib.parse.urlparse(params.get("redirect_uri", "")).hostname,
                    "scope_count": len(scopes),
                }
                decision = browser.post("/api/oauth/authorization-decision", json={
                    **params, "decision": "approve", "grantedScopes": scopes,
                    "projectAccessMode": "all", "projectIds": [],
                })
                assert decision.status_code == 200, decision.text
                callback = httpx.get(decision.json()["redirectTo"], trust_env=False, timeout=40.0)
                evidence["oauth"]["callback_status"] = callback.status_code
                assert callback.status_code == 200, callback.text
                completed = app.wait_notification("mcpServer/oauthLogin/completed", timeout=90)
                evidence["oauth"]["completion"] = {"success": completed["params"].get("success"), "error": completed["params"].get("error")}
                assert completed["params"].get("success") is True, completed
                status_after = app.request("mcpServerStatus/list", {}, timeout=90)
                data = (status_after.get("result") or {}).get("data") or []
                server_status = next((item for item in data if item.get("name") == "requirement-space"), {})
                server_names = sorted((server_status.get("tools") or {}).keys())
                evidence["mcp_status_after_login"] = {
                    "name": server_status.get("name"), "plugin_id": server_status.get("pluginId"),
                    "auth_status": server_status.get("authStatus"), "tool_count": len(server_names),
                    "tool_names": server_names, "server_info": server_status.get("serverInfo"),
                    "server_count_requirement_space": sum(1 for item in data if item.get("name") == "requirement-space"),
                }
                skills = app.request("skills/list", {"cwds": [str(WORKSPACE)], "forceReload": True}, timeout=90)
                skill_entries = []
                for entry in skills.get("result", {}).get("data", []):
                    for skill in entry.get("skills", []):
                        if "requirement-space" in skill.get("name", ""):
                            skill_entries.append({"name": skill.get("name"), "path": skill.get("path"), "description": skill.get("description")})
                evidence["skills"] = skill_entries
                evidence["skill_discovered"] = any(item["name"] == "requirement-space:requirement-space" for item in skill_entries)

                # Restart the client process: OAuth credentials must persist in the isolated profile.
                app.close()
                app = AppServer(env, runtime, EVIDENCE / "app_server_restart.log")
                app.request("initialize", {"clientInfo": {"name": "tool-completeness-probe-restart", "version": "1"}})
                status_restart = app.request("mcpServerStatus/list", {}, timeout=90)
                restart_data = (status_restart.get("result") or {}).get("data") or []
                restart_server = next((item for item in restart_data if item.get("name") == "requirement-space"), {})
                restart_names = sorted((restart_server.get("tools") or {}).keys())
                evidence["mcp_status_after_restart"] = {
                    "name": restart_server.get("name"), "auth_status": restart_server.get("authStatus"),
                    "tool_count": len(restart_names), "tool_names": restart_names,
                    "server_count_requirement_space": sum(1 for item in restart_data if item.get("name") == "requirement-space"),
                }

                # Same authenticated client session: start a thread and a turn driven by the synthetic model provider.
                thread = app.request(
                    "thread/start",
                    {"cwd": str(runtime), "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only"},
                    timeout=60,
                )
                evidence["thread_start"] = thread.get("result")
                thread_id = (thread.get("result") or {}).get("thread", {}).get("id")
                evidence["thread_id"] = thread_id
                if MODE in ("split", "natural"):
                    client_calls = {}
                    for tool_name, arguments in [
                        ("get_connection_context", {}),
                        ("list_projects", {"limit": 5}),
                    ]:
                        response = app.request(
                            "mcpServer/tool/call",
                            {"server": "requirement-space", "threadId": thread_id, "tool": tool_name, "arguments": arguments},
                            timeout=90,
                        )
                        parsed = parse_tool_result(response)
                        payload = parsed.get("payload") or {}
                        if tool_name == "get_connection_context":
                            client_calls[tool_name] = {
                                "ok": parsed["ok"], "is_error": parsed.get("is_error"),
                                "email": payload.get("email"), "project_access_mode": payload.get("project_access_mode"),
                                "scope_count": len(payload.get("scopes") or []), "resource": payload.get("resource"),
                            }
                        else:
                            client_calls[tool_name] = {
                                "ok": parsed["ok"], "is_error": parsed.get("is_error"),
                                "item_count": len(payload.get("items") or []),
                                "pagination": payload.get("pagination"),
                            }
                    evidence["client_tool_calls"] = client_calls
                turn_input = (
                    "请使用 Requirement Space 工作台，查看我当前登录的账号以及已有项目，暂时不要修改任何数据。"
                    if MODE == "natural" else
                    "$requirement-space:requirement-space 请使用 Requirement Space 工作台，查看我当前登录的账号以及已有项目，暂时不要修改任何数据。"
                )
                turn = app.request(
                    "turn/start",
                    {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": turn_input}],
                        "approvalPolicy": "never",
                    },
                    timeout=60,
                )
                evidence["turn_start"] = turn.get("result") or turn
                completed_turn = app.wait_notification("turn/completed", timeout=90)
                evidence["turn_completed"] = completed_turn.get("params")
                items = ((completed_turn.get("params") or {}).get("turn") or {}).get("items") or []
                evidence["assistant_message"] = next((item.get("text") for item in items if item.get("type") == "agentMessage"), None)
                evidence["turn_notifications"] = [n.get("method") for n in app.notifications]
                evidence["warning_notifications"] = [
                    n.get("params") for n in app.notifications if n.get("method") in ("warning", "configWarning")
                ]
                truncation_warning = "was truncated" in json.dumps(app.notifications, ensure_ascii=False).lower()
                evidence["truncation_warning"] = truncation_warning
                evidence["response_request_count"] = len(simulator.requests)
                session_js = None
                if simulator.requests:
                    for input_item in (simulator.requests[-1].get("input") or []):
                        if isinstance(input_item, dict) and input_item.get("type") == "custom_tool_call_output":
                            text = "".join(part.get("text", "") for part in (input_item.get("output") or []) if isinstance(part, dict))
                            start = text.find('{"count"')
                            if start >= 0:
                                try:
                                    session_js = json.loads(text[start:])
                                except json.JSONDecodeError:
                                    pass
                                break
                evidence["session_js_result"] = session_js
                session_names = []
                if isinstance(session_js, dict):
                    session_names = sorted(
                        name.removeprefix("mcp__requirement_space__")
                        for name in (session_js.get("names") or [])
                        if isinstance(name, str) and name.startswith("mcp__requirement_space__")
                    )
                names_in_request = session_names
            finally:
                app.close()

            evidence["catalog_count"] = len(catalog_names)
            evidence["session_mcp_names"] = names_in_request
            evidence["session_mcp_count"] = len(names_in_request)
            evidence["missing_from_session"] = sorted(set(catalog_names) - set(names_in_request))
            evidence["extra_in_session"] = sorted(set(names_in_request) - set(catalog_names))
            evidence["session_exact_catalog"] = names_in_request == catalog_names
            evidence["discovery_exact_catalog"] = server_names == catalog_names
            evidence["discovery_equals_session"] = server_names == names_in_request
            evidence["negative_discovery_missing"] = sorted(set(catalog_names) - set(server_names))
            skill_lines = (WORKSPACE / "plugin" / "requirement-space" / "skills" / "requirement-space" / "SKILL.md").read_text(encoding="utf-8").splitlines()
            blob = " ".join(
                str(part.get("text", ""))
                for item in (simulator.requests[0].get("input") or []) if isinstance(item, dict) and isinstance(item.get("content"), list)
                for part in item["content"] if isinstance(part, dict)
            )
            nonempty = [(j, line) for j, line in enumerate(skill_lines, 1) if line.strip()]
            evidence["skill_prompt"] = {
                "has_skill_prompt": "requirement-space:requirement-space" in json.dumps(simulator.requests, ensure_ascii=False),
                "sections_present": {line: line in blob for line in skill_lines if line.startswith("## ")},
                "included_lines": [j for j, line in nonempty if line in blob],
                "missing_lines": [j for j, line in nonempty if line not in blob],
                "last_paragraph_present": nonempty[-1][1] in blob if nonempty else False,
                "last_paragraph": nonempty[-1][1] if nonempty else None,
                "core_rule_markers": {
                    marker: marker in blob
                    for marker in [
                        "Never use shell/command execution", "expected_model_revision", "ReadRef is navigation",
                        "idempotency key", "confirmation_status", "409 revision_conflict", "Reviewers do not automatically",
                        "protected `main`", "returned links", "current-session availability",
                    ]
                },
            }
            (EVIDENCE / "synthetic_requests.json").write_text(json.dumps(simulator.requests, ensure_ascii=False, indent=2), encoding="utf-8")
            if simulator.requests:
                evidence["first_request_shape"] = {
                    "keys": sorted(simulator.requests[0].keys()),
                    "input_items": [
                        {"keys": sorted(item.keys()) if isinstance(item, dict) else type(item).__name__,
                         "type": item.get("type") if isinstance(item, dict) else None,
                         "tools_count": len(item.get("tools") or []) if isinstance(item, dict) else None}
                        for item in (simulator.requests[0].get("input") or [])
                    ],
                }
            (EVIDENCE / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            assert_expectations(evidence, catalog_names)
        print(json.dumps({"run_dir": str(EVIDENCE), "session_mcp_count": evidence.get("session_mcp_count"), "discovery_exact_catalog": evidence.get("discovery_exact_catalog"), "session_exact_catalog": evidence.get("session_exact_catalog"), "discovery_equals_session": evidence.get("discovery_equals_session"), "missing_from_session": len(evidence.get("missing_from_session") or []), "truncation_warning": evidence.get("truncation_warning")}, ensure_ascii=False, indent=2))
    finally:
        backend.terminate()
        try:
            backend.wait(timeout=15)
        except Exception:
            backend.kill()
        backend_log.close()
        if runtime_created is not None and runtime_created.exists():
            resolved = runtime_created.resolve()
            if resolved.parent == RUNTIME_ROOT.resolve() and runtime_created.name.startswith(f"client-{MODE}-"):
                force_rmtree(runtime_created)


if __name__ == "__main__":
    main()
