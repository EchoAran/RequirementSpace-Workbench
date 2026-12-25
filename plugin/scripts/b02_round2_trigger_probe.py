"""Round-2 explicit invocation check using a local synthetic prompt observer.

This does NOT use a real model or formal Codex credentials. It installs the
built plugin into an isolated Codex profile, points Codex at a local Responses
endpoint, and records whether the first model request contains the full Skill
body. It also checks a standalone skill install for the short name.

The observer is intentionally independent of the Requirement Space backend:
no OAuth credentials, project data, or MCP tool calls are involved.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
EVIDENCE = WORKSPACE / "plugin" / "verification" / "round2" / "trigger"
DIST = WORKSPACE / "plugin" / "dist"
CODEX_JS = Path(os.environ["APPDATA"]) / "npm" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
RUNTIME_ROOT = Path(r"E:\CodexTemp\RequirementSpace-Workbench")
VERSION = json.loads((WORKSPACE / "plugin" / "requirement-space" / "plugin.json").read_text(encoding="utf-8"))["version"]


class Observer(http.server.BaseHTTPRequestHandler):
    snapshots: list[dict] = []
    lock = threading.Lock()

    def log_message(self, *_args):
        return

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        encoding = self.headers.get("Content-Encoding", "")
        if encoding == "zstd":
            try:
                import zstandard
            except ImportError as error:
                raise RuntimeError("observer needs zstandard to decode Codex requests") from error
            raw = zstandard.ZstdDecompressor().decompress(raw)
        payload = json.loads(raw)
        blob = json.dumps(payload.get("input"), ensure_ascii=False)
        snapshot = {
            "compressed": encoding,
            "sent": True,
            "listed_qualified": "requirement-space:requirement-space" in blob,
            "listed_short": "- requirement-space:" in blob,
            "full_instructions": "Tool name gate and reference selection" in blob,
            "inline_names_present": all(
                name in blob
                for name in (
                    "generate_acceptance_criteria_inline",
                    "inline_semantic_compare",
                    "inline_export_json",
                )
            ),
            "skill_tag": "<skill>" in blob,
            "tool_count": len(payload.get("tools", []) or []),
            "input_items": len(payload.get("input", []) or []),
        }
        with Observer.lock:
            Observer.snapshots.append(snapshot)
        item = {
            "type": "message",
            "role": "assistant",
            "id": "msg_round2",
            "content": [{"type": "output_text", "text": "OK", "annotations": []}],
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in (
            {"type": "response.created", "response": {"id": "resp_round2", "status": "in_progress", "output": []}},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": {"id": "resp_round2", "status": "completed", "output": [item]}},
        ):
            self.wfile.write(
                ("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode()
            )
        self.wfile.flush()


def force_rmtree(path: Path) -> None:
    if not path.exists():
        return

    def on_error(func, target, _excinfo):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    shutil.rmtree(path, onerror=on_error)


def run_codex(args: list[str], env: dict, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["node", str(CODEX_JS), *args],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=100,
    )


def provider_args(port: int) -> list[str]:
    return [
        "-m", "synthetic-model",
        "-c", 'model_provider="local_round2"',
        "-c", 'model_providers.local_round2.name="Local synthetic prompt observer"',
        "-c", f'model_providers.local_round2.base_url="http://127.0.0.1:{port}/v1"',
        "-c", 'model_providers.local_round2.wire_api="responses"',
        "-c", 'model_providers.local_round2.requires_openai_auth=false',
        "-c", 'model_providers.local_round2.request_max_retries=0',
    ]


def prompt_run(label: str, prompt: str, env: dict, cwd: Path, server_port: int, extra: list[str]) -> dict:
    Observer.snapshots = []
    args = [
        "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
        "--disable", "memories", "--disable", "multi_agent",
        "--disable", "skill_mcp_dependency_install", "--json",
        *provider_args(server_port), *extra, prompt,
    ]
    started = time.time()
    proc = run_codex(args, env, cwd)
    observed = list(Observer.snapshots)
    return {
        "label": label,
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-1200:],
        "stderr_tail": proc.stderr[-1200:] if proc.returncode else "",
        "stderr_has_mcp_startup_noise": ("rmcp::transport" in proc.stderr or "HTTP 502" in proc.stderr),
        "requests": observed,
        "first_request": observed[0] if observed else {},
        "seconds": round(time.time() - started, 2),
    }


def main() -> None:
    if EVIDENCE.exists():
        force_rmtree(EVIDENCE)
    EVIDENCE.mkdir(parents=True)
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Observer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server_port = server.server_address[1]
    runtime_plugin = Path(tempfile.mkdtemp(prefix="b02-trigger-plugin-", dir=str(RUNTIME_ROOT)))
    runtime_standalone = Path(tempfile.mkdtemp(prefix="b02-trigger-standalone-", dir=str(RUNTIME_ROOT)))
    evidence: dict = {
        "mode": "local synthetic prompt observer; no real model, no formal Codex credentials",
        "note": "No Requirement Space backend is started in this probe. The plugin MCP server may log startup/connection noise in stderr; these are not tool calls and do not affect the prompt-injection observation.",
        "plugin_version": VERSION,
        "host": {"codex_cli": "0.149.1", "platform": "Windows"},
        "plugin_install": {},
        "plugin_prompts": {},
        "standalone_prompt": {},
    }
    try:
        # A. Plugin installation in an isolated profile.
        (runtime_plugin / ".codex").mkdir()
        env_plugin = os.environ.copy()
        env_plugin.update(
            {
                "USERPROFILE": str(runtime_plugin),
                "HOME": str(runtime_plugin),
                "CODEX_HOME": str(runtime_plugin / ".codex"),
            }
        )
        add_marketplace = run_codex(
            ["plugin", "marketplace", "add", str(DIST / "marketplace"), "--json"],
            env_plugin, WORKSPACE,
        )
        add_plugin = run_codex(
            ["plugin", "add", "requirement-space@requirement-space-local", "--json"],
            env_plugin, WORKSPACE,
        )
        evidence["plugin_install"] = {
            "marketplace_add_returncode": add_marketplace.returncode,
            "plugin_add_returncode": add_plugin.returncode,
            "plugin_add_stdout": add_plugin.stdout[-1500:],
            "marketplace_add_stderr": add_marketplace.stderr[-500:],
            "plugin_add_stderr": add_plugin.stderr[-500:],
        }
        if add_marketplace.returncode != 0 or add_plugin.returncode != 0:
            raise RuntimeError("isolated plugin install failed")

        evidence["plugin_prompts"]["qualified"] = prompt_run(
            "qualified", "$requirement-space:requirement-space Clarify these requirements.", env_plugin, runtime_plugin, server_port, []
        )
        evidence["plugin_prompts"]["short"] = prompt_run(
            "short", "$requirement-space Clarify these requirements.", env_plugin, runtime_plugin, server_port, []
        )
        evidence["plugin_prompts"]["natural"] = prompt_run(
            "natural",
            "请帮我澄清这条软件需求：“校园餐厅支持学生提前预订午餐，取餐超时取消。”只在对话中整理用户已说的事实与待确认假设，没有现有项目，不连接后台，不执行任何写入。",
            env_plugin, runtime_plugin, server_port, [],
        )

        # B. Standalone skill install for the bare skill name.
        (runtime_standalone / ".codex").mkdir()
        standalone_cwd = runtime_standalone / "work"
        standalone_cwd.mkdir()
        skill_source = DIST / f"requirement-space-{VERSION}" / "skills" / "requirement-space"
        standalone_skill = standalone_cwd / ".agents" / "skills" / "requirement-space"
        shutil.copytree(skill_source, standalone_skill)
        env_standalone = os.environ.copy()
        env_standalone.update(
            {
                "USERPROFILE": str(runtime_standalone),
                "HOME": str(runtime_standalone),
                "CODEX_HOME": str(runtime_standalone / ".codex"),
            }
        )
        evidence["standalone_prompt"] = prompt_run(
            "standalone-short",
            "$requirement-space Clarify these requirements.",
            env_standalone, standalone_cwd, server_port,
            ["--ignore-user-config", "--disable", "plugins"],
        )
    finally:
        server.shutdown()
        server.server_close()
        force_rmtree(runtime_plugin)
        force_rmtree(runtime_standalone)
        (EVIDENCE / "injection.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps({
        "qualified": evidence["plugin_prompts"].get("qualified", {}).get("first_request"),
        "short": evidence["plugin_prompts"].get("short", {}).get("first_request"),
        "natural": evidence["plugin_prompts"].get("natural", {}).get("first_request"),
        "standalone": evidence["standalone_prompt"].get("first_request"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if sys.version_info < (3, 10):
        raise SystemExit("this probe requires Python 3.10+")
    main()
