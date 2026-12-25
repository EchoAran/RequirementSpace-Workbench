"""A08-01/04：零项目账号经共享 HTTP 完成本体流程并核对历史引用。"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from backend.api.modules.preview_convergence.ports import (
    get_prototype_generation_service,
)
from backend.core import config as core_config
from backend.database.model import (
    ActorModel,
    ConfirmationBindingModel,
    ProjectModel,
    RequirementCommitModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.confirmation.test_workflows import _revision
from backend.tests.collaboration.test_acceptance import (
    _branch,
    _commit,
    _create_mr,
    _merge,
    _preview,
)


class _FakePageGenerator:
    def preview_source(self) -> str:
        return "a08-test-generator"

    async def generate_pages(self, targets):
        from backend.api.modules.preview_convergence.application.prototype_generation import (
            PrototypeGenerationService,
        )

        return [
            PrototypeGenerationService._page_payload(
                target,
                {"HTML": "<main>A08 prototype</main>", "Javascript": "", "CSS": ""},
                "a08-test-generator",
            )
            for target in targets
        ]


async def _project_branches(client, project_id: str) -> list[dict]:
    response = await client.get(f"/api/projects/{project_id}/branches")
    assert response.status_code == 200, response.text
    return response.json()


async def _wait_for(predicate, timeout: float = 8.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        result = await predicate()
        if result:
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met before timeout")


@pytest.mark.asyncio
async def test_a08_06_inline_compare_and_export_do_not_create_projects(env):
    client = env.make_client()
    await register(client, "a08-inline@test.local")
    assert (await client.get("/api/projects")).json() == []

    left = {
        "schema_version": "2.0",
        "actors": [{"logical_uuid": "actor-1", "name": "用户"}],
    }
    right = {
        "schema_version": "2.0",
        "actors": [{"logical_uuid": "actor-1", "name": "访客"}],
    }
    compared = await client.post(
        "/api/capabilities/semantic-compare", json={"left": left, "right": right}
    )
    assert compared.status_code == 200, compared.text
    body = compared.json()
    assert body["capability_id"] == "semantic_compare"
    assert body["result"]["equal"] is False
    assert body["input_hash"]

    exported = await client.post(
        "/api/capabilities/export/json", json={"actors": left["actors"]}
    )
    assert exported.status_code == 200, exported.text
    assert exported.json()["capability_id"] == "export_json"

    invalid = await client.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "features": [
                    {
                        "logical_uuid": "feature-1",
                        "actor_logical_uuids": ["missing-actor"],
                    }
                ]
            },
            "right": {"schema_version": "2.0"},
        },
    )
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["side"] == "left"

    assert (await client.get("/api/projects")).json() == []


@pytest.mark.asyncio
async def test_a08_01_a04_zero_project_full_ontology_flow(env, tmp_path, monkeypatch):
    monkeypatch.setattr(core_config, "KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge"))
    client = env.make_client()
    await register(client, "a08-zero-project@test.local")

    empty = await client.get("/api/projects")
    assert empty.status_code == 200
    assert empty.json() == []

    created = await client.post(
        "/api/blank_projects",
        json={
            "name": "A08 零项目全流程",
            "initial_intent": "从零项目账号建立并完成需求版本",
            "description": "",
        },
    )
    assert created.status_code == 200, created.text
    provisioned = created.json()
    project_id = provisioned["projectId"]
    branch = provisioned["editableBranchId"]
    main_branch = provisioned["mainBranchId"]
    assert provisioned["modelRevision"] >= 1

    branches = await _project_branches(client, project_id)
    assert {item["name"] for item in branches} >= {"main"}

    # 直接编辑 What/How/Scope 基础对象。
    revision = await _revision(env, project_id, branch)
    actor = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "工作台用户", "description": "零项目账号"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert actor.status_code == 200, actor.text
    actor_id = actor.json()["actor_id"]

    revision = await _revision(env, project_id, branch)
    feature = await client.post(
        f"/api/projects/{project_id}/features",
        params={"branch": branch},
        json={"name": "创建需求", "description": "直接编辑功能"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert feature.status_code == 200, feature.text
    feature_id = feature.json()["feature_id"]

    revision = await _revision(env, project_id, branch)
    scenario = await client.post(
        f"/api/projects/{project_id}/scenarios",
        params={"branch": branch},
        json={
            "name": "创建需求场景",
            "description": "场景说明",
            "feature_id": feature_id,
            "actor_id": actor_id,
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert scenario.status_code == 200, scenario.text

    # 外部候选：调用方直接提交类型化操作，不经过模型。
    revision = await _revision(env, project_id, branch)
    candidate = await client.post(
        f"/api/projects/{project_id}/choice_groups/operations",
        params={"branch": branch},
        json={
            "title": "候选参与者",
            "rationale": "调用方直接输入",
            "baseRevision": revision,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "fields": {"name": "候选用户", "description": "候选写入"},
                }
            ],
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert candidate.status_code == 200, candidate.text
    choice_id = candidate.json()["choices"][0]["id"]

    accepted = await client.post(
        f"/api/projects/{project_id}/choices/{choice_id}/accept",
        params={"branch": branch},
        json={"force": False},
        headers={"X-Model-Revision": str(revision)},
    )
    assert accepted.status_code == 200, accepted.text

    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        candidate_actor = await session.scalar(
            select(ActorModel).where(
                ActorModel.project_id == project_db_id,
                ActorModel.name == "候选用户",
            )
        )
        assert candidate_actor is not None

    # 直接确认：无开放任务，依据绑定内容指纹。
    revision = await _revision(env, project_id, branch)
    confirmed = await client.patch(
        f"/api/projects/{project_id}/node-status",
        params={"branch": branch},
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text
    summary = await client.get(
        f"/api/projects/{project_id}/confirmation-summary",
        params={"branch": branch},
    )
    assert summary.status_code == 200, summary.text
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        bindings = await session.scalar(
            select(func.count()).select_from(ConfirmationBindingModel)
        )
        assert bindings >= 1

    # 提交当前任务分支。
    first_commit = await _commit(client, env, {"project_id": project_id, "branch": branch}, branch, "A08 direct edits")
    assert first_commit.status_code == 201, first_commit.text
    first_commit_ref = first_commit.json()["public_id"]

    # 从 main 派生任务分支，独立编辑后提交。
    feature_branch = await _branch(client, {"project_id": project_id, "branch": branch}, "a08-feature", main_branch)
    revision = await _revision(env, project_id, feature_branch)
    branch_actor = await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": feature_branch},
        json={"name": "分支用户", "description": "任务分支编辑"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert branch_actor.status_code == 200, branch_actor.text
    branch_commit = await _commit(client, env, {"project_id": project_id, "branch": branch}, feature_branch, "A08 feature branch")
    assert branch_commit.status_code == 201, branch_commit.text

    # owner_managed 默认策略：owner 自己预览并合入 main。
    policy = await client.get(f"/api/projects/{project_id}/merge-policy")
    assert policy.status_code == 200, policy.text
    assert policy.json()["policy"] == "owner_managed"
    mr = await _create_mr(client, {"project_id": project_id, "branch": branch}, feature_branch, main_branch)
    assert mr.status_code == 201, mr.text
    mr_ref = mr.json()["public_id"]
    preview = await _preview(client, {"project_id": project_id}, mr_ref)
    merged = await _merge(client, {"project_id": project_id}, mr_ref, preview=preview)
    assert merged.status_code == 200, merged.text
    assert merged.json()["status"] in {"merged", "closed"}

    merged_main = await client.get(f"/api/projects/{project_id}/branches/{main_branch}")
    assert merged_main.status_code == 200, merged_main.text

    # 导出工作区与固定 commit，不隐式写入；纯序列化导出不需要模型配置。
    for suffix in ("json", "markdown", "spl/syntax"):
        exported = await client.get(
            f"/api/projects/{project_id}/export/{suffix}",
            params={"branch": branch},
        )
        assert exported.status_code == 200, (suffix, exported.text[:200])
    commit_export = await client.get(
        f"/api/projects/{project_id}/export/json",
        params={"branch": branch, "ref": f"commit:{first_commit_ref}"},
    )
    assert commit_export.status_code == 200, commit_export.text
    assert first_commit_ref in commit_export.text
    assert "exportBasis" in commit_export.json()
    semantic_export = await client.get(
        f"/api/projects/{project_id}/export/spl/semantic",
        params={"branch": branch},
    )
    assert semantic_export.status_code == 409
    assert semantic_export.json()["detail"] == "llm_config_required"

    # 知识：账号知识工作区与项目文档均可上传并进入 ready。
    knowledge_workspace = await client.post("/api/knowledge_workspaces")
    assert knowledge_workspace.status_code in (200, 201), knowledge_workspace.text
    workspace_id = knowledge_workspace.json()["public_id"]
    uploaded = await client.post(
        f"/api/knowledge_workspaces/{workspace_id}/documents",
        files={"file": ("a08.md", b"# A08 knowledge\ncontent", "text/markdown")},
    )
    assert uploaded.status_code == 201, uploaded.text

    project_upload = await client.post(
        f"/api/projects/{project_id}/knowledge/documents",
        files={"file": ("project.md", b"# Project knowledge\ncontent", "text/markdown")},
    )
    assert project_upload.status_code in (200, 201), project_upload.text

    async def docs_ready():
        response = await client.get(f"/api/projects/{project_id}/knowledge/documents")
        if response.status_code != 200:
            return None
        docs = response.json()
        return docs if docs and all(doc.get("status") in {"ready", "failed"} for doc in docs) else None

    project_docs = await _wait_for(docs_ready)
    assert any(doc["status"] == "ready" for doc in project_docs)

    # 原型：受控页面生成器走正式路由、后台任务与 JobRef 存储。
    # 模型配置只用于满足正式能力的前置；生成器替身不访问外部模型。
    configured = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": "https://llm.example.test/v1",
            "api_key": "a08-test-key",
            "model_name": "a08-test-model",
        },
    )
    assert configured.status_code == 200, configured.text
    prototype_service = get_prototype_generation_service()
    monkeypatch.setattr(prototype_service, "session_factory", env.factory)
    monkeypatch.setattr(prototype_service, "_page_generator", _FakePageGenerator())
    started = await client.post(
        f"/api/projects/{project_id}/prototype-preview",
        params={"branch": branch},
        json={"force_regenerate": True},
    )
    assert started.status_code == 200, started.text
    assert started.json()["status"] in {"generating", "ready"}
    prototype_task = prototype_service._background_tasks.get(
        started.json()["prototypeId"]
    )
    if prototype_task is not None:
        await prototype_task

    async def preview_ready():
        response = await client.get(
            f"/api/projects/{project_id}/prototype-preview/latest",
            params={"branch": branch},
        )
        if response.status_code != 200:
            return None
        body = response.json()
        if body.get("status") == "failed":
            raise AssertionError(f"prototype_failed: {body.get('errorMessage')}")
        return body if body.get("status") == "ready" else None

    prototype = await _wait_for(preview_ready)
    assert "A08 prototype" in prototype["html"]
    assert prototype["pages"]

    jobs = await client.get(f"/api/projects/{project_id}/jobs")
    assert jobs.status_code == 200, jobs.text

    # 历史引用可达：commit 详情、确认记录、活动与项目列表。
    commit_detail = await client.get(
        f"/api/projects/{project_id}/commits/{first_commit_ref}"
    )
    assert commit_detail.status_code == 200, commit_detail.text
    activity = await client.get(
        f"/api/projects/{project_id}/activity", params={"branch": branch}
    )
    assert activity.status_code == 200, activity.text
    assert activity.json()["events"]
    projects_after = await client.get("/api/projects")
    assert projects_after.status_code == 200
    assert [item["projectId"] for item in projects_after.json()] == [project_id]

    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        commit_count = await session.scalar(
            select(func.count())
            .select_from(RequirementCommitModel)
            .where(RequirementCommitModel.project_id == project_db_id)
        )
        assert commit_count >= 3
        merged_commit = await session.scalar(
            select(RequirementCommitModel).where(
                RequirementCommitModel.project_id == project_db_id,
                RequirementCommitModel.message.like("%A08 feature branch%"),
            )
        )
        assert merged_commit is not None
