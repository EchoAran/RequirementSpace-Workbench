"""B03 R2 real browser/backend probe: What AC save waiting and new input retention.

The Playwright route suspends only real backend responses after route.fetch();
backend writes and database assertions are real.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("B03_R2_PROBE_OUT") or (WORKSPACE / "plugin" / "verification" / "b03_r2" / "inline"))
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"
TABLES = (
    "branch_workspaces", "scenario_acceptance_criteria", "scenarios", "actors", "features",
    "requirement_commits", "audit_logs", "activity_events", "operation_receipts",
)


async def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    base = "http://127.0.0.1:8000"
    web = "http://127.0.0.1:3000"
    db_path = OUT / f"b03_r2_inline_{secrets.token_hex(4)}.db"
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
    evidence: dict = {"base": base, "web": web, "database": str(db_path), "cases": {}}
    try:
        wait_http(f"{base}/api/health")
        wait_http(web + "/")
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=60.0) as api, async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, executable_path=str(CHROME))
            context = await browser.new_context(viewport={"width": 1440, "height": 1400})
            registration = await context.new_page()
            email = f"b03-r2-inline-{secrets.token_hex(4)}@example.test"
            password = "b03-r2-password"
            await registration.goto(f"{web}/register")
            await registration.wait_for_timeout(700)
            inputs = registration.locator("input")
            await inputs.nth(0).fill(email)
            await inputs.nth(1).fill(password)
            await inputs.nth(2).fill(password)
            await registration.get_by_role("button", name="完成注册并登录").click()
            await registration.wait_for_url(f"{web}/home", timeout=15000)
            await registration.wait_for_timeout(500)
            await registration.close()
            assert (await api.post("/api/auth/login", json={"email": email, "password": password})).status_code == 200

            def counts() -> dict[str, int]:
                connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    return {table: int(connection.execute(f"select count(*) from {table}").fetchone()[0]) for table in TABLES}
                finally:
                    connection.close()

            async def hydrate(project_ref: str, branch_ref: str) -> dict:
                return (await api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref})).json()

            def find_ac(body: dict, criterion_id: int) -> dict:
                for feature in (body.get("projectDetail") or {}).get("features") or []:
                    for scenario in feature.get("scenarios") or []:
                        for criterion in scenario.get("acceptanceCriteria") or []:
                            if criterion.get("criterionId") == criterion_id:
                                return criterion
                return {}

            async def snapshot(project_ref: str, branch_ref: str, criterion_id: int) -> dict:
                body = await hydrate(project_ref, branch_ref)
                ac = find_ac(body, criterion_id)
                return {
                    "revision": body.get("modelRevision"),
                    "activityCursor": body.get("activityCursor"),
                    "head": body.get("headCommitPublicId"),
                    "ac": ac.get("criterionContent"),
                    "updatedAt": ac.get("updatedAt"),
                    "counts": counts(),
                }

            async def fixture() -> dict:
                project = (await api.post("/api/blank_projects", json={"name": f"B03 R2 Inline {secrets.token_hex(3)}", "initial_intent": "inline save waiting"})).json()
                project_ref = project["projectId"]
                branch_ref = project["editableBranchId"]

                async def rev() -> int:
                    return int((await hydrate(project_ref, branch_ref))["modelRevision"])

                async def post(path: str, payload: dict):
                    response = await api.post(
                        f"/api/projects/{project_ref}{path}", params={"branch": branch_ref}, json=payload,
                        headers={"X-Model-Revision": str(await rev())},
                    )
                    assert response.status_code == 200, response.text
                    return response.json()

                actor = await post("/actors", {"name": "学生", "description": "AC actor"})
                feature = await post("/features", {"name": "预约自提", "description": "AC feature"})
                scenario = await post("/scenarios", {"feature_id": feature["feature_id"], "actor_id": actor["actor_id"], "name": "预约成功", "content": "学生预约成功"})
                ac1 = await post(f"/scenarios/{scenario['scenario_id']}/acceptance_criteria", {"content": "Given a reservation, When 24 hours elapse without pickup, Then the reservation is released"})
                ac2 = await post(f"/scenarios/{scenario['scenario_id']}/acceptance_criteria", {"content": "Given a reservation, When pickup succeeds, Then the reservation is completed"})
                while await rev() < 9:
                    await post("/actors", {"name": f"填充参与者 {secrets.token_hex(2)}", "description": "revision filler"})
                assert await rev() == 9
                return {
                    "project_ref": project_ref, "branch_ref": branch_ref,
                    "scenario_id": scenario["scenario_id"], "ac1_id": ac1["criterion_id"], "ac2_id": ac2["criterion_id"],
                }

            async def open_editor(page, project_ref: str, branch_ref: str, ac_index: int = 0):
                await page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
                await page.wait_for_timeout(1400)
                await page.get_by_role("button", name="场景与验收标准", exact=True).first.wait_for(timeout=8000)
                await page.get_by_role("button", name="场景与验收标准", exact=True).first.click()
                await page.wait_for_timeout(600)
                await page.get_by_label("编辑验收标准").nth(ac_index).click()
                await page.wait_for_timeout(350)
                return page.locator("input").nth(0)

            async def open_page():
                return await context.new_page()

            # 1. Delayed successful response + second unsaved input; second explicit save uses confirmed basis.
            fx = await fixture()
            page = await open_page()
            field = await open_editor(page, fx["project_ref"], fx["branch_ref"])
            first_committed = asyncio.Event()
            release_first = asyncio.Event()
            records = []
            held = []
            handler_errors = []

            async def delayed_success(route):
                request = route.request
                if request.method != "PUT" or "acceptance_criteria" not in request.url:
                    await route.continue_()
                    return
                try:
                    response = await route.fetch()
                    records.append(
                        {
                            "status": response.status,
                            "request_revision": request.headers.get("x-model-revision"),
                            "last_seen_updated_at": (request.post_data_json or {}).get("last_seen_updated_at"),
                            "content": (request.post_data_json or {}).get("content"),
                            "branch": request.url.split("branch=")[-1] if "branch=" in request.url else None,
                        }
                    )
                    if not held:
                        held.append(route)
                        first_committed.set()
                        await release_first.wait()
                    await route.fulfill(response=response)
                except Exception as error:
                    handler_errors.append(repr(error))
                    raise

            await page.route(re.compile("acceptance_criteria"), delayed_success)
            await field.fill("first submitted draft")
            before = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            await page.get_by_role("button", name="确认保存").last.click()
            await asyncio.wait_for(first_committed.wait(), timeout=15)
            committed = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            input_while_held = await field.input_value()
            await field.fill("second unsaved edit")
            await page.wait_for_timeout(350)
            second_while_held = await field.input_value()
            await page.screenshot(path=str(OUT / "what-late-before-release.png"), full_page=True)
            release_first.set()
            await page.wait_for_timeout(2600)
            editor_after = await page.get_by_role("button", name="确认保存").count()
            inputs_after = await page.locator("input").evaluate_all("els => els.map(x => x.value)")
            after_release = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            await page.screenshot(path=str(OUT / "what-late-after-release.png"), full_page=True)
            # Second explicit save must use the first write's confirmed revision/time.
            await page.get_by_role("button", name="确认保存").last.click()
            await page.wait_for_timeout(2200)
            after_second = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            editor_after_second = await page.get_by_role("button", name="确认保存").count()
            await page.screenshot(path=str(OUT / "what-late-after-second-save.png"), full_page=True)
            evidence["cases"]["what_delayed_success_new_input"] = {
                "before": before,
                "committed_while_response_held": committed,
                "input_while_held": input_while_held,
                "second_input_while_held": second_while_held,
                "editor_after_release": editor_after,
                "inputs_after_release": inputs_after,
                "after_release": after_release,
                "after_second_save": after_second,
                "editor_after_second_save": editor_after_second,
                "put_records": list(records),
                "handler_errors": handler_errors,
            }
            await page.unroute(re.compile("acceptance_criteria"), delayed_success)
            await page.close()

            # 2. Real 409 while new input is typed; draft must survive.
            fx = await fixture()
            page = await open_page()
            field = await open_editor(page, fx["project_ref"], fx["branch_ref"])
            intercepted = asyncio.Event()
            proceed = asyncio.Event()
            responses = []

            def on_response(response):
                if response.request.method == "PUT" and "acceptance_criteria" in response.url:
                    responses.append(
                        {
                            "status": response.status,
                            "request_revision": response.request.headers.get("x-model-revision"),
                            "last_seen_updated_at": (response.request.post_data_json or {}).get("last_seen_updated_at"),
                        }
                    )

            page.on("response", on_response)

            async def hold_then_continue(route):
                request = route.request
                if request.method != "PUT" or "acceptance_criteria" not in request.url:
                    await route.continue_()
                    return
                if not intercepted.is_set():
                    intercepted.set()
                    await proceed.wait()
                await route.continue_()

            await page.route(re.compile("acceptance_criteria"), hold_then_continue)
            await field.fill("first submitted draft")
            before_conflict = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            await page.get_by_role("button", name="确认保存").last.click()
            await asyncio.wait_for(intercepted.wait(), timeout=15)
            target_ac = find_ac(await hydrate(fx["project_ref"], fx["branch_ref"]), fx["ac1_id"])
            external = await api.put(
                f"/api/projects/{fx['project_ref']}/scenarios/{fx['scenario_id']}/acceptance_criteria/{fx['ac1_id']}",
                params={"branch": fx["branch_ref"]},
                json={"content": "Given an external buyer, When they pay, Then external wins", "last_seen_updated_at": target_ac.get("updatedAt")},
                headers={"X-Model-Revision": str(before_conflict["revision"])},
            )
            assert external.status_code == 200, external.text
            await field.fill("second input after conflict")
            await page.wait_for_timeout(300)
            proceed.set()
            await page.wait_for_timeout(1800)
            editor_after_409 = await page.get_by_role("button", name="确认保存").count()
            after_conflict = await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])
            conflict_text = await page.locator("body").inner_text()
            evidence["cases"]["what_conflict_keeps_new_input"] = {
                "before_conflict": before_conflict,
                "after_conflict": after_conflict,
                "input_after_conflict": await field.input_value(),
                "editor_after_conflict": editor_after_409,
                "prompt_visible": "并行的冲突编辑" in conflict_text,
                "put_responses": list(responses),
            }
            await page.screenshot(path=str(OUT / "what-conflict-new-input.png"), full_page=True)
            await page.unroute(re.compile("acceptance_criteria"), hold_then_continue)
            await page.close()

            # 3. Switch to another AC while the first AC's successful response is held.
            fx = await fixture()
            page = await open_page()
            field = await open_editor(page, fx["project_ref"], fx["branch_ref"])
            first_committed = asyncio.Event()
            release_first = asyncio.Event()
            records = []
            held = []

            async def delayed_switch(route):
                request = route.request
                if request.method != "PUT" or "acceptance_criteria" not in request.url:
                    await route.continue_()
                    return
                response = await route.fetch()
                records.append(
                    {
                        "status": response.status,
                        "request_revision": request.headers.get("x-model-revision"),
                        "content": (request.post_data_json or {}).get("content"),
                    }
                )
                if not held:
                    held.append(route)
                    first_committed.set()
                    await release_first.wait()
                await route.fulfill(response=response)

            await page.route(re.compile("acceptance_criteria"), delayed_switch)
            await field.fill("first object submitted")
            await page.get_by_role("button", name="确认保存").last.click()
            await asyncio.wait_for(first_committed.wait(), timeout=15)
            # AC1 is being saved; the remaining edit button belongs to AC2.
            await page.get_by_label("编辑验收标准").first.click()
            await page.wait_for_timeout(350)
            field2 = page.locator("input").nth(0)
            await field2.fill("second object draft")
            await page.wait_for_timeout(300)
            release_first.set()
            await page.wait_for_timeout(2400)
            editor_after = await page.get_by_role("button", name="确认保存").count()
            evidence["cases"]["what_object_switch_during_save"] = {
                "editor_after": editor_after,
                "current_input": await page.locator("input").nth(0).input_value(),
                "ac1": (await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac1_id"])),
                "ac2": (await snapshot(fx["project_ref"], fx["branch_ref"], fx["ac2_id"])),
                "put_records": list(records),
            }
            await page.screenshot(path=str(OUT / "what-object-switch-during-save.png"), full_page=True)
            await page.unroute(re.compile("acceptance_criteria"), delayed_switch)
            await page.close()
            await browser.close()
    finally:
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
    asyncio.run(main())
