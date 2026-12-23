"""Verify startup recovery on a copy of an already-20261221_000001 database."""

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
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path("E:/CodexTemp/RequirementSpace-Workbench/progress_r3_evidence_20261222")
SOURCE = Path("E:/CodexTemp/RequirementSpace-Workbench/progress_r2_independent_uebdm4tb/upgrade.db")
OUT = ROOT / ("existing-r2-db-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3))


def snapshot(db: Path):
    with sqlite3.connect(db) as connection:
        assert connection.execute("select version_num from alembic_version").fetchone()[0] == "20261221_000001"
        rows = connection.execute(
            "select id,kano_status,kano_generation_status,kano_generation_run_id,"
            "model_revision,activity_sequence from branch_workspaces order by id"
        ).fetchall()
        events = connection.execute("select count(*) from activity_events").fetchone()[0]
        receipts = connection.execute("select count(*) from operation_receipts").fetchone()[0]
        return {"rows": rows, "events": events, "receipts": receipts}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=False)
    db = OUT / "already-r2.db"
    shutil.copyfile(SOURCE, db)
    before = snapshot(db)
    with sqlite3.connect(db) as connection:
        project_ref, branch_ref = connection.execute(
            "select p.public_id,b.public_id from projects p "
            "join requirement_branches b on b.project_id=p.id "
            "join branch_workspaces w on w.branch_id=b.id where w.id=4"
        ).fetchone()
    evidence = {"database": str(db), "before": before, "boots": []}
    for index in range(2):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env.update({
            "DATABASE_URL": "sqlite+aiosqlite:///" + db.as_posix(),
            "PUBLIC_BASE_URL": base,
            "PUBLIC_WEB_URL": base,
            "OAUTH_API_RESOURCE": base + "/api",
            "OAUTH_MCP_RESOURCE": base + "/mcp",
            "ENV": "development",
        })
        log_path = OUT / f"boot{index}.log"
        with log_path.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(Path.cwd()), env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                with httpx.Client(base_url=base, trust_env=False, timeout=10) as api:
                    for _ in range(150):
                        if server.poll() is not None:
                            raise RuntimeError("startup failed")
                        try:
                            if api.get("/api/health").status_code == 200:
                                break
                        except httpx.ConnectError:
                            pass
                        time.sleep(0.3)
                    else:
                        raise TimeoutError("server did not start")
                    login = api.post("/api/auth/login", json={"email": "stage-cross@example.test", "password": "stage-cross-password"})
                    assert login.status_code == 200, login.text
                    stage = api.get(f"/api/projects/{project_ref}/stage-progress", params={"branch": branch_ref})
                    assert stage.status_code == 200, stage.text
                    scope = stage.json()["stages"][2]
                    assert scope["analysisStatus"]["status"] == "failed", scope
                    assert scope["contentComplete"] is False and scope["transitionAvailable"] is False, scope
                    after = snapshot(db)
                    assert after["rows"][3][1] == "missing"
                    assert after["rows"][3][2] == "failed"
                    assert after["rows"][3][3] is None
                    assert after["rows"][3][4:] == before["rows"][3][4:]
                    assert after["rows"][:3] == before["rows"][:3]
                    assert after["events"] == before["events"]
                    assert after["receipts"] == before["receipts"]
                    evidence["boots"].append({"after": after, "scope": scope})
            finally:
                server.terminate()
                server.wait(timeout=15)
    assert evidence["boots"][0]["after"] == evidence["boots"][1]["after"]
    (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run_dir": str(OUT), "ok": True}))


if __name__ == "__main__":
    main()
