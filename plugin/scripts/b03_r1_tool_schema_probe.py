"""B03 R1: capture real MCP tool schemas/descriptions for typed writes."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import sys
import threading
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import MCPCaller, issue_oauth_token, register_oauth_client, wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03_r1" / "tool_schema"
TOOLS = ("write_feature", "write_scenario", "write_acceptance_criterion", "apply_changes")


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    base = f"http://127.0.0.1:{port}"
    db_path = OUT / f"b03_r1_schema_{secrets.token_hex(4)}.db"
    os.environ.update(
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
    sys.path.insert(0, str(WORKSPACE))
    os.chdir(WORKSPACE)
    import uvicorn
    from backend.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_http(f"{base}/api/health")
        with httpx.Client(base_url=base, trust_env=False, timeout=60.0) as api:
            email = f"b03-r1-schema-{secrets.token_hex(4)}@example.test"
            assert api.post("/api/auth/register", json={"email": email, "password": "b03-r1-password"}).status_code == 200
            assert api.post("/api/auth/login", json={"email": email, "password": "b03-r1-password"}).status_code == 200
            redirect_uri = f"{base}/oauth/callback"
            token = issue_oauth_token(api, base, register_oauth_client(api, redirect_uri), redirect_uri)
            mcp = MCPCaller(base, token)
            try:
                tools = mcp.list_tools()
            finally:
                mcp.close()
            selected = {tool["name"]: tool for tool in tools if tool["name"] in TOOLS}
            evidence = {
                "tool_count": len(tools),
                "selected": selected,
                "checks": {
                    name: {
                        "description": selected[name].get("description"),
                        "property_descriptions": {
                            prop: value.get("description")
                            for prop, value in (selected[name].get("inputSchema") or selected[name].get("input_schema") or {}).get("properties", {}).items()
                        },
                    }
                    for name in TOOLS
                },
            }
            (OUT / "tool_schema.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            (OUT / "mcp_tools_list.json").write_text(json.dumps(tools, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(evidence["checks"], ensure_ascii=False, indent=2))
    finally:
        (OUT / "server.log").write_text("started\n", encoding="utf-8") if False else None


if __name__ == "__main__":
    main()
