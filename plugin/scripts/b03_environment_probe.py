"""B03 fresh-SQLite migration/start/restart and production-config startup probe."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03" / "environment"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        while time.time() < deadline:
            try:
                if client.get(url).status_code in (200, 401):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise RuntimeError(f"service did not start: {url}")


def start_backend(env: dict, port: int, log_path: Path):
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    wait_http(f"http://127.0.0.1:{port}/api/health")
    return proc, log


def stop(proc, log):
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except Exception:
        proc.kill()
    log.close()


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    evidence: dict = {"checks": {}}
    dev_port = free_port()
    dev_base = f"http://127.0.0.1:{dev_port}"
    dev_db = OUT / "dev_fresh.db"
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{dev_db.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
            "ENV": "development",
            "PUBLIC_BASE_URL": dev_base,
            "PUBLIC_WEB_URL": "http://127.0.0.1:3000",
            "OAUTH_API_RESOURCE": f"{dev_base}/api",
            "OAUTH_MCP_RESOURCE": f"{dev_base}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": "http://127.0.0.1:3000,http://localhost:3000",
        }
    )
    proc, log = start_backend(env, dev_port, OUT / "dev_start1.log")
    try:
        with httpx.Client(base_url=dev_base, trust_env=False, timeout=30.0) as http:
            email = f"b03-env-{secrets.token_hex(4)}@example.test"
            password = "b03-env-password"
            assert http.post("/api/auth/register", json={"email": email, "password": password}).status_code == 200
            assert http.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
            created = http.post("/api/blank_projects", json={"name": "B03 Environment", "initial_intent": "Verify fresh DB and restart"}).json()
            project_ref = created["projectId"]
            branch_ref = created["editableBranchId"]
            hydrate = http.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref})
            assert hydrate.status_code == 200, hydrate.text
            revision = hydrate.json()["modelRevision"]
            actor = http.post(
                f"/api/projects/{project_ref}/actors", params={"branch": branch_ref},
                json={"name": "Persisted Actor", "description": "survives restart"},
                headers={"X-Model-Revision": str(revision)},
            )
            assert actor.status_code == 200, actor.text
            conn = sqlite3.connect(dev_db.resolve().as_uri() + "?mode=ro", uri=True)
            alembic_version = conn.execute("select version_num from alembic_version").fetchone()[0]
            table_count = conn.execute("select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'").fetchone()[0]
            conn.close()
            evidence["checks"]["fresh_sqlite_first_start"] = {
                "health": http.get("/api/health").status_code,
                "alembic_version": alembic_version,
                "table_count": table_count,
                "project_ref": project_ref,
                "revision_after_actor": revision + 1,
                "actor_write_status": actor.status_code,
            }
    finally:
        stop(proc, log)

    # Restart with the same file database.
    proc, log = start_backend(env, dev_port, OUT / "dev_start2.log")
    try:
        with httpx.Client(base_url=dev_base, trust_env=False, timeout=30.0) as http:
            login = http.post("/api/auth/login", json={"email": email, "password": password})
            assert login.status_code == 200, login.text
            hydrate = http.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref})
            assert hydrate.status_code == 200, hydrate.text
            body = hydrate.json()
            actors = []
            for feature in (body.get("projectDetail") or {}).get("features") or []:
                for scenario in feature.get("scenarios") or []:
                    pass
            evidence["checks"]["restart_same_sqlite"] = {
                "health": http.get("/api/health").status_code,
                "login_status": login.status_code,
                "hydrate_status": hydrate.status_code,
                "revision_after_restart": body.get("modelRevision"),
                "contains_actor": "Persisted Actor" in hydrate.text,
                "alembic_version_after": (lambda: sqlite3.connect(dev_db.resolve().as_uri() + "?mode=ro", uri=True).execute("select version_num from alembic_version").fetchone()[0])(),
            }
    finally:
        stop(proc, log)

    # Production configuration can start the same app with HTTPS public origins and secure cookies.
    prod_port = free_port()
    prod_base = f"https://workbench.example.test:{prod_port}"
    prod_db = OUT / "prod_config.db"
    prod_env = os.environ.copy()
    prod_env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{prod_db.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(OUT / "prod_knowledge"),
            "ENV": "production",
            "AUTH_COOKIE_SECURE": "true",
            "PUBLIC_BASE_URL": "https://workbench.example.test",
            "PUBLIC_WEB_URL": "https://web.example.test",
            "OAUTH_API_RESOURCE": "https://workbench.example.test/api",
            "OAUTH_MCP_RESOURCE": "https://workbench.example.test/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": "https://web.example.test",
        }
    )
    # The public origins are HTTPS names, while the local listener is used only for
    # a config-startup check; this does not claim public/TLS reachability.
    prod_log = (OUT / "prod_start.log").open("w", encoding="utf-8")
    prod = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(prod_port), "--log-level", "warning"],
        cwd=str(WORKSPACE), env=prod_env, stdout=prod_log, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 40
        started = False
        while time.time() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{prod_port}/api/health", trust_env=False, timeout=2).status_code == 200:
                    started = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        metadata = httpx.get(f"http://127.0.0.1:{prod_port}/.well-known/oauth-authorization-server", trust_env=False, timeout=5)
        evidence["checks"]["production_config_startup"] = {
            "local_health_started": started,
            "metadata_status": metadata.status_code,
            "issuer": metadata.json().get("issuer") if metadata.status_code == 200 else None,
            "public_origin_not_claimed_reachable": True,
        }
    finally:
        prod.terminate()
        try:
            prod.wait(timeout=15)
        except Exception:
            prod.kill()
        prod_log.close()

    (OUT / "environment.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
