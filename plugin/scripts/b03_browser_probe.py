"""B03 real browser + shared backend probe for Web/Agent continuity.

Uses a real Playwright Chromium browser against the real Vite frontend and the
real FastAPI backend with a fresh SQLite database. The browser performs the
account/project creation, the Web acceptance-criterion edit, and the dirty-form
check. The Agent-side writes in this first version use the shared HTTP API so
the browser activity stream can be observed; Codex app-server direct writes and
real model orchestration are recorded separately.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

WORKSPACE = Path(__file__).resolve().parents[2]
EVIDENCE = WORKSPACE / "plugin" / "verification" / "b03" / "browser"
FRONTEND = WORKSPACE / "frontend"
BACKEND_PORT = 8000
FRONTEND_PORT = 3000
BASE = f"http://127.0.0.1:{BACKEND_PORT}"
WEB = f"http://127.0.0.1:{FRONTEND_PORT}"
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"


def free_port(port: int) -> bool:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def wait_http(url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        while time.time() < deadline:
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise RuntimeError(f"service did not start: {url}")


def main() -> None:
    if not free_port(BACKEND_PORT) or not free_port(FRONTEND_PORT):
        raise SystemExit("ports 8000 and 3000 must be free")
    if EVIDENCE.exists():
        shutil.rmtree(EVIDENCE)
    EVIDENCE.mkdir(parents=True)
    knowledge_dir = EVIDENCE / "knowledge"
    knowledge_dir.mkdir()
    db_path = EVIDENCE / "b03_browser.db"
    email = f"b03-browser-{secrets.token_hex(4)}@example.test"
    password = "b03-browser-password"
    evidence: dict = {
        "base": BASE,
        "web": WEB,
        "browser": "Playwright Chromium (chromium-1255)",
        "fresh_sqlite": str(db_path.name),
        "steps": {},
        "network": [],
    }
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}",
            "KNOWLEDGE_STORAGE_DIR": str(knowledge_dir),
            "ENV": "development",
            "PUBLIC_BASE_URL": BASE,
            "PUBLIC_WEB_URL": WEB,
            "OAUTH_API_RESOURCE": f"{BASE}/api",
            "OAUTH_MCP_RESOURCE": f"{BASE}/mcp",
            "LLM_CONFIG_ENCRYPTION_KEY": "rK9PjN_wO2v5gVjHqX8zL1_pT5yW3xM8mU7bC4tN2zI=",
            "LLM_LOCALE_VALIDATION_MODE": "enforce",
            "NO_PROXY": "127.0.0.1,localhost",
            "ALLOWED_ORIGINS": WEB,
        }
    )
    backend_log = (EVIDENCE / "backend.log").open("w", encoding="utf-8")
    frontend_log = (EVIDENCE / "frontend.log").open("w", encoding="utf-8")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(BACKEND_PORT), "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    frontend = subprocess.Popen(
        ["node", str(FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", str(FRONTEND_PORT), "--strictPort"],
        cwd=str(FRONTEND), stdout=frontend_log, stderr=subprocess.STDOUT,
    )
    try:
        wait_http(f"{BASE}/api/health")
        wait_http(f"{WEB}/")
        with httpx.Client(base_url=BASE, trust_env=False, timeout=40.0) as api, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("response", lambda response: evidence["network"].append({"url": response.url.replace(WEB, ""), "status": response.status}) if "/api/" in response.url else None)

            # 1. Real UI account creation and blank project creation.
            page.goto(f"{WEB}/register")
            page.wait_for_timeout(800)
            inputs = page.locator("input")
            inputs.nth(0).fill(email)
            inputs.nth(1).fill(password)
            inputs.nth(2).fill(password)
            page.get_by_role("button", name="完成注册并登录").click()
            page.wait_for_url(f"{WEB}/home", timeout=15000)
            page.wait_for_timeout(700)
            evidence["steps"]["ui_register_login"] = {"url": page.url, "displayed_email": email in page.locator("body").inner_text()}
            page.get_by_role("button", name="新建项目").first.click()
            page.wait_for_url(f"{WEB}/onboarding", timeout=10000)
            page.locator("input").nth(0).fill("B03 Browser Cross Surface")
            page.locator("input").nth(1).fill("Real browser and shared backend verification")
            page.locator("textarea").nth(0).fill("Students reserve library seats and collect them before the hold expires.")
            page.get_by_role("button", name="创建空白项目").click()
            page.wait_for_url("**/projects/**/overview**", timeout=15000)
            page.wait_for_timeout(1200)
            page.screenshot(path=str(EVIDENCE / "01-project-overview.png"), full_page=True)
            from urllib.parse import parse_qs, urlparse
            parsed = urlparse(page.url)
            project_ref = parsed.path.split("/")[2]
            branch_ref = parse_qs(parsed.query).get("branch", [""])[0]
            evidence["steps"]["ui_create_project"] = {"url": page.url, "project_ref": project_ref, "branch_ref": branch_ref}

            # Account cookie client for fixture setup and Agent-side HTTP writes.
            logged_in = api.post("/api/auth/login", json={"email": email, "password": password})
            if logged_in.status_code != 200:
                raise RuntimeError(f"API login failed: {logged_in.status_code} {logged_in.text}")

            def revision() -> int:
                response = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref})
                response.raise_for_status()
                return int(response.json()["modelRevision"])

            def write(path: str, payload: dict, method: str = "POST"):
                return api.request(
                    method,
                    f"/api/projects/{project_ref}{path}",
                    params={"branch": branch_ref},
                    json=payload,
                    headers={"X-Model-Revision": str(revision())},
                )

            actor = write("/actors", {"name": "Buyer", "description": "Purchases items"})
            root = write("/features", {"name": "Checkout", "description": "Buy items"})
            module = write("/features", {"name": "Place order", "description": "Place an order", "parent_id": root.json()["feature_id"]})
            leaf = write("/features", {"name": "Submit order", "description": "Submit an order", "parent_id": module.json()["feature_id"]})
            scenario = write("/scenarios", {"feature_id": leaf.json()["feature_id"], "actor_id": actor.json()["actor_id"], "name": "Buy item", "content": "Given a buyer, When they pay, Then order succeeds"})
            ac = write(f"/scenarios/{scenario.json()['scenario_id']}/acceptance_criteria", {"content": "Given a buyer, When they pay, Then order succeeds", "scenario_id": scenario.json()["scenario_id"]})
            evidence["steps"]["fixture_creation"] = {
                "actor": actor.status_code, "root_feature": root.status_code, "module_feature": module.status_code,
                "leaf_feature": leaf.status_code, "scenario": scenario.status_code, "acceptance_criterion": ac.status_code,
                "criterion_id": ac.json().get("criterion_id"), "scenario_id": scenario.json().get("scenario_id"),
            }

            # 2. Web is open while the Agent writes; SSE activity should refresh the page.
            page.goto(f"{WEB}/projects/{project_ref}/what?branch={branch_ref}")
            page.wait_for_timeout(1800)
            page.screenshot(path=str(EVIDENCE / "02-what-before-agent.png"), full_page=True)
            before = page.locator("body").inner_text()
            evidence["steps"]["what_before_agent"] = {"has_buyer": "Buyer" in before, "has_scenario": "Buy item" in before}
            agent_actor = write("/actors", {"name": "Agent Added Actor", "description": "Written through shared HTTP API while Web is open"})
            deadline = time.time() + 12
            after = ""
            while time.time() < deadline:
                after = page.locator("body").inner_text()
                if "Agent Added Actor" in after:
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["web_activity_refresh"] = {
                "agent_write_status": agent_actor.status_code,
                "new_actor_visible_without_manual_reload": "Agent Added Actor" in after,
            }
            page.screenshot(path=str(EVIDENCE / "03-what-after-agent.png"), full_page=True)

            # 3. Real Web UI edits the acceptance criterion.
            page.get_by_role("button", name="场景与验收标准").first.click()
            page.wait_for_timeout(700)
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(400)
            page.locator("input").nth(0).fill("a verified buyer")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1200)
            hyd = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()
            ac_content = ""
            def find_ac(features):
                for feature in features or []:
                    for scenario_item in feature.get("scenarios", []) or []:
                        for criterion in scenario_item.get("acceptanceCriteria", []) or []:
                            if criterion.get("criterionId") == ac.json()["criterion_id"]:
                                return criterion.get("criterionContent", "")
                return ""
            ac_content = find_ac((hyd.get("projectDetail") or {}).get("features"))
            evidence["steps"]["web_edit_acceptance_criterion"] = {
                "ui_save_content": ac_content,
                "content_updated": "a verified buyer" in ac_content,
                "browser_url": page.url,
            }
            page.screenshot(path=str(EVIDENCE / "04-what-after-web-edit.png"), full_page=True)

            # 4. Dirty Web draft vs concurrent Agent update.
            # Keep the Web AC editor open, type a draft, then have the Agent update the same AC.
            page.get_by_label("编辑验收标准").first.click()
            page.wait_for_timeout(300)
            page.locator("input").nth(0).fill("a draft buyer")
            draft_before = page.locator("input").nth(0).input_value()
            agent_ac = write(
                f"/scenarios/{scenario.json()['scenario_id']}/acceptance_criteria/{ac.json()['criterion_id']}",
                {"content": "Given an agent buyer, When they pay, Then order succeeds"},
                method="PUT",
            )
            page.wait_for_timeout(1500)
            draft_after = page.locator("input").nth(0).input_value()
            evidence["steps"]["dirty_draft"] = {
                "agent_update_status": agent_ac.status_code,
                "draft_before": draft_before,
                "draft_after_agent_update": draft_after,
                "draft_preserved": draft_after == "a draft buyer",
            }
            # Try saving the old draft; record what the UI actually does.
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1500)
            hyd2 = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()
            final_ac = find_ac((hyd2.get("projectDetail") or {}).get("features"))
            post_conflict_values = [page.locator("input").nth(i).input_value() for i in range(page.locator("input").count())]
            post_conflict_text = page.locator("body").inner_text()
            evidence["steps"]["dirty_draft"]["after_draft_save_content"] = final_ac
            evidence["steps"]["dirty_draft"]["draft_retained_in_editor_after_conflict"] = "a draft buyer" in post_conflict_values
            evidence["steps"]["dirty_draft"]["conflict_message_visible"] = "并行冲突" in post_conflict_text or "已被其他成员修改" in post_conflict_text
            evidence["steps"]["dirty_draft"]["agent_update_content_remains"] = "agent buyer" in final_ac
            evidence["steps"]["dirty_draft"]["draft_save_conflict"] = "a draft buyer" not in final_ac
            evidence["steps"]["dirty_draft"]["draft_save_overwrote_agent"] = "a draft buyer" in final_ac
            page.screenshot(path=str(EVIDENCE / "05-what-dirty-draft.png"), full_page=True)

            # 5. Commit history, Web repository view, and a commit-referenced diff deep link.
            page.get_by_role("button", name="确定并关闭").last.click()
            page.wait_for_timeout(300)
            hyd_commit = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()
            commit = api.post(
                f"/api/projects/{project_ref}/commits",
                params={"branch": branch_ref},
                json={
                    "message": "B03 browser commit",
                    "expected_head_commit_public_id": hyd_commit.get("headCommitPublicId"),
                    "expected_model_revision": hyd_commit.get("modelRevision"),
                },
            )
            commit_public_id = (commit.json() or {}).get("public_id") if commit.status_code in (200, 201) else None
            commits_response = api.get(f"/api/projects/{project_ref}/commits", params={"branch": branch_ref})
            commits_data = commits_response.json()
            commit_items = commits_data.get("commits") if isinstance(commits_data, dict) else commits_data
            commit_items = commit_items or []
            base_commit = next((c.get("public_id") for c in commit_items if c.get("public_id") != commit_public_id), None)
            page.goto(f"{WEB}/projects/{project_ref}/repo?branch={branch_ref}")
            page.wait_for_timeout(2000)
            repo_text = page.locator("body").inner_text()
            page.screenshot(path=str(EVIDENCE / "06-repository-history.png"), full_page=True)
            evidence["steps"]["history_and_deep_link"] = {
                "commit_status": commit.status_code, "commit_public_id": commit_public_id,
                "commits_status": commits_response.status_code, "commit_count": len(commit_items),
                "web_repo_shows_commit": "B03 browser commit" in repo_text,
            }
            if base_commit and commit_public_id:
                page.goto(
                    f"{WEB}/projects/{project_ref}/repo?branch={branch_ref}&diff=1&base_ref=commit:{base_commit}&target_ref=commit:{commit_public_id}"
                )
                page.wait_for_timeout(1800)
                diff_text = page.locator("body").inner_text()
                page.screenshot(path=str(EVIDENCE / "07-commit-deep-link.png"), full_page=True)
                evidence["steps"]["history_and_deep_link"]["deep_link_url"] = page.url
                evidence["steps"]["history_and_deep_link"]["deep_link_rendered"] = len(diff_text) > 50 and ("差异" in diff_text or "diff" in diff_text.lower() or "B03 browser commit" in diff_text)

            # 6. A second branch and a fresh browser session recover independent state.
            branch_b_response = api.post(
                f"/api/projects/{project_ref}/branches",
                json={"name": "b03-browser-branch-b", "source_branch_public_id": branch_ref},
            )
            branch_b_ref = (branch_b_response.json() or {}).get("public_id") if branch_b_response.status_code in (200, 201) else None
            if branch_b_ref:
                b_hyd = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_b_ref}).json()
                b_write = api.post(
                    f"/api/projects/{project_ref}/actors", params={"branch": branch_b_ref},
                    json={"name": "Branch B Actor", "description": "belongs only to branch B"},
                    headers={"X-Model-Revision": str(b_hyd.get("modelRevision"))},
                )
                evidence["steps"]["branch_b_context"] = {"branch_b_ref": branch_b_ref, "write_status": b_write.status_code}
                page.goto(f"{WEB}/projects/{project_ref}/what?branch={branch_b_ref}")
                page.wait_for_timeout(1500)
                branch_b_text = page.locator("body").inner_text()
                page.goto(f"{WEB}/projects/{project_ref}/what?branch={branch_ref}")
                page.wait_for_timeout(1500)
                branch_a_text = page.locator("body").inner_text()
                evidence["steps"]["branch_b_context"].update({
                    "branch_b_page_has_branch_b_actor": "Branch B Actor" in branch_b_text,
                    "branch_a_page_has_branch_b_actor": "Branch B Actor" in branch_a_text,
                    "branch_a_page_has_agent_actor": "Agent Added Actor" in branch_a_text,
                })

            new_context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page2 = new_context.new_page()
            page2.goto(f"{WEB}/login")
            page2.wait_for_timeout(500)
            login_inputs = page2.locator("input")
            login_inputs.nth(0).fill(email)
            login_inputs.nth(1).fill(password)
            page2.get_by_role("button", name="进入工作区").click()
            page2.wait_for_url(f"{WEB}/home", timeout=15000)
            page2.wait_for_timeout(700)
            logged_in_home = page2.url.endswith("/home")
            page2.goto(f"{WEB}/projects/{project_ref}/what?branch={branch_ref}")
            page2.wait_for_timeout(1500)
            recovery_text = page2.locator("body").inner_text()
            try:
                page2.get_by_role("button", name="场景与验收标准").first.click()
                page2.wait_for_timeout(700)
                recovery_text = page2.locator("body").inner_text()
            except Exception:
                pass
            page2.screenshot(path=str(EVIDENCE / "08-new-browser-session.png"), full_page=True)
            evidence["steps"]["new_browser_session_recovery"] = {
                "logged_in_home": logged_in_home,
                "recovers_project_page": page2.url, "recovers_agent_actor": "Agent Added Actor" in recovery_text,
                "recovers_edited_ac": "agent buyer" in recovery_text,
            }
            new_context.close()

            browser.close()
        evidence["completed"] = True
    finally:
        frontend.terminate()
        try:
            frontend.wait(timeout=10)
        except Exception:
            frontend.kill()
        backend.terminate()
        try:
            backend.wait(timeout=15)
        except Exception:
            backend.kill()
        backend_log.close()
        frontend_log.close()
        (EVIDENCE / "b03_browser.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"completed": evidence.get("completed"), "steps": evidence["steps"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
