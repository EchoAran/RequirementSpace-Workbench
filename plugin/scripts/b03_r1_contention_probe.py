"""B03 R1 real-HTTP contention probe.

Runs the real FastAPI app in-process on a fresh SQLite database and submits
two different accounts' blank-project/knowledge-workspace writes concurrently.
It records response bodies, request IDs, DB counts, and connection-pool state.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import secrets
import shutil
import socket
import sqlite3
import sys
import threading
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
TAG = os.environ.get("B03_R1_TAG", "run")
OUT = WORKSPACE / "plugin" / "verification" / "b03_r1" / "contention" / TAG
TABLES = (
    "projects",
    "project_members",
    "requirement_commits",
    "requirement_branches",
    "branch_workspaces",
    "knowledge_workspaces",
    "audit_logs",
    "activity_events",
    "operation_receipts",
)


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def counts(db_path: Path) -> dict[str, int]:
    connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {
            table: int(connection.execute(f"select count(*) from {table}").fetchone()[0])
            for table in TABLES
        }
    finally:
        connection.close()


async def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = OUT / "contention.db"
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
    import httpx
    import uvicorn
    from backend.main import app
    from backend.database.database import engine

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    evidence: dict = {"base": base, "pairs": [], "checks": {}}
    try:
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=60.0) as owner_a, httpx.AsyncClient(base_url=base, trust_env=False, timeout=60.0) as owner_b:
            for label, client in (("a", owner_a), ("b", owner_b)):
                email = f"b03-r1-{label}-{secrets.token_hex(4)}@example.test"
                password = "b03-r1-password"
                reg = await client.post("/api/auth/register", json={"email": email, "password": password})
                assert reg.status_code == 200, reg.text
                login = await client.post("/api/auth/login", json={"email": email, "password": password})
                assert login.status_code == 200, login.text
                evidence.setdefault("accounts", {})[label] = email

            def pool_state() -> int | None:
                try:
                    return int(engine.sync_engine.pool.checkedout())
                except Exception:
                    return None

            evidence["checks"]["pool_before"] = pool_state()
            evidence["checks"]["base_counts"] = counts(db_path)
            read_statuses: list[int] = []

            async def pair(kind: str, index: int, path: str, payload: dict | None) -> None:
                before = counts(db_path)
                request_ids = {
                    "a": f"b03-r1-{kind}-{index}-a-{secrets.token_hex(4)}",
                    "b": f"b03-r1-{kind}-{index}-b-{secrets.token_hex(4)}",
                }

                async def send(client, label: str):
                    response = await client.post(
                        path,
                        json=payload,
                        headers={"X-Request-ID": request_ids[label]},
                    )
                    body = None
                    try:
                        body = response.json()
                    except Exception:
                        body = response.text[:500]
                    return {
                        "account": label,
                        "status": response.status_code,
                        "request_id_header": response.headers.get("X-Request-ID"),
                        "body": body,
                    }

                results = await asyncio.gather(send(owner_a, "a"), send(owner_b, "b"))
                after = counts(db_path)
                deltas = {table: after[table] - before[table] for table in TABLES}
                entry = {
                    "kind": kind,
                    "index": index,
                    "results": results,
                    "deltas": deltas,
                    "counts_after": after,
                }
                if kind == "project":
                    success_count = sum(1 for item in results if item["status"] == 200)
                    failure_items = [item for item in results if item["status"] == 503]
                    if failure_items:
                        failure = failure_items[0]
                        detail = failure["body"].get("detail") if isinstance(failure["body"], dict) else failure["body"]
                        entry["failure_contract"] = {
                            "has_code": "write_contention" in json.dumps(failure["body"], ensure_ascii=False),
                            "has_retryable": "retryable" in json.dumps(failure["body"], ensure_ascii=False),
                            "request_id_echoed": (
                                isinstance(detail, dict) and failure["body"].get("request_id") == request_ids[failure["account"]]
                            ),
                            "safe_detail_visible": isinstance(detail, dict) and detail.get("code") == "write_contention",
                        }
                evidence["pairs"].append(entry)

            for index in range(3):
                await pair("project", index, "/api/blank_projects", {"name": f"B03 R1 Contention {index}", "initial_intent": "concurrent project"})
            for index in range(2):
                await pair("knowledge", index, "/api/knowledge_workspaces", {})

            await asyncio.sleep(0.5)
            gc.collect()
            evidence["checks"]["pool_after_requests"] = pool_state()
            for _ in range(10):
                response = await owner_a.get("/api/projects")
                read_statuses.append(response.status_code)
            await asyncio.sleep(0.5)
            gc.collect()
            evidence["checks"]["pool_after_reads"] = pool_state()
            evidence["checks"]["read_statuses"] = read_statuses
            evidence["checks"]["final_counts"] = counts(db_path)
            evidence["checks"]["after_reads_counts"] = counts(db_path)
    finally:
        (OUT / "checks.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
