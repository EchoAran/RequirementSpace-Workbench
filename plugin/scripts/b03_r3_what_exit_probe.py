"""B03 R3 browser probe: What AC inline editor exit guards and draft preservation."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03_r3" / "what_exit"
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
    db_path = OUT / f"b03_r3_what_exit_{secrets.token_hex(4)}.db"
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
            page.set_default_timeout(10000)
            email = f"b03-r3-exit-{secrets.token_hex(4)}@example.test"
            password = "b03-r3-password"
            page.goto(f"{web}/register")
            page.get_by_role("button", name="完成注册并登录").wait_for(timeout=15000)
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
                        "content": (response.request.post_data_json or {}).get("content"),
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

            def snap(project_ref: str, branch_ref: str, ac_id: int) -> dict:
                body = hydrate(project_ref, branch_ref)
                ac = find_ac(project_ref, branch_ref, ac_id)
                return {
                    "revision": body.get("modelRevision"),
                    "activityCursor": body.get("activityCursor"),
                    "head": body.get("headCommitPublicId"),
                    "ac": ac.get("criterionContent"),
                    "updatedAt": ac.get("updatedAt"),
                    "counts": counts(),
                }

            def fixture(with_branch: bool = False) -> dict:
                project = api.post("/api/blank_projects", json={"name": f"B03 R3 Exit {secrets.token_hex(3)}", "initial_intent": "AC exit draft guard"}).json()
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
                branch_b_ref = None
                if with_branch:
                    response = api.post(
                        f"/api/projects/{project_ref}/branches",
                        json={"name": "review-b", "source_branch_public_id": branch_ref},
                    )
                    assert response.status_code == 201, response.text
                    branch_b_ref = response.json()["public_id"]
                return {
                    "project_ref": project_ref, "branch_ref": branch_ref, "branch_b_ref": branch_b_ref,
                    "scenario_id": scenario["scenario_id"], "ac1_id": ac1["criterion_id"], "ac2_id": ac2["criterion_id"],
                }

            def inspect() -> dict:
                return page.evaluate(
                    """async()=>{const {useWorkspaceStore}=await import('/src/store/useWorkspaceStore.ts');let st=useWorkspaceStore.getState();return {branch:st.branchRef,revision:st.modelRevision,basis:st.lastWriteBasis,selected:st.selectedObject?.criterionId,alert:st.error,dirty:st.editDirty,dirtyEditors:st.dirtyEditors,pending:st.pendingBranchRef,session:st.sessionVersion}}"""
                )

            def probe() -> dict:
                return {
                    "state": inspect(),
                    "url": page.url,
                    "fields": page.locator("input,textarea").evaluate_all("els=>els.map(e=>e.value)"),
                    "alerts": page.locator("[role=alert]").all_inner_texts(),
                    "dialog_count": page.locator("[role=dialog]").count(),
                    "save_buttons": page.get_by_role("button", name="确认保存").count(),
                }

            def open_what(project_ref: str, branch_ref: str) -> None:
                page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
                page.wait_for_timeout(1400)
                page.get_by_role("button", name="场景与验收标准", exact=True).first.wait_for(timeout=10000)

            def open_modal() -> None:
                page.get_by_role("button", name="场景与验收标准", exact=True).first.click()
                page.wait_for_timeout(550)
                page.get_by_role("dialog", name="丢弃未保存的编辑？").wait_for(state="hidden", timeout=1000)

            def modal():
                return page.locator("div.fixed.inset-0").filter(has_text="场景与验收标准")

            def dialog():
                return page.get_by_role("dialog", name="丢弃未保存的编辑？")

            def dialog_wait() -> None:
                dialog().wait_for(timeout=5000)

            def close_top() -> None:
                page.get_by_role("button", name="关闭场景与验收标准").click()

            def close_bottom() -> None:
                page.get_by_role("button", name="确定并关闭").last.click()

            def edit_buttons():
                return page.get_by_label("编辑验收标准")

            def edit_ac(index: int) -> None:
                edit_buttons().nth(index).click()
                page.wait_for_timeout(300)

            def open_editor(project_ref: str, branch_ref: str, index: int = 1) -> None:
                open_what(project_ref, branch_ref)
                open_modal()
                edit_ac(index)

            def field_value() -> str:
                return page.locator("input").nth(0).input_value()

            def fill_draft(value: str) -> None:
                page.locator("input").nth(0).fill(value)
                page.wait_for_timeout(280)

            def external_update(fx: dict, ac_id: int, content: str, revision: int) -> None:
                target = find_ac(fx["project_ref"], fx["branch_ref"], ac_id)
                response = api.put(
                    f"/api/projects/{fx['project_ref']}/scenarios/{fx['scenario_id']}/acceptance_criteria/{ac_id}",
                    params={"branch": fx["branch_ref"]},
                    json={"content": content, "last_seen_updated_at": target.get("updatedAt")},
                    headers={"X-Model-Revision": str(revision)},
                )
                assert response.status_code == 200, response.text
                page.wait_for_timeout(2600)

            def cancel_dialog() -> None:
                dialog_wait()
                dialog().get_by_role("button", name="取消").click()
                page.wait_for_timeout(450)

            def confirm_dialog() -> None:
                dialog_wait()
                dialog().get_by_role("button", name="放弃并继续").click()
                page.wait_for_timeout(600)

            def dialog_snapshot() -> dict:
                return {
                    "title": dialog().get_attribute("aria-label"),
                    "buttons": dialog().get_by_role("button").all_inner_texts(),
                    "text": dialog().inner_text(),
                }

            def save_current() -> None:
                page.get_by_role("button", name="确认保存").last.click()
                page.wait_for_timeout(1400)

            # 1/5: top-right close cancel preserves draft, then explicit save uses the original basis; normal saved close has no false prompt.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("top close preserved draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            close_top()
            dialog_wait()
            prompt = dialog_snapshot()
            page.screenshot(path=str(OUT / "top-close-confirm.png"), full_page=True)
            cancel_dialog()
            page.screenshot(path=str(OUT / "top-close-cancel.png"), full_page=True)
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            save_current()
            after_save = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_bottom()
            page.wait_for_timeout(500)
            after_close = {"probe": probe(), "dialog_count": page.locator("[role=dialog]").count(), "url": page.url}
            evidence["cases"]["top_close_cancel_save"] = {
                "before": before, "prompt": prompt, "after_cancel": after_cancel,
                "after_save": after_save, "after_close": after_close,
            }

            # 1/6: top-right close with explicit discard sends no PUT and reopens to the original content.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("top close discard draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            close_top()
            dialog_wait()
            prompt = dialog_snapshot()
            confirm_dialog()
            after = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            open_modal()
            reopened = {"probe": probe(), "modal_text": modal().inner_text()}
            evidence["cases"]["top_close_discard"] = {
                "before": before, "prompt": prompt, "after": after, "reopened": reopened,
            }

            # 2/5: bottom close cancel preserves input and original basis; explicit save is still 9 -> 200 -> 10.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("bottom close preserved draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            close_bottom()
            dialog_wait()
            prompt = dialog_snapshot()
            page.screenshot(path=str(OUT / "bottom-close-confirm.png"), full_page=True)
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            save_current()
            after_save = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["bottom_close_cancel_save"] = {
                "before": before, "prompt": prompt, "after_cancel": after_cancel, "after_save": after_save,
            }

            # 2/6: bottom close explicit discard leaves the database untouched and reopens the original content.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("bottom close discard draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            close_bottom()
            dialog_wait()
            prompt = dialog_snapshot()
            confirm_dialog()
            after = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            open_modal()
            reopened = {"probe": probe(), "modal_text": modal().inner_text()}
            evidence["cases"]["bottom_close_discard"] = {
                "before": before, "prompt": prompt, "after": after, "reopened": reopened,
            }

            # 3: switch from AC2 to AC1 with a draft: cancel keeps AC2, discard switches cleanly without PUT.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("switch AC2 draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            edit_buttons().first.click()
            dialog_wait()
            prompt = dialog_snapshot()
            page.screenshot(path=str(OUT / "switch-ac-confirm.png"), full_page=True)
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            edit_buttons().first.click()
            dialog_wait()
            confirm_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            page.screenshot(path=str(OUT / "switch-ac-after-discard.png"), full_page=True)
            evidence["cases"]["switch_ac"] = {
                "before": before, "prompt": prompt, "after_cancel": after_cancel, "after_discard": after_discard,
            }

            # Local editor cancel is also an explicit exit: cancel preserves, confirmation discards without PUT.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("local cancel draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            modal().get_by_role("button", name="取消").first.click()
            dialog_wait()
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            modal().get_by_role("button", name="取消").first.click()
            dialog_wait()
            confirm_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["local_cancel"] = {
                "before": before, "prompt": prompt, "after_cancel": after_cancel, "after_discard": after_discard,
            }

            # Add AC <-> edit existing AC: both directions share the same discard guard; dirty owner switches exactly.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_what(pid, branch)
            open_modal()
            page.get_by_label("手动新增 AC 项").first.click()
            page.wait_for_timeout(350)
            fill_draft("unsaved new AC draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            edit_buttons().first.click()
            dialog_wait()
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            edit_buttons().first.click()
            dialog_wait()
            confirm_dialog()
            after_edit = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            fill_draft("unsaved edit AC draft")
            page.get_by_label("手动新增 AC 项").first.click()
            dialog_wait()
            confirm_dialog()
            after_add = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["add_edit_switch"] = {
                "before": before, "prompt": prompt, "after_cancel": after_cancel,
                "after_discard_to_edit": after_edit, "after_discard_to_add": after_add,
            }

            # 8: normal successful save closes the editor; closing the modal then has no false prompt.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("normal saved draft")
            wire.clear()
            save_current()
            after_save = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_bottom()
            page.wait_for_timeout(500)
            after_close = {"probe": probe(), "dialog_count": page.locator("[role=dialog]").count(), "url": page.url}
            evidence["cases"]["normal_save_close"] = {"after_save": after_save, "after_close": after_close}

            # 4/7: real 409 then top close: cancel keeps draft/error/original revision; another explicit save still sends revision 9.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("conflict top draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            external_update(fx, ac2, "Given an external buyer, When they pay, Then external wins", 9)
            external_snap = snap(pid, branch, ac2)
            save_current()
            after_409 = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_top()
            dialog_wait()
            prompt = dialog_snapshot()
            page.screenshot(path=str(OUT / "conflict-top-confirm.png"), full_page=True)
            cancel_dialog()
            page.screenshot(path=str(OUT / "conflict-top-cancel.png"), full_page=True)
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            save_current()
            after_second_save = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_top()
            dialog_wait()
            confirm_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            open_modal()
            reopened = {"probe": probe(), "modal_text": modal().inner_text()}
            evidence["cases"]["conflict_top_close"] = {
                "before": before, "external": external_snap, "after_409": after_409,
                "prompt": prompt, "after_cancel": after_cancel, "after_second_save": after_second_save,
                "after_discard": after_discard, "reopened": reopened,
            }

            # 4: real 409 then bottom close: cancel preserves conflict draft; discard leaves external DB unchanged.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("conflict bottom draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            external_update(fx, ac2, "Given an external buyer, When they pay, Then external wins", 9)
            external_snap = snap(pid, branch, ac2)
            save_current()
            after_409 = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_bottom()
            dialog_wait()
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            close_bottom()
            dialog_wait()
            confirm_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["conflict_bottom_close"] = {
                "before": before, "external": external_snap, "after_409": after_409,
                "prompt": prompt, "after_cancel": after_cancel, "after_discard": after_discard,
            }

            # 4: real 409 then switch AC2 -> AC1: cancel preserves; discard switches to AC1 and leaves external DB unchanged.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_editor(pid, branch, 1)
            fill_draft("conflict switch draft")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            external_update(fx, ac2, "Given an external buyer, When they pay, Then external wins", 9)
            external_snap = snap(pid, branch, ac2)
            save_current()
            after_409 = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            edit_buttons().first.click()
            dialog_wait()
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            edit_buttons().first.click()
            dialog_wait()
            confirm_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["conflict_switch_ac"] = {
                "before": before, "external": external_snap, "after_409": after_409,
                "prompt": prompt, "after_cancel": after_cancel, "after_discard": after_discard,
            }

            # 10: right-panel draft + What draft; discarding What only clears What owner and right remains branch-protected.
            fx = fixture(with_branch=True); pid, branch, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(pid, branch)
            open_modal()
            modal().get_by_text("验收标准", exact=False).last.click()
            page.wait_for_timeout(250)
            # Close the read-only modal with nothing dirty: should not prompt.
            close_bottom()
            page.wait_for_timeout(300)
            page.get_by_role("button", name="原生 Gherkin 文本").click()
            page.wait_for_timeout(250)
            right_field = page.get_by_label("交付验收标准具体内容")
            right_field.fill("right draft remains protected")
            open_modal()
            edit_ac(1)
            fill_draft("what draft to discard")
            before = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            wire.clear()
            close_top()
            dialog_wait()
            prompt = dialog_snapshot()
            confirm_dialog()
            after_what_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire), "right_value": right_field.input_value()}
            page.get_by_test_id("branch-selector-button").click()
            page.wait_for_timeout(150)
            page.get_by_role("option", name="review-b", exact=True).click()
            dialog_wait()
            branch_prompt = dialog_snapshot()
            page.screenshot(path=str(OUT / "both-editors-branch-prompt.png"), full_page=True)
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(400)
            after_branch_cancel = {"probe": probe(), "url": page.url, "right_value": right_field.input_value(), "wire": list(wire)}
            evidence["cases"]["both_editors_close"] = {
                "before": before, "prompt": prompt, "after_what_discard": after_what_discard,
                "branch_prompt": branch_prompt, "after_branch_cancel": after_branch_cancel,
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
