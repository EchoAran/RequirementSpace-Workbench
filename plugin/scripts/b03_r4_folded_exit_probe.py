"""B03 R4 browser probe: folded AC editors retain drafts and stay protected during close/branch changes."""

from __future__ import annotations

import json
import os
import re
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
OUT = WORKSPACE / "plugin" / "verification" / "b03_r4" / "folded_exit"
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
    base = "http://127.0.0.1:18548"
    web = "http://127.0.0.1:13548"
    db_path = OUT / f"b03_r4_folded_exit_{secrets.token_hex(4)}.db"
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
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "18548", "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    frontend = subprocess.Popen(
        ["node", str(WORKSPACE / "plugin" / "scripts" / "b03_r4_folded_exit_vite.mjs")],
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
            email = f"b03-r4-folded-{secrets.token_hex(4)}@example.test"
            password = "b03-r4-password"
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
                if response.request.method in ("POST", "PUT") and "acceptance_criteria" in response.url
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
                project = api.post("/api/blank_projects", json={"name": f"B03 R4 Folded {secrets.token_hex(3)}", "initial_intent": "folded AC draft guard"}).json()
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

            def modal():
                return page.locator("div.fixed.inset-0").filter(has_text="场景与验收标准")

            def dialog():
                return page.get_by_role("dialog", name="丢弃未保存的编辑？")

            def open_edit(project_ref: str, branch_ref: str) -> None:
                open_what(project_ref, branch_ref)
                open_modal()
                page.get_by_label("编辑验收标准").nth(1).click()
                page.wait_for_timeout(300)

            def fill_draft(value: str) -> None:
                page.locator("input").nth(0).fill(value)
                page.wait_for_timeout(280)

            def fold(label: str) -> None:
                page.get_by_role("button", name="折叠" + label, exact=True).first.click()
                page.wait_for_timeout(450)

            def unfold(label: str) -> None:
                page.get_by_role("button", name="展开" + label, exact=True).first.click()
                page.wait_for_timeout(450)

            def close_bottom() -> None:
                page.get_by_role("button", name="确定并关闭").last.click()

            def close_top() -> None:
                page.get_by_role("button", name="关闭场景与验收标准").click()

            def trigger_url_branch(project_ref: str, target_ref: str) -> None:
                page.evaluate(
                    """({url}) => { window.history.pushState({}, '', url); window.dispatchEvent(new PopStateEvent('popstate')); }""",
                    {"url": f"{web}/projects/{project_ref}/what?branch={target_ref}"},
                )
                page.wait_for_timeout(500)

            def cancel_dialog() -> None:
                dialog().wait_for(timeout=5000)
                dialog().get_by_role("button", name="取消").click()
                page.wait_for_timeout(450)

            def confirm_ac_dialog() -> None:
                dialog().wait_for(timeout=5000)
                dialog().get_by_role("button", name="放弃并继续").click()
                page.wait_for_timeout(600)

            def dialog_snapshot() -> dict:
                return {"title": dialog().get_attribute("aria-label"), "buttons": dialog().get_by_role("button").all_inner_texts()}

            def external_update(fx: dict, content: str, revision: int) -> None:
                target = find_ac(fx["project_ref"], fx["branch_ref"], fx["ac2_id"])
                response = api.put(
                    f"/api/projects/{fx['project_ref']}/scenarios/{fx['scenario_id']}/acceptance_criteria/{fx['ac2_id']}",
                    params={"branch": fx["branch_ref"]},
                    json={"content": content, "last_seen_updated_at": target.get("updatedAt")},
                    headers={"X-Model-Revision": str(revision)},
                )
                assert response.status_code == 200, response.text
                page.wait_for_timeout(2600)

            # Folded existing-AC draft: both close buttons stay guarded; cancel keeps it, discard closes without PUT.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_edit(pid, branch)
            fill_draft("folded edit close draft")
            fold("验收标准")
            folded = probe()
            page.screenshot(path=str(OUT / "folded-edit.png"), full_page=True)
            wire.clear()
            close_bottom()
            dialog().wait_for(timeout=5000)
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            unfold("验收标准")
            after_unfold = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            fold("验收标准")
            close_bottom()
            confirm_ac_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["edit_fold_close"] = {
                "folded": folded, "prompt": prompt, "after_cancel": after_cancel,
                "after_unfold": after_unfold, "after_discard": after_discard,
            }

            # Folded existing-AC draft: branch switch is blocked, cancel preserves; discard switches without PUT.
            fx = fixture(with_branch=True); pid, branch, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_edit(pid, branch)
            fill_draft("folded edit branch draft")
            fold("验收标准")
            folded = probe()
            wire.clear()
            trigger_url_branch(pid, branch_b)
            dialog().wait_for(timeout=5000)
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            unfold("验收标准")
            after_unfold = probe()
            fold("验收标准")
            trigger_url_branch(pid, branch_b)
            dialog().wait_for(timeout=5000)
            dialog().get_by_role("button", name="放弃并切换").click()
            page.wait_for_timeout(1400)
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire), "b_revision": hydrate(pid, branch_b).get("modelRevision")}
            evidence["cases"]["edit_fold_branch"] = {
                "folded": folded, "prompt": prompt, "after_cancel": after_cancel,
                "after_unfold": after_unfold, "after_discard": after_discard,
            }

            # Folded add form: close is guarded; cancel keeps all fields, explicit discard closes with no POST/PUT.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_what(pid, branch)
            open_modal()
            page.get_by_label("手动新增 AC 项").first.click()
            page.wait_for_timeout(350)
            fill_draft("folded add draft")
            fold("验收标准")
            folded = probe()
            wire.clear()
            close_top()
            dialog().wait_for(timeout=5000)
            prompt = dialog_snapshot()
            cancel_dialog()
            after_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            unfold("验收标准")
            after_unfold = probe()
            fold("验收标准")
            close_bottom()
            confirm_ac_dialog()
            after_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            evidence["cases"]["add_fold_close"] = {
                "folded": folded, "prompt": prompt, "after_cancel": after_cancel,
                "after_unfold": after_unfold, "after_discard": after_discard,
            }

            # Add success with a delayed real POST: new input typed while waiting must remain after release.
            fx = fixture(); pid, branch, ac2 = fx["project_ref"], fx["branch_ref"], fx["ac2_id"]
            open_what(pid, branch)
            open_modal()
            page.get_by_label("手动新增 AC 项").first.click()
            page.wait_for_timeout(350)
            fill_draft("first add submitted")
            initial = snap(pid, branch, ac2)
            wire.clear()
            held = []

            def hold_post(route):
                if route.request.method == "POST" and "acceptance_criteria" in route.request.url and not held:
                    held.append((route, route.fetch()))
                else:
                    route.continue_()

            page.route(re.compile("acceptance_criteria"), hold_post)
            page.get_by_role("button", name="确认保存").last.click()
            for _ in range(60):
                page.wait_for_timeout(130)
                if held:
                    break
            assert held
            committed = snap(pid, branch, ac2)
            fill_draft("second add pending")
            held[0][0].fulfill(response=held[0][1])
            page.wait_for_timeout(1900)
            page.unroute(re.compile("acceptance_criteria"), hold_post)
            evidence["cases"]["add_success_wait_new_input"] = {
                "initial": initial, "committed": committed, "after_release": probe(),
                "end": snap(pid, branch, ac2), "wire": list(wire),
            }

            # Folded scenario: close and URL branch change are guarded; cancel + expand restores the full draft.
            fx = fixture(with_branch=True); pid, branch, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_edit(pid, branch)
            fill_draft("folded scenario draft")
            fold("场景")
            folded = probe()
            wire.clear()
            close_bottom()
            dialog().wait_for(timeout=5000)
            prompt_close = dialog_snapshot()
            cancel_dialog()
            after_close_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            trigger_url_branch(pid, branch_b)
            dialog().wait_for(timeout=5000)
            prompt_branch = dialog_snapshot()
            cancel_dialog()
            after_branch_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire)}
            unfold("场景")
            after_unfold = probe()
            evidence["cases"]["fold_scenario_close_branch"] = {
                "folded": folded, "prompt_close": prompt_close, "after_close_cancel": after_close_cancel,
                "prompt_branch": prompt_branch, "after_branch_cancel": after_branch_cancel, "after_unfold": after_unfold,
            }

            # Folded 409 draft: error/draft/original revision retained through fold; close and branch switch stay guarded.
            fx = fixture(with_branch=True); pid, branch, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_edit(pid, branch)
            fill_draft("folded conflict draft")
            wire.clear()
            external_update(fx, "Given an external buyer, When they pay, Then external wins", 9)
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1300)
            post_409 = probe()
            fold("验收标准")
            folded = probe()
            page.screenshot(path=str(OUT / "folded-conflict.png"), full_page=True)
            close_top()
            dialog().wait_for(timeout=5000)
            prompt_close = dialog_snapshot()
            cancel_dialog()
            after_close_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            trigger_url_branch(pid, branch_b)
            dialog().wait_for(timeout=5000)
            prompt_branch = dialog_snapshot()
            cancel_dialog()
            after_branch_cancel = {"probe": probe(), "snap": snap(pid, branch, ac2)}
            unfold("验收标准")
            after_unfold = probe()
            evidence["cases"]["folded_409_close_branch"] = {
                "post_409": post_409, "folded": folded, "prompt_close": prompt_close,
                "after_close_cancel": after_close_cancel, "prompt_branch": prompt_branch,
                "after_branch_cancel": after_branch_cancel, "after_unfold": after_unfold, "wire": list(wire),
            }

            # Folded What discard must not clear a simultaneous right-panel draft owner.
            fx = fixture(with_branch=True); pid, branch, branch_b, ac2 = fx["project_ref"], fx["branch_ref"], fx["branch_b_ref"], fx["ac2_id"]
            open_what(pid, branch)
            open_modal()
            modal().get_by_text("验收标准", exact=False).last.click()
            page.wait_for_timeout(250)
            close_bottom()
            page.wait_for_timeout(300)
            page.get_by_role("button", name="原生 Gherkin 文本").click()
            page.wait_for_timeout(250)
            right_field = page.get_by_label("交付验收标准具体内容")
            right_field.fill("right draft stays folded-safe")
            open_modal()
            page.get_by_label("编辑验收标准").nth(1).click()
            page.wait_for_timeout(300)
            fill_draft("folded what draft")
            fold("验收标准")
            before = probe()
            wire.clear()
            close_bottom()
            dialog().wait_for(timeout=5000)
            confirm_ac_dialog()
            after_what_discard = {"probe": probe(), "snap": snap(pid, branch, ac2), "wire": list(wire), "right_value": right_field.input_value()}
            page.get_by_test_id("branch-selector-button").click()
            page.wait_for_timeout(150)
            page.get_by_role("option", name="review-b", exact=True).click()
            dialog().wait_for(timeout=5000)
            branch_prompt = dialog_snapshot()
            dialog().get_by_role("button", name="取消").click()
            page.wait_for_timeout(400)
            after_branch_cancel = {"probe": probe(), "right_value": right_field.input_value()}
            page.screenshot(path=str(OUT / "folded-both-editors.png"), full_page=True)
            evidence["cases"]["folded_both_editors"] = {
                "before": before, "after_what_discard": after_what_discard,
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
