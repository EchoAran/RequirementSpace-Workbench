"""B03 R1 AC draft revision/cursor browser probe.

Covers What-page and right-panel edits when an external MCP write changes the
same object or an unrelated actor, then exercises normal local consecutive saves
and a cross-object local save.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import MCPCaller, issue_oauth_token, register_oauth_client, wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03_r1" / "ac_draft"
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"
TABLES = (
    "branch_workspaces", "scenario_acceptance_criteria", "scenarios", "actors", "features",
    "requirement_commits", "audit_logs", "activity_events", "operation_receipts",
)


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    base = "http://127.0.0.1:8000"
    web = "http://127.0.0.1:3000"
    db_path = OUT / f"b03_r1_ac_{secrets.token_hex(4)}.db"
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(OUT / "knowledge"),
            "ENV": "development",
            "PUBLIC_BASE_URL": base,
            "PUBLIC_WEB_URL": web,
            "OAUTH_API_RESOURCE": f"{base}/api",
            "OAUTH_MCP_RESOURCE": f"{base}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": web,
        }
    )
    backend_log = (OUT / "backend.log").open("w", encoding="utf-8")
    frontend_log = (OUT / "frontend.log").open("w", encoding="utf-8")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000", "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    frontend = subprocess.Popen(
        ["node", str(WORKSPACE / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"],
        cwd=str(WORKSPACE / "frontend"), env=env, stdout=frontend_log, stderr=subprocess.STDOUT,
    )
    mcp = None
    evidence: dict = {"base": base, "web": web, "database": str(db_path), "cases": {}}
    try:
        wait_http(f"{base}/api/health")
        wait_http(web + "/")
        with httpx.Client(base_url=base, trust_env=False, timeout=60.0) as api, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            email = f"b03-r1-ac-{secrets.token_hex(4)}@example.test"
            password = "b03-r1-password"
            page.goto(f"{web}/register")
            page.wait_for_timeout(700)
            inputs = page.locator("input")
            inputs.nth(0).fill(email)
            inputs.nth(1).fill(password)
            inputs.nth(2).fill(password)
            page.get_by_role("button", name="完成注册并登录").click()
            page.wait_for_url(f"{web}/home", timeout=15000)
            page.wait_for_timeout(500)
            assert api.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
            redirect_uri = f"{base}/oauth/callback"
            client_id = register_oauth_client(api, redirect_uri)
            token = issue_oauth_token(api, base, client_id, redirect_uri)
            mcp = MCPCaller(base, token)

            wire: list[dict] = []
            page.on(
                "response",
                lambda response: wire.append(
                    {
                        "status": response.status,
                        "revision": response.request.headers.get("x-model-revision"),
                        "last_seen_updated_at": (response.request.post_data_json or {}).get("last_seen_updated_at"),
                        "branch": (response.url.split("branch=")[-1] if "branch=" in response.url else None),
                    }
                )
                if response.request.method == "PUT" and "acceptance_criteria" in response.url
                else None,
            )

            def counts() -> dict[str, int]:
                connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    return {table: int(connection.execute(f"select count(*) from {table}").fetchone()[0]) for table in TABLES}
                finally:
                    connection.close()

            def hydrate(project_ref: str, branch_ref: str) -> dict:
                return api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()

            def revision(project_ref: str, branch_ref: str) -> int:
                return int(hydrate(project_ref, branch_ref)["modelRevision"])

            def find_ac(project_ref: str, branch_ref: str, criterion_id: int) -> dict:
                body = hydrate(project_ref, branch_ref)
                for feature in (body.get("projectDetail") or {}).get("features") or []:
                    for scenario in feature.get("scenarios") or []:
                        for criterion in scenario.get("acceptanceCriteria") or []:
                            if criterion.get("criterionId") == criterion_id:
                                return criterion
                return {}

            def mcp_write(project_ref: str, branch_ref: str, tool: str, fields: dict, operation: str = "create", object_ref: str | None = None) -> dict:
                args = {
                    "operation": operation,
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "fields": fields,
                    "expected_model_revision": revision(project_ref, branch_ref),
                    "idempotency_key": f"b03-r1-ac-{tool}-{secrets.token_hex(4)}",
                }
                if object_ref is not None:
                    args["object_ref"] = object_ref
                result = mcp.call(tool, args)
                if not result["ok"]:
                    raise RuntimeError(f"{tool} failed: {result}")
                return result

            def setup_project() -> dict:
                project = api.post("/api/blank_projects", json={"name": f"B03 R1 AC {secrets.token_hex(3)}", "initial_intent": "AC draft revision"}).json()
                project_ref = project["projectId"]
                branch_ref = project["editableBranchId"]
                actor = mcp_write(project_ref, branch_ref, "write_actor", {"name": "学生", "description": "AC actor"})["body"]["refs"]["input"]
                feature = mcp_write(
                    project_ref, branch_ref, "write_feature",
                    {"name": "预约自提", "description": "AC feature", "actors": [{"kind": "actor", "logical_uuid": actor["logical_uuid"]}]},
                )["body"]["refs"]["input"]
                scenario = mcp_write(
                    project_ref, branch_ref, "write_scenario",
                    {
                        "name": "预约成功", "content": "学生预约成功",
                        "feature": {"kind": "feature", "logical_uuid": feature["logical_uuid"]},
                        "actor": {"kind": "actor", "logical_uuid": actor["logical_uuid"]},
                    },
                )["body"]["refs"]["input"]
                ac1 = mcp_write(
                    project_ref, branch_ref, "write_acceptance_criterion",
                    {
                        "content": "Given a reservation, When 24 hours elapse without pickup, Then the reservation is released",
                        "scenario": {"kind": "scenario", "logical_uuid": scenario["logical_uuid"]},
                    },
                )["body"]["refs"]["input"]
                ac2 = mcp_write(
                    project_ref, branch_ref, "write_acceptance_criterion",
                    {
                        "content": "Given a reservation, When pickup succeeds, Then the reservation is completed",
                        "scenario": {"kind": "scenario", "logical_uuid": scenario["logical_uuid"]},
                    },
                )["body"]["refs"]["input"]
                while revision(project_ref, branch_ref) < 9:
                    mcp_write(project_ref, branch_ref, "write_actor", {"name": f"填充参与者 {secrets.token_hex(2)}", "description": "revision filler"})
                rev = revision(project_ref, branch_ref)
                assert rev == 9, rev
                return {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "actor": actor, "feature": feature, "scenario": scenario,
                    "ac1": ac1, "ac2": ac2, "revision": rev,
                }

            def open_what(project_ref: str, branch_ref: str) -> None:
                page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
                page.wait_for_timeout(1500)
                page.get_by_role("button", name="场景与验收标准", exact=True).first.wait_for(timeout=8000)

            def open_modal() -> None:
                page.get_by_role("button", name="场景与验收标准", exact=True).first.click()
                page.wait_for_timeout(700)

            def modal_locator():
                return page.locator("div.fixed.inset-0").filter(has_text="场景与验收标准")

            def close_modal() -> None:
                page.locator("div.fixed.inset-0 > div > div").first.locator("button").last.click()
                page.wait_for_timeout(300)

            def open_right_panel(project_ref: str, branch_ref: str, ac_content: str) -> None:
                open_what(project_ref, branch_ref)
                open_modal()
                modal = modal_locator()
                modal.get_by_text("验收标准", exact=False).last.click()
                page.wait_for_timeout(400)
                close_modal()
                page.get_by_role("button", name="原生 Gherkin 文本").click()
                page.wait_for_timeout(300)

            def snapshot(project_ref: str, branch_ref: str, criterion_id: int) -> dict:
                body = hydrate(project_ref, branch_ref)
                return {
                    "revision": body.get("modelRevision"),
                    "activityCursor": body.get("activityCursor"),
                    "head": body.get("headCommitPublicId"),
                    "ac": find_ac(project_ref, branch_ref, criterion_id).get("criterionContent"),
                    "counts": counts(),
                }

            def conflict_text() -> str:
                alerts = page.locator("[role=alert]").all_inner_texts()
                body = page.locator("body").inner_text()
                return (" || ".join(alerts) + " || " + body).strip()

            # What-page cases: same object external update, then unrelated actor.
            for case_name, external_kind in (("what_same_ac", "ac"), ("what_unrelated_actor", "actor")):
                setup = setup_project()
                project_ref, branch_ref = setup["project_ref"], setup["branch_ref"]
                open_what(project_ref, branch_ref)
                open_modal()
                page.get_by_label("编辑验收标准").first.click()
                page.wait_for_timeout(400)
                page.locator("input").nth(0).fill("a draft buyer")
                draft_before = page.locator("input").nth(0).input_value()
                before_agent = snapshot(project_ref, branch_ref, setup["ac1"]["id"])
                wire.clear()
                if external_kind == "ac":
                    mcp_write(
                        project_ref, branch_ref, "write_acceptance_criterion",
                        {"content": "Given an agent buyer, When they pay, Then order succeeds"},
                        operation="update", object_ref=f"acceptance_criterion:{setup['ac1']['logical_uuid']}",
                    )
                else:
                    mcp_write(project_ref, branch_ref, "write_actor", {"name": "Independent Actor", "description": "unrelated external write"})
                page.wait_for_timeout(3200)
                draft_after_agent = page.locator("input").nth(0).input_value()
                after_agent = snapshot(project_ref, branch_ref, setup["ac1"]["id"])
                page.get_by_role("button", name="确认保存").last.click()
                page.wait_for_timeout(1600)
                after_save = snapshot(project_ref, branch_ref, setup["ac1"]["id"])
                notice = conflict_text()
                evidence["cases"][case_name] = {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "criterion_id": setup["ac1"]["id"], "ac_logical_uuid": setup["ac1"]["logical_uuid"],
                    "wire": list(wire), "draft_before": draft_before, "draft_after_agent": draft_after_agent,
                    "draft_retained_after_conflict": page.locator("input").nth(0).input_value() == draft_before,
                    "edit_before": before_agent, "after_agent": after_agent, "after_save": after_save,
                    "rejected_without_changes": after_agent["revision"] == after_save["revision"] and after_agent["counts"] == after_save["counts"] and after_agent["ac"] == after_save["ac"],
                    "conflict_prompt_visible": "并行的冲突编辑" in notice,
                    "prompt_text": notice[:500],
                }
                page.screenshot(path=str(OUT / f"{case_name}.png"), full_page=True)
                # Leave this scenario's modal closed before opening the next project.
                close_modal()
                page.wait_for_timeout(300)

            # Right-panel cases: select AC2, edit raw text, then external MCP write.
            for case_name, external_kind in (("right_same_ac", "ac"), ("right_unrelated_actor", "actor")):
                setup = setup_project()
                project_ref, branch_ref = setup["project_ref"], setup["branch_ref"]
                open_right_panel(project_ref, branch_ref, find_ac(project_ref, branch_ref, setup["ac2"]["id"])["criterionContent"])
                raw_editor = page.get_by_label("交付验收标准具体内容")
                raw_editor.fill("a right-panel draft")
                draft_before = raw_editor.input_value()
                before_agent = snapshot(project_ref, branch_ref, setup["ac2"]["id"])
                wire.clear()
                if external_kind == "ac":
                    mcp_write(
                        project_ref, branch_ref, "write_acceptance_criterion",
                        {"content": "Given an agent buyer, When they pay, Then order succeeds"},
                        operation="update", object_ref=f"acceptance_criterion:{setup['ac2']['logical_uuid']}",
                    )
                else:
                    mcp_write(project_ref, branch_ref, "write_actor", {"name": "Independent Actor", "description": "unrelated external write"})
                page.wait_for_timeout(3200)
                draft_after_agent = raw_editor.input_value()
                after_agent = snapshot(project_ref, branch_ref, setup["ac2"]["id"])
                page.get_by_role("button", name="保存更改").click()
                page.wait_for_timeout(1600)
                after_save = snapshot(project_ref, branch_ref, setup["ac2"]["id"])
                notice = conflict_text()
                evidence["cases"][case_name] = {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "criterion_id": setup["ac2"]["id"], "ac_logical_uuid": setup["ac2"]["logical_uuid"],
                    "wire": list(wire), "draft_before": draft_before, "draft_after_agent": draft_after_agent,
                    "draft_retained_after_conflict": raw_editor.input_value() == draft_before,
                    "edit_before": before_agent, "after_agent": after_agent, "after_save": after_save,
                    "rejected_without_changes": after_agent["revision"] == after_save["revision"] and after_agent["counts"] == after_save["counts"] and after_agent["ac"] == after_save["ac"],
                    "conflict_prompt_visible": "并行的冲突编辑" in notice,
                    "prompt_text": notice[:500],
                }
                page.screenshot(path=str(OUT / f"{case_name}.png"), full_page=True)

            # What-page normal consecutive local saves.
            setup = setup_project()
            project_ref, branch_ref = setup["project_ref"], setup["branch_ref"]
            open_what(project_ref, branch_ref)
            open_modal()
            wire.clear()
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("local one")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1400)
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("local two")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1400)
            evidence["cases"]["what_consecutive_local"] = {
                "wire": list(wire), "ac": find_ac(project_ref, branch_ref, setup["ac1"]["id"]).get("criterionContent"),
                "revision": revision(project_ref, branch_ref),
            }
            page.screenshot(path=str(OUT / "what-consecutive-local.png"), full_page=True)

            # Right panel + What cross-object local save while AC2's panel draft is open.
            setup = setup_project()
            project_ref, branch_ref = setup["project_ref"], setup["branch_ref"]
            ac2_content = find_ac(project_ref, branch_ref, setup["ac2"]["id"])["criterionContent"]
            open_right_panel(project_ref, branch_ref, ac2_content)
            raw_editor = page.get_by_label("交付验收标准具体内容")
            raw_editor.fill("right draft two")
            wire.clear()
            open_modal()
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("local ac one")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1500)
            close_modal()
            page.wait_for_timeout(500)
            after_ac1 = {
                "right_panel_still_open": page.get_by_label("交付验收标准具体内容").count() > 0,
                "raw_value": page.get_by_label("交付验收标准具体内容").input_value(),
            }
            page.get_by_role("button", name="保存更改").click()
            page.wait_for_timeout(1500)
            evidence["cases"]["cross_object_local"] = {
                "wire": list(wire), "after_ac1": after_ac1,
                "ac1": find_ac(project_ref, branch_ref, setup["ac1"]["id"]).get("criterionContent"),
                "ac2": find_ac(project_ref, branch_ref, setup["ac2"]["id"]).get("criterionContent"),
                "revision": revision(project_ref, branch_ref),
            }
            page.screenshot(path=str(OUT / "cross-object-local.png"), full_page=True)
            browser.close()
    finally:
        if mcp is not None:
            mcp.close()
        for proc, log in ((frontend, frontend_log), (backend, backend_log)):
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except Exception:
                proc.kill()
            log.close()
        (OUT / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
