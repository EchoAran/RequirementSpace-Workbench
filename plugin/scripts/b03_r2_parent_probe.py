"""B03 R2 real browser probe: add-feature parent options and node add parent references."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("B03_R2_PROBE_OUT") or (WORKSPACE / "plugin" / "verification" / "b03_r2" / "parent"))
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    base = "http://127.0.0.1:8000"
    web = "http://127.0.0.1:3000"
    db_path = OUT / f"b03_r2_parent_{secrets.token_hex(4)}.db"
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
            email = f"b03-r2-parent-{secrets.token_hex(4)}@example.test"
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

            def hydrate(project_ref: str, branch_ref: str) -> dict:
                return api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()

            def features(project_ref: str, branch_ref: str) -> list[dict]:
                return ((hydrate(project_ref, branch_ref).get("projectDetail") or {}).get("features")) or []

            def setup(names: list[tuple[str, str | None]]) -> dict:
                project = api.post("/api/blank_projects", json={"name": f"B03 R2 Parent {secrets.token_hex(3)}", "initial_intent": "parent options"}).json()
                project_ref = project["projectId"]
                branch_ref = project["editableBranchId"]
                by_name: dict[str, dict] = {}

                def rev() -> int:
                    return int(hydrate(project_ref, branch_ref)["modelRevision"])

                for name, parent_name in names:
                    payload = {"name": name, "description": f"{name} desc"}
                    if parent_name:
                        payload["parent_id"] = by_name[parent_name]["featureId"]
                    response = api.post(
                        f"/api/projects/{project_ref}/features", params={"branch": branch_ref}, json=payload,
                        headers={"X-Model-Revision": str(rev())},
                    )
                    assert response.status_code == 200, response.text
                    created = response.json()
                    by_name[name] = {"featureId": created["feature_id"], "name": name}
                return {"project_ref": project_ref, "branch_ref": branch_ref, "ids": {k: v["featureId"] for k, v in by_name.items()}}

            def open_what(project_ref: str, branch_ref: str) -> None:
                page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
                page.wait_for_timeout(1400)
                page.locator("h3").filter(has_text="系统功能").wait_for(timeout=8000)

            def open_generic_modal() -> None:
                page.locator("h3").filter(has_text="系统功能").locator("button").first.click()
                page.wait_for_timeout(450)

            def modal():
                return page.locator("div.fixed.inset-0").filter(has_text="确认添加功能")

            def close_modal() -> None:
                modal().get_by_role("button", name="取消").click()
                page.wait_for_timeout(250)

            def option_values(modal_locator) -> list[dict]:
                return modal_locator.locator("select option").evaluate_all(
                    "els => els.map(e => ({value: e.value, text: e.innerText}))"
                )

            def add_feature(name: str, select_value: str | None = None) -> None:
                m = modal()
                if select_value is not None:
                    m.locator("select").select_option(select_value)
                m.locator("input[type=text]").first.fill(name)
                m.get_by_role("button", name="确认添加功能").click()
                page.wait_for_timeout(1400)

            # Single top-level feature: generic modal offers it as a real parent and creates a child under that id.
            fx = setup([("预约自提", None)])
            pid, branch, ids = fx["project_ref"], fx["branch_ref"], fx["ids"]
            open_what(pid, branch)
            open_generic_modal()
            single_options = option_values(modal())
            page.screenshot(path=str(OUT / "parent-single-choice.png"), full_page=True)
            add_feature("子功能", str(ids["预约自提"]))
            single_after = features(pid, branch)
            evidence["cases"]["single"] = {
                "options": single_options,
                "features": [{"featureId": f["featureId"], "featureName": f["featureName"], "parentId": f["parentId"]} for f in single_after],
            }

            # Multiple parentless features: all top-level features are real parent options.
            fx = setup([("预约自提", None), ("会员中心", None)])
            pid, branch, ids = fx["project_ref"], fx["branch_ref"], fx["ids"]
            open_what(pid, branch)
            open_generic_modal()
            multiple_options = option_values(modal())
            page.screenshot(path=str(OUT / "parent-multiple-choice.png"), full_page=True)
            add_feature("会员积分", str(ids["会员中心"]))
            multiple_after = features(pid, branch)
            evidence["cases"]["multiple"] = {
                "options": multiple_options,
                "features": [{"featureId": f["featureId"], "featureName": f["featureName"], "parentId": f["parentId"]} for f in multiple_after],
            }

            # Three-layer tree: generic modal offers root/module/leaf; the module's own add button uses the same module id.
            fx = setup([("Checkout", None), ("Place order", "Checkout"), ("Submit order", "Place order")])
            pid, branch, ids = fx["project_ref"], fx["branch_ref"], fx["ids"]
            open_what(pid, branch)
            open_generic_modal()
            three_options = option_values(modal())
            close_modal()
            plus_buttons = page.get_by_title("为此模块直接添加子功能结点")
            plus_count = plus_buttons.count()
            plus_buttons.last.click()
            page.wait_for_timeout(450)
            node_modal = modal()
            node_modal.locator("input[type=text]").first.fill("Add payment")
            node_modal.get_by_role("button", name="确认添加功能").click()
            page.wait_for_timeout(1400)
            three_after = features(pid, branch)
            added = next((f for f in three_after if f["featureName"] == "Add payment"), None)
            evidence["cases"]["three_layer"] = {
                "options": three_options,
                "node_add_buttons": plus_count,
                "node_added": {"featureId": added.get("featureId") if added else None, "featureName": added.get("featureName") if added else None, "parentId": added.get("parentId") if added else None},
                "module_id": ids["Place order"],
                "features": [{"featureId": f["featureId"], "featureName": f["featureName"], "parentId": f["parentId"]} for f in three_after],
            }
            page.screenshot(path=str(OUT / "parent-three-layer.png"), full_page=True)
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
