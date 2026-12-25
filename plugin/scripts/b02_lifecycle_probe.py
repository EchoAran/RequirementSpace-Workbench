"""Verify documented install -> remove -> marketplace remove -> reinstall flow."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
EVIDENCE = WORKSPACE / "plugin" / "verification" / "round2" / "lifecycle.json"
CODEX_JS = Path(os.environ["APPDATA"]) / "npm" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
MARKETPLACE = WORKSPACE / "plugin" / "dist" / "marketplace"
RUNTIME_ROOT = Path(r"E:\CodexTemp\RequirementSpace-Workbench")


def main() -> None:
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    runtime = Path(tempfile.mkdtemp(prefix="b02-lifecycle-", dir=str(RUNTIME_ROOT)))
    (runtime / ".codex").mkdir()
    env = os.environ.copy()
    env.update({"USERPROFILE": str(runtime), "HOME": str(runtime), "CODEX_HOME": str(runtime / ".codex")})
    steps: list[dict] = []
    try:
        def run(name: str, *args: str):
            proc = subprocess.run(
                ["node", str(CODEX_JS), *args],
                cwd=str(WORKSPACE),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=120,
            )
            steps.append(
                {
                    "name": name,
                    "args": list(args),
                    "returncode": proc.returncode,
                    "stdout": proc.stdout[:5000],
                    "stderr": proc.stderr[:2000],
                }
            )
            return proc

        assert run("marketplace_add", "plugin", "marketplace", "add", str(MARKETPLACE), "--json").returncode == 0
        assert run("plugin_add", "plugin", "add", "requirement-space@requirement-space-local", "--json").returncode == 0
        run("plugin_list_installed", "plugin", "list")
        run("mcp_list_installed", "mcp", "list")
        remove = run("plugin_remove", "plugin", "remove", "requirement-space@requirement-space-local", "--json")
        assert remove.returncode == 0, remove.stderr
        run("plugin_list_removed", "plugin", "list")
        run("mcp_list_removed", "mcp", "list")
        marketplace_remove = run("marketplace_remove", "plugin", "marketplace", "remove", "requirement-space-local")
        assert marketplace_remove.returncode == 0, marketplace_remove.stderr
        run("marketplace_list_removed", "plugin", "marketplace", "list")
        assert run("marketplace_add_again", "plugin", "marketplace", "add", str(MARKETPLACE), "--json").returncode == 0
        assert run("plugin_add_again", "plugin", "add", "requirement-space@requirement-space-local", "--json").returncode == 0
        reinstall = run("plugin_list_reinstalled", "plugin", "list")
        assert "installed, enabled" in reinstall.stdout
        (EVIDENCE.parent).mkdir(parents=True, exist_ok=True)
        EVIDENCE.write_text(json.dumps({"ok": True, "steps": steps}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "steps": [step["name"] for step in steps]}, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(runtime, ignore_errors=True)


if __name__ == "__main__":
    main()
