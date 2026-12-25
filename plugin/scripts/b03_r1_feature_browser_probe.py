"""B03 R1 browser probe: business feature roots, scenario/AC edit, main readback."""

from __future__ import annotations

import asyncio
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b03_r1_helpers import MCPCaller, issue_oauth_token, register_oauth_client, wait_http

WORKSPACE = Path(__file__).resolve().parents[2]
OUT = WORKSPACE / "plugin" / "verification" / "b03_r1" / "feature_browser"
CHROME = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright" / "chromium-1255" / "chrome-win64" / "chrome.exe"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    (OUT / "knowledge").mkdir()
    # The Vite proxy is configured for the repository's fixed development ports.
    backend_port = int(os.environ.get("B03_R1_BACKEND_PORT", "8000"))
    frontend_port = int(os.environ.get("B03_R1_FRONTEND_PORT", "3000"))
    base = f"http://127.0.0.1:{backend_port}"
    web = f"http://127.0.0.1:{frontend_port}"
    db_path = OUT / f"b03_r1_feature_{secrets.token_hex(4)}.db"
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
            "NO_PROXY": f"127.0.0.1,localhost",
            "ALLOWED_ORIGINS": web,
        }
    )
    backend_log = (OUT / "backend.log").open("w", encoding="utf-8")
    frontend_log = (OUT / "frontend.log").open("w", encoding="utf-8")
    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(backend_port), "--log-level", "warning"],
        cwd=str(WORKSPACE), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
    )
    frontend = subprocess.Popen(
        ["node", str(WORKSPACE / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"],
        cwd=str(WORKSPACE / "frontend"), env={**env, "VITE_API_URL": ""}, stdout=frontend_log, stderr=subprocess.STDOUT,
    )
    mcp = None
    evidence: dict = {"base": base, "web": web, "database": str(db_path), "steps": {}}
    try:
        wait_http(f"{base}/api/health")
        wait_http(web + "/")
        with httpx.Client(base_url=base, trust_env=False, timeout=60.0) as api, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            page = browser.new_page(viewport={"width": 1440, "height": 1800})
            email = f"b03-r1-feature-{secrets.token_hex(4)}@example.test"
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
            project = api.post("/api/blank_projects", json={"name": "B03 R1 Feature Probe", "initial_intent": "feature root visibility"}).json()
            project_ref = project["projectId"]
            branch_ref = project["editableBranchId"]

            redirect_uri = f"{base}/oauth/callback"
            client_id = register_oauth_client(api, redirect_uri)
            token = issue_oauth_token(api, base, client_id, redirect_uri)
            mcp = MCPCaller(base, token)

            def revision() -> int:
                return int(api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()["modelRevision"])

            def head() -> str | None:
                return api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json().get("headCommitPublicId")

            def write(tool: str, fields: dict, operation: str = "create", object_ref: str | None = None) -> dict:
                args = {
                    "operation": operation,
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "fields": fields,
                    "expected_model_revision": revision(),
                    "idempotency_key": f"b03-r1-{tool}-{secrets.token_hex(4)}",
                }
                if object_ref is not None:
                    args["object_ref"] = object_ref
                result = mcp.call(tool, args)
                if not result["ok"]:
                    raise RuntimeError(f"{tool} failed: {result}")
                refs = result["body"].get("refs") or {}
                return refs.get("input") or {}

            workspace_json: dict = {}

            def read_workspace() -> dict:
                result = mcp.call("get_workspace_context", {"project_ref": project_ref, "branch_ref": branch_ref, "include_objects": True})
                if not result["ok"]:
                    raise RuntimeError(f"get_workspace_context failed: {result}")
                workspace_json.clear()
                workspace_json.update(result["body"])
                return result["body"]

            # Open What before the Agent writes so the first feature arrives by SSE.
            page.goto(f"{web}/projects/{project_ref}/what?branch={branch_ref}")
            page.wait_for_timeout(1200)
            before = page.locator("body").inner_text()
            evidence["steps"]["before_single_feature"] = {
                "shows_feature": "预约自提" in before,
                "has_scenario_button": "场景与验收标准" in before,
            }

            actor = write("write_actor", {"name": "学生", "description": "预约的学生"})
            feature = write(
                "write_feature",
                {
                    "name": "预约自提",
                    "description": "学生预约后到点自提",
                    "actors": [{"kind": "actor", "logical_uuid": actor["logical_uuid"]}],
                },
            )
            scenario = write(
                "write_scenario",
                {
                    "name": "预约超时未自提",
                    "content": "学生预约后超过24小时未自提，系统释放预约",
                    "feature": {"kind": "feature", "logical_uuid": feature["logical_uuid"]},
                    "actor": {"kind": "actor", "logical_uuid": actor["logical_uuid"]},
                },
            )
            criterion = write(
                "write_acceptance_criterion",
                {
                    "content": "Given a reservation, When 24 hours elapse without pickup, Then the reservation is released",
                    "scenario": {"kind": "scenario", "logical_uuid": scenario["logical_uuid"]},
                },
            )
            evidence["steps"]["mcp_single_feature"] = {
                "actor": actor,
                "feature": feature,
                "scenario": scenario,
                "criterion": criterion,
                "workspace_revision": revision(),
            }
            deadline = time.time() + 12
            live_text = ""
            while time.time() < deadline:
                live_text = page.locator("body").inner_text()
                scenario_button = page.get_by_role("button", name="场景与验收标准", exact=True)
                if (
                    "预约自提" in live_text
                    and "1 个成功场景" in live_text
                    and "1 个验收标准" in live_text
                    and scenario_button.count() > 0
                ):
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["live_refresh_single_feature"] = {
                "page_has_feature_after_refresh": "预约自提" in live_text,
                "page_has_scenario_button": page.get_by_role("button", name="场景与验收标准", exact=True).count() > 0,
                "page_has_scenario_count": "1 个成功场景" in live_text,
                "page_has_ac_count": "1 个验收标准" in live_text,
                "page_has_bound_actor": "学生" in live_text,
            }
            page.screenshot(path=str(OUT / "01-single-parentless-feature.png"), full_page=True)
            page.reload()
            reopen_deadline = time.time() + 12
            reopen = ""
            while time.time() < reopen_deadline:
                reopen = page.locator("body").inner_text()
                if (
                    "预约自提" in reopen
                    and page.get_by_role("button", name="场景与验收标准", exact=True).count() > 0
                    and "正在载入项目工作区" not in reopen
                ):
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["single_feature_full_reopen"] = {
                "shows_feature": "预约自提" in reopen,
                "has_scenario_button": page.get_by_role("button", name="场景与验收标准", exact=True).count() > 0,
                "shows_bound_actor": "学生" in reopen,
            }

            read_workspace()
            hydrate_tree = api.get(f"/api/projects/{project_ref}/hydrate", params={"branch": branch_ref}).json()
            hydrate_feature = next(
                (
                    item
                    for item in (hydrate_tree.get("projectDetail") or {}).get("features") or []
                    if item.get("logicalUuid") == feature.get("logical_uuid")
                ),
                {},
            )
            evidence["steps"]["mcp_readback_single"] = {
                "hydrate_parent_is_none": hydrate_feature.get("parentId") is None,
                "contains_feature": "预约自提" in json.dumps(workspace_json, ensure_ascii=False),
                "contains_scenario": "预约超时未自提" in json.dumps(workspace_json, ensure_ascii=False),
                "contains_ac": "24 hours elapse" in json.dumps(workspace_json, ensure_ascii=False),
            }

            # Edit scenario through Web and verify through MCP.
            page.get_by_role("button", name="场景与验收标准").first.click()
            page.wait_for_timeout(600)
            page.get_by_title("编辑场景").click()
            page.wait_for_timeout(400)
            modal = page.locator("div.fixed.inset-0").filter(has_text="场景与验收标准")
            modal.locator("input[type=text]").nth(0).fill("预约超时释放")
            modal.locator("input[type=text]").nth(1).fill("预约后24小时未自提")
            modal.locator("textarea").first.fill("预约自动释放")
            modal.get_by_role("button", name="确认保存").click()
            page.wait_for_timeout(1200)
            read_workspace()
            dumped = json.dumps(workspace_json, ensure_ascii=False)
            evidence["steps"]["web_edit_scenario_mcp_readback"] = {
                "new_name": "预约超时释放" in dumped,
                "new_content_parts": "预约后24小时未自提" in dumped or "预约自动释放" in dumped,
            }
            page.screenshot(path=str(OUT / "02-scenario-edited.png"), full_page=True)

            # Edit AC through What and verify through MCP.
            edit_buttons = page.get_by_label("编辑验收标准")
            edit_buttons.first.click()
            page.wait_for_timeout(400)
            page.locator("input").nth(0).fill("a verified buyer")
            page.get_by_role("button", name="确认保存").last.click()
            page.wait_for_timeout(1300)
            read_workspace()
            dumped = json.dumps(workspace_json, ensure_ascii=False)
            evidence["steps"]["web_edit_ac_mcp_readback"] = {"contains_verified_buyer": "a verified buyer" in dumped}

            # Close the scenario modal before checking the tree.
            close_modal = page.locator("div.fixed.inset-0 > div > div").first.locator("button").last
            close_modal.click()
            page.wait_for_timeout(300)

            # Multiple parentless business features plus unbound actor state.
            second = write("write_feature", {"name": "会员中心", "description": "会员功能，未绑定参与者"})
            deadline = time.time() + 12
            multi_text = ""
            while time.time() < deadline:
                multi_text = page.locator("body").inner_text()
                if "会员中心" in multi_text:
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["multiple_parentless_features"] = {
                "has_first": "预约自提" in multi_text,
                "has_second": "会员中心" in multi_text,
                "shows_unbound_actor": "未绑定参与者" in multi_text,
                "second_logical_uuid": second.get("logical_uuid"),
            }
            page.screenshot(path=str(OUT / "03-multiple-parentless-features.png"), full_page=True)

            # Standard three-layer tree remains reachable.
            root = write("write_feature", {"name": "Checkout", "description": "Checkout root"})
            module = write("write_feature", {"name": "Place order", "description": "Place order module", "parent": {"kind": "feature", "logical_uuid": root["logical_uuid"]}})
            leaf = write("write_feature", {"name": "Submit order", "description": "Submit order leaf", "parent": {"kind": "feature", "logical_uuid": module["logical_uuid"]}})
            leaf_scenario = write(
                "write_scenario",
                {
                    "name": "Buy item",
                    "content": "Buyer submits an order",
                    "feature": {"kind": "feature", "logical_uuid": leaf["logical_uuid"]},
                    "actor": {"kind": "actor", "logical_uuid": actor["logical_uuid"]},
                },
            )
            write(
                "write_acceptance_criterion",
                {
                    "content": "Given a buyer, When they pay, Then order succeeds",
                    "scenario": {"kind": "scenario", "logical_uuid": leaf_scenario["logical_uuid"]},
                },
            )
            deadline = time.time() + 12
            tree_text = ""
            while time.time() < deadline:
                tree_text = page.locator("body").inner_text()
                if (
                    "Checkout" in tree_text
                    and "Place order" in tree_text
                    and "Submit order" in tree_text
                    and "2 个成功场景" in tree_text
                    and "2 个验收标准" in tree_text
                    and "正在载入项目工作区" not in tree_text
                ):
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["standard_three_layer"] = {
                "has_root": "Checkout" in tree_text,
                "has_module": "Place order" in tree_text,
                "has_leaf": "Submit order" in tree_text,
                "has_leaf_scenario_button": "场景与验收标准" in tree_text,
            }
            page.screenshot(path=str(OUT / "04-standard-three-layer.png"), full_page=True)

            # Commit, merge to main, then verify read-only main display and history.
            commit = mcp.call(
                "create_commit",
                {
                    "project_ref": project_ref,
                    "branch_ref": branch_ref,
                    "message": "B03 R1 feature probe commit",
                    "expected_head_commit_public_id": head(),
                    "expected_model_revision": revision(),
                    "idempotency_key": "b03-r1-feature-commit",
                },
            )
            if not commit["ok"]:
                raise RuntimeError(f"create_commit failed: {commit}")
            branches = mcp.call("list_branches", {"project_ref": project_ref})
            main_ref = next(item["branch_ref"] for item in (branches["body"].get("items") or []) if item.get("name") == "main")
            mr = mcp.call(
                "create_merge_request",
                {
                    "project_ref": project_ref,
                    "title": "B03 R1 feature tree merge",
                    "source_branch_public_id": branch_ref,
                    "target_branch_public_id": main_ref,
                    "idempotency_key": "b03-r1-feature-mr",
                },
            )
            if not mr["ok"]:
                raise RuntimeError(f"create_merge_request failed: {mr}")
            mr_ref = mr["body"].get("mr_ref")
            preview = mcp.call("get_merge_request", {"project_ref": project_ref, "mr_ref": mr_ref, "view": "preview"})
            preview_body = preview["body"].get("result") or {}
            merged = mcp.call(
                "merge_merge_request",
                {
                    "project_ref": project_ref,
                    "mr_ref": mr_ref,
                    "payload": {
                        "resolutions": [],
                        "merge_base_public_id": preview_body.get("merge_base_public_id"),
                        "source_head_public_id": preview_body.get("source_head_public_id"),
                        "target_head_public_id": preview_body.get("target_head_public_id"),
                        "target_model_revision": preview_body.get("target_model_revision"),
                        "policy_revision": preview_body.get("policy_revision"),
                    },
                    "idempotency_key": "b03-r1-feature-merge",
                },
            )
            evidence["steps"]["merge_to_main"] = {
                "commit_ok": commit["ok"],
                "mr_ok": mr["ok"],
                "merge_ok": merged["ok"],
                "merge_error": merged.get("error"),
                "main_ref": main_ref,
            }
            page.goto(f"{web}/projects/{project_ref}/what?branch={main_ref}")
            main_deadline = time.time() + 12
            main_text = ""
            while time.time() < main_deadline:
                main_text = page.locator("body").inner_text()
                if "预约自提" in main_text and "正在载入项目工作区" not in main_text:
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["main_readonly_display"] = {
                "shows_feature": "预约自提" in main_text,
                "shows_second_feature": "会员中心" in main_text,
                "shows_three_layer_leaf": "Submit order" in main_text,
                "shows_readonly_banner": "只读" in main_text or "protected" in main_text.lower(),
            }
            page.screenshot(path=str(OUT / "05-main-readonly.png"), full_page=True)
            page.goto(f"{web}/projects/{project_ref}/repo?branch={main_ref}")
            repo_deadline = time.time() + 12
            repo_text = ""
            while time.time() < repo_deadline:
                repo_text = page.locator("body").inner_text()
                if "B03 R1 feature probe commit" in repo_text or "B03 R1 feature tree merge" in repo_text:
                    break
                page.wait_for_timeout(250)
            evidence["steps"]["main_history"] = {
                "shows_commit": "B03 R1 feature probe commit" in repo_text or "B03 R1 feature tree merge" in repo_text,
                "url": page.url,
            }
            page.screenshot(path=str(OUT / "06-main-history.png"), full_page=True)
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
