"""B03 R2 browser probe: unsaved AC drafts vs branch switching (What + right panel)."""

from __future__ import annotations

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
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("B03_R2_PROBE_OUT") or (WORKSPACE / "plugin" / "verification" / "b03_r2" / "branch"))
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"
TABLES = (
    "branch_workspaces", "scenario_acceptance_criteria", "scenarios", "actors", "features",
    "requirement_commits", "audit_logs", "activity_events", "operation_receipts",
)
AC2_ORIGINAL = "Given a reservation, When pickup succeeds, Then the reservation is completed"


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    base = "http://127.0.0.1:8000"
    web = "http://127.0.0.1:3000"
    db_path = OUT / f"b03_r2_branch_{secrets.token_hex(4)}.db"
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
        with httpx.Client(base_url=base, trust_env=False, timeout=60.0) as api, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            page = browser.new_page(viewport={"width": 1440, "height": 1400})
            email = f"b03-r2-branch-{secrets.token_hex(4)}@example.test"
            password = "b03-r2-password"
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

            def hydrate(project_ref: str, branch_ref: str) -> dict:
                return api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()

            def find_ac(project_ref: str, branch_ref: str, criterion_id: int) -> dict:
                for feature in (hydrate(project_ref, branch_ref).get("projectDetail") or {}).get("features") or []:
                    for scenario in feature.get("scenarios") or []:
                        for criterion in scenario.get("acceptanceCriteria") or []:
                            if criterion.get("criterionId") == criterion_id:
                                return criterion
                return {}

            def counts() -> dict[str, int]:
                connection = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    return {table: int(connection.execute(f"select count(*) from {table}").fetchone()[0]) for table in TABLES}
                finally:
                    connection.close()

            def fixture() -> dict:
                project = api.post("/api/blank_projects", json={"name": f"B03 R2 Branch {secrets.token_hex(3)}", "initial_intent": "draft branch guard"}).json()
                project_ref = project["projectId"]
                branch_ref = project["editableBranchId"]

                def rev() -> int:
                    return int(hydrate(project_ref, branch_ref)["modelRevision"])

                def post(path: str, payload: dict):
                    response = api.post(
                        f"/api/projects/{project_ref}{path}", params={"branch": branch_ref}, json=payload,
                        headers={"X-Model-Revision": str(rev())},
                    )
                    assert response.status_code == 200, response.text
                    return response.json()

                actor = post("/actors", {"name": "学生", "description": "AC actor"})
                feature = post("/features", {"name": "预约自提", "description": "AC feature"})
                scenario = post("/scenarios", {"feature_id": feature["feature_id"], "actor_id": actor["actor_id"], "name": "预约成功", "content": "学生预约成功"})
                ac1 = post(f"/scenarios/{scenario['scenario_id']}/acceptance_criteria", {"content": "Given a reservation, When 24 hours elapse without pickup, Then the reservation is released"})
                ac2 = post(f"/scenarios/{scenario['scenario_id']}/acceptance_criteria", {"content": AC2_ORIGINAL})
                while rev() < 9:
                    post("/actors", {"name": f"填充参与者 {secrets.token_hex(2)}", "description": "revision filler"})
                branch_b = api.post(
                    f"/api/projects/{project_ref}/branches",
                    json={"name": "review-b", "source_branch_public_id": branch_ref},
                )
                assert branch_b.status_code == 201, branch_b.text
                branch_b_ref = branch_b.json()["public_id"]
                return {
                    "project_ref": project_ref, "branch_ref": branch_ref, "branch_b_ref": branch_b_ref,
                    "scenario_id": scenario["scenario_id"], "ac1_id": ac1["criterion_id"], "ac2_id": ac2["criterion_id"],
                }

            def choice_ok(project_ref: str, branch_ref: str, ac_id: int) -> dict:
                return {"revision": hydrate(project_ref, branch_ref)["modelRevision"], "ac": find_ac(project_ref, branch_ref, ac_id).get("criterionContent"), "counts": counts()}

            def open_what(project_ref: str, branch_ref: str) -> None:
                page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
                page.wait_for_timeout(1400)
                page.get_by_role("button", name="场景与验收标准", exact=True).first.wait_for(timeout=8000)

            def open_modal() -> None:
                page.get_by_role("button", name="场景与验收标准", exact=True).first.click()
                page.wait_for_timeout(600)

            def modal():
                return page.locator("div.fixed.inset-0").filter(has_text="场景与验收标准")

            def close_modal() -> None:
                page.locator("div.fixed.inset-0 > div > div").first.locator("button").last.click()
                page.wait_for_timeout(250)

            def open_right_ac2(project_ref: str, branch_ref: str) -> None:
                open_what(project_ref, branch_ref)
                open_modal()
                modal().get_by_text("验收标准", exact=False).last.click()
                page.wait_for_timeout(300)
                close_modal()
                page.get_by_role("button", name="原生 Gherkin 文本").click()
                page.wait_for_timeout(300)

            def choose_branch(name: str) -> None:
                page.get_by_test_id("branch-selector-button").click()
                page.wait_for_timeout(150)
                page.get_by_role("option", name=name, exact=True).click()

            def dialog():
                return page.get_by_role("dialog", name="丢弃未保存的编辑？")

            def dialog_visible() -> bool:
                return dialog().count() > 0

            def url_branch(project_ref: str, branch_ref: str) -> str:
                return f"{web}/projects/{project_ref}/what?branch={branch_ref}"

            def trigger_branch_switch(project_ref: str, branch_ref: str, target_ref: str) -> None:
                page.evaluate(
                    """({url}) => { window.history.pushState({}, '', url); window.dispatchEvent(new PopStateEvent('popstate')); }""",
                    {"url": url_branch(project_ref, target_ref)},
                )

            def snap(project_ref: str, branch_ref: str, ac_id: int) -> dict:
                body = hydrate(project_ref, branch_ref)
                return {
                    "revision": body.get("modelRevision"),
                    "activityCursor": body.get("activityCursor"),
                    "head": body.get("headCommitPublicId"),
                    "ac": find_ac(project_ref, branch_ref, ac_id).get("criterionContent"),
                    "counts": counts(),
                }

            def inspect():
                return page.evaluate(
                    """async()=>{const {useWorkspaceStore}=await import('/src/store/useWorkspaceStore.ts');let st=useWorkspaceStore.getState();return {branch:st.branchRef,revision:st.modelRevision,basis:st.lastWriteBasis,selected:st.selectedObject?.criterionId,alert:st.error,dirty:st.editDirty,dirtyEditors:st.dirtyEditors,pending:st.pendingBranchRef,session:st.sessionVersion}}"""
                )

            # Right panel: cancel preserves draft/time/revision; save after cancel uses opening basis; switch after save has no prompt.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_right_ac2(project_ref, branch_ref)
            raw = page.get_by_label("交付验收标准具体内容")
            draft = "Given a branch A draft, When saved, Then only A changes"
            raw.fill(draft)
            before = snap(project_ref, branch_ref, ac2)
            cancel_before = find_ac(project_ref, branch_ref, ac2).get("updatedAt")
            wire.clear()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            dialog_title = dialog().get_attribute("aria-label")
            page.screenshot(path=str(OUT / "right-branch-confirm.png"), full_page=True)
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "right-branch-cancel-draft.png"), full_page=True)
            after_cancel = {
                "url": page.url, "branch_selector_prompted": dialog_title,
                "draft": page.get_by_label("交付验收标准具体内容").input_value(),
                "snapshot": snap(project_ref, branch_ref, ac2),
                "same_updated_at": find_ac(project_ref, branch_ref, ac2).get("updatedAt") == cancel_before,
                "wire": list(wire),
            }
            page.get_by_role("button", name="保存更改").click()
            page.wait_for_timeout(1400)
            after_cancel_save = {"wire": list(wire), "snapshot": snap(project_ref, branch_ref, ac2)}
            choose_branch("review-b")
            page.wait_for_timeout(1000)
            after_switch = {"url": page.url, "dialog_visible": dialog_visible()}
            evidence["cases"]["right_cancel_save_switch"] = {
                "before": before, "cancel": after_cancel, "save": after_cancel_save, "switch": after_switch,
            }

            # Right panel: explicit discard switches, sends no PUT, leaves A untouched; returning A shows original.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_right_ac2(project_ref, branch_ref)
            page.get_by_label("交付验收标准具体内容").fill("Given a discard draft, When saved, Then not sent")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            dialog().get_by_role("button", name="放弃并切换").click()
            page.wait_for_timeout(1400)
            after_discard = {"url": page.url, "snapshot": snap(project_ref, branch_ref, ac2), "wire": list(wire), "b_revision": hydrate(project_ref, branch_b).get("modelRevision")}
            page.goto(url_branch(project_ref, branch_ref))
            page.wait_for_timeout(1300)
            open_modal()
            modal().get_by_text("验收标准", exact=False).last.click()
            page.wait_for_timeout(300)
            close_modal()
            page.get_by_role("button", name="原生 Gherkin 文本").click()
            page.wait_for_timeout(300)
            reopen_value = page.get_by_label("交付验收标准具体内容").input_value()
            evidence["cases"]["right_discard"] = {"before": before, "after_discard": after_discard, "reopen_value": reopen_value}

            # Right panel: 409 then branch switch remains protected.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_right_ac2(project_ref, branch_ref)
            page.get_by_label("交付验收标准具体内容").fill("Given a conflicting draft, When saved, Then conflict")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            current = hydrate(project_ref, branch_ref)
            target_ac = find_ac(project_ref, branch_ref, ac2)
            external = api.put(
                f"/api/projects/{project_ref}/scenarios/{fx['scenario_id']}/acceptance_criteria/{ac2}",
                params={"branch": branch_ref},
                json={"content": "Given an external buyer, When they pay, Then external wins", "last_seen_updated_at": target_ac.get("updatedAt")},
                headers={"X-Model-Revision": str(current["modelRevision"])},
            )
            assert external.status_code == 200, external.text
            page.wait_for_timeout(2600)
            page.get_by_role("button", name="保存更改").click()
            page.wait_for_timeout(1300)
            after_409 = snap(project_ref, branch_ref, ac2)
            conflict_draft = page.get_by_label("交付验收标准具体内容").input_value()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            dialog_title = dialog().get_attribute("aria-label")
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(400)
            evidence["cases"]["right_conflict_protected"] = {
                "before": before, "after_409": after_409, "wire": list(wire),
                "draft_after_409": conflict_draft, "dialog": dialog_title,
                "after_cancel_url": page.url,
            }

            # Right panel: branch switch while the first successful response is held; old response must not pollute B.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_right_ac2(project_ref, branch_ref)
            page.get_by_label("交付验收标准具体内容").fill("Given a switch during save, When released, Then only A changes")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            held = []

            def pause_save(route):
                if route.request.method == "PUT" and "acceptance_criteria" in route.request.url and not held:
                    held.append((route, route.fetch()))
                else:
                    route.continue_()

            page.route(re.compile("acceptance_criteria"), pause_save)
            page.get_by_role("button", name="保存更改").click()
            for _ in range(60):
                page.wait_for_timeout(130)
                if held:
                    break
            assert held
            committed = snap(project_ref, branch_ref, ac2)
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            dialog_title = dialog().get_attribute("aria-label")
            dialog().get_by_role("button", name="放弃并切换").click()
            page.wait_for_timeout(1500)
            held[0][0].fulfill(response=held[0][1])
            page.wait_for_timeout(1600)
            page.unroute(re.compile("acceptance_criteria"), pause_save)
            evidence["cases"]["right_branch_switch_during_save"] = {
                "before": before, "committed": committed, "dialog": dialog_title,
                "url": page.url, "wire": list(wire),
                "a_after_release": snap(project_ref, branch_ref, ac2),
                "b_revision": hydrate(project_ref, branch_b).get("modelRevision"),
            }

            # Right panel: structured visual Gherkin editing also registers real unsaved state.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(project_ref, branch_ref)
            open_modal()
            modal().get_by_text("验收标准", exact=False).last.click()
            page.wait_for_timeout(300)
            close_modal()
            visual_field = page.locator("input").nth(0)
            visual_field.fill("structured draft")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            structured_dialog = dialog().get_attribute("aria-label")
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(500)
            evidence["cases"]["right_structured_dirty"] = {
                "before": before, "dialog": structured_dialog,
                "draft_after_cancel": page.locator("input").nth(0).input_value(),
                "after_cancel": snap(project_ref, branch_ref, ac2), "wire": list(wire),
            }

            # What: cancel via URL branch change, preserve draft, save with opening basis, then switch without prompt.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(project_ref, branch_ref)
            open_modal()
            page.get_by_label("编辑验收标准").last.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("first What draft")
            what_ui_before = inspect()
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            trigger_branch_switch(project_ref, branch_ref, branch_b)
            page.wait_for_timeout(500)
            what_ui_triggered = inspect()
            dialog().wait_for(timeout=5000)
            dialog_title = dialog().get_attribute("aria-label")
            page.screenshot(path=str(OUT / "what-branch-confirm.png"), full_page=True)
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(700)
            page.screenshot(path=str(OUT / "what-branch-cancel-draft.png"), full_page=True)
            after_cancel = {
                "url": page.url, "dialog": dialog_title,
                "draft": page.locator("input").nth(0).input_value(),
                "snapshot": snap(project_ref, branch_ref, ac2), "wire": list(wire),
            }
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1500)
            after_save = {"wire": list(wire), "snapshot": snap(project_ref, branch_ref, ac2)}
            close_modal()
            choose_branch("review-b")
            page.wait_for_timeout(1000)
            after_switch = {"url": page.url, "dialog_visible": dialog_visible()}
            evidence["cases"]["what_cancel_save_switch"] = {
                "before": before, "ui_before_trigger": what_ui_before, "ui_after_trigger": what_ui_triggered,
                "cancel": after_cancel, "save": after_save, "switch": after_switch,
            }

            # What: explicit discard keeps A DB unchanged and sends no PUT.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(project_ref, branch_ref)
            open_modal()
            page.get_by_label("编辑验收标准").last.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("discard What draft")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            trigger_branch_switch(project_ref, branch_ref, branch_b)
            dialog().wait_for(timeout=5000)
            dialog().get_by_role("button", name="放弃并切换").click()
            page.wait_for_timeout(1500)
            after_discard = {"url": page.url, "snapshot": snap(project_ref, branch_ref, ac2), "wire": list(wire), "b_revision": hydrate(project_ref, branch_b).get("modelRevision")}
            page.goto(url_branch(project_ref, branch_ref))
            page.wait_for_timeout(1300)
            open_modal()
            modal_text = modal().inner_text()
            close_modal()
            evidence["cases"]["what_discard"] = {"before": before, "after_discard": after_discard, "reopen_shows_original": AC2_ORIGINAL.split(", ")[0].split(" ")[-1] in modal_text or "pickup succeeds" in modal_text}

            # What: 409 then URL branch switch is protected.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(project_ref, branch_ref)
            open_modal()
            page.get_by_label("编辑验收标准").last.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("conflict What draft")
            before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            target_ac = find_ac(project_ref, branch_ref, ac2)
            external = api.put(
                f"/api/projects/{project_ref}/scenarios/{fx['scenario_id']}/acceptance_criteria/{ac2}",
                params={"branch": branch_ref},
                json={"content": "Given an external buyer, When they pay, Then external wins", "last_seen_updated_at": target_ac.get("updatedAt")},
                headers={"X-Model-Revision": str(hydrate(project_ref, branch_ref)["modelRevision"])},
            )
            assert external.status_code == 200, external.text
            page.wait_for_timeout(2600)
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1400)
            after_409 = snap(project_ref, branch_ref, ac2)
            conflict_draft = page.locator("input").nth(0).input_value()
            trigger_branch_switch(project_ref, branch_ref, branch_b)
            dialog().wait_for(timeout=5000)
            dialog_title = dialog().get_attribute("aria-label")
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(500)
            evidence["cases"]["what_conflict_protected"] = {
                "before": before, "after_409": after_409, "wire": list(wire),
                "draft_after_409": conflict_draft, "dialog": dialog_title, "after_cancel_url": page.url,
            }

            # Both editors: right draft remains protected after What editor is closed and after What save succeeds.
            fx = fixture()
            project_ref, branch_ref, branch_b, ac2, ac1, scenario_id = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"], fx["ac1_id"], fx["scenario_id"]
            open_right_ac2(project_ref, branch_ref)
            page.get_by_label("交付验收标准具体内容").fill("right draft survives both")
            right_before = snap(project_ref, branch_ref, ac2)
            wire.clear()
            open_modal()
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("what draft to close")
            modal().get_by_role("button", name="取消").first.click()
            dialog().wait_for(timeout=5000)
            dialog().get_by_role("button", name="放弃并继续").click()
            page.wait_for_timeout(400)
            close_modal()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            page.screenshot(path=str(OUT / "both-editors-right-draft-prompt.png"), full_page=True)
            after_what_close = {"dialog": dialog().get_attribute("aria-label"), "raw": page.get_by_label("交付验收标准具体内容").input_value()}
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(400)
            open_modal()
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("what saved while right draft")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1400)
            close_modal()
            choose_branch("review-b")
            dialog().wait_for(timeout=5000)
            after_what_save = {"dialog": dialog().get_attribute("aria-label"), "raw": page.get_by_label("交付验收标准具体内容").input_value()}
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(400)
            evidence["cases"]["both_editors"] = {
                "right_before": right_before, "after_what_close": after_what_close,
                "after_what_save": after_what_save, "wire": list(wire),
                "ac1": find_ac(project_ref, branch_ref, ac1).get("criterionContent"),
                "ac2": find_ac(project_ref, branch_ref, ac2).get("criterionContent"),
            }

            browser.close()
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
    main()
