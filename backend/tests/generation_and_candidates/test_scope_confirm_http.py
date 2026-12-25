"""A04 复验：Scope 草稿确认经真实 HTTP 与共同执行链落库。

覆盖目标分支、状态/原因/正负摘要/正负图片/Kano 分类与分类名、修订推进，
以及无效图片时整批回滚、草稿保留。
"""

import base64

import pytest
from sqlalchemy import func, select

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.database.model import (
    BranchWorkspaceModel,
    FeatureModel,
    GenerativeDraftModel,
    ProjectModel,
    RequirementBranchModel,
    ScopeModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace


async def _project_db_id(env, project_public_id: str) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(ProjectModel.id).where(ProjectModel.public_id == project_public_id)
            )
        )


async def _branch_info(env, project_db_id: int, branch_public_id: str) -> dict:
    async with env.factory() as session:
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.public_id == branch_public_id,
            )
        )
        assert branch is not None
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == branch.id)
        )
        assert workspace is not None
        return {
            "name": branch.name,
            "head_commit_id": branch.head_commit_id,
            "workspace_id": int(workspace.id),
            "revision": int(workspace.model_revision),
            "kano_status": workspace.kano_status,
        }


async def _main_workspace_id(env, project_db_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.id)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
                )
                .where(
                    RequirementBranchModel.project_id == project_db_id,
                    RequirementBranchModel.name == "main",
                )
            )
        )


async def _create_feature(client, workspace, *, name, revision) -> int:
    response = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": name, "description": f"{name} 描述"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code == 200, response.text
    return int(response.json()["feature_id"])


async def _seed_scope_draft(env, *, owner_user_id, project_db_id, branch_info, scopes, draft_id):
    async with env.factory() as session:
        await GenerativeDraftStore.save_draft(
            project_id=project_db_id,
            draft_id=draft_id,
            draft_type="scope",
            payload={
                "project_id": project_db_id,
                "workspace_id": branch_info["workspace_id"],
                "branch_name": branch_info["name"],
                "head_commit_id": branch_info["head_commit_id"],
                "scopes": scopes,
            },
            owner_user_id=owner_user_id,
            session=session,
        )
        await session.commit()


async def _draft_exists(env, draft_id: str) -> bool:
    async with env.factory() as session:
        return (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == draft_id
                )
            )
        ) is not None


async def _scope_counts(env, workspace_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(ScopeModel)
                .where(ScopeModel.workspace_id == workspace_id)
            )
        )


@pytest.mark.asyncio
async def test_scope_confirm_http_writes_target_workspace_fields_and_revision(env):
    client = env.make_client()
    user_id = await register(client, "a04-scope-confirm-http@test.com")
    workspace = await provision_workspace(client, name="A04 Scope 确认")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    target = await _branch_info(env, project_db_id, workspace["branch"])
    main_workspace_id = await _main_workspace_id(env, project_db_id)

    feature_id = await _create_feature(
        client, workspace, name="结算", revision=target["revision"]
    )
    revision_before = target["revision"] + 1

    picture = base64.b64encode(b"\x89PNG-positive").decode()
    draft_id = "scope-draft-http"
    await _seed_scope_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        branch_info=target,
        draft_id=draft_id,
        scopes=[
            {
                "feature_id": feature_id,
                "scope_status": "postponed",
                "reason": "排期后移",
                "positive_summary": "减少对账成本",
                "negative_summary": "需要额外对账任务",
                "positive_picture_base64": picture,
                "negative_picture_base64": None,
                "kano_category": "must_be",
                "kano_category_name": "必备",
            }
        ],
    )

    confirmed = await client.post(
        f"/api/scope_generation_drafts/{draft_id}/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision_before)},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["projectId"] == workspace["project_id"]
    assert body["scopeCount"] == 1

    async with env.factory() as session:
        scopes = (
            await session.execute(
                select(ScopeModel).where(ScopeModel.workspace_id == target["workspace_id"])
            )
        ).scalars().all()
        assert len(scopes) == 1
        scope = scopes[0]
        assert scope.feature_id == feature_id
        assert scope.status == "postponed"
        assert scope.reason == "排期后移"
        assert scope.positive_summary == "减少对账成本"
        assert scope.negative_summary == "需要额外对账任务"
        assert scope.positive_picture == b"\x89PNG-positive"
        assert scope.negative_picture is None
        assert scope.kano_category == "must_be"
        assert scope.kano_category_name == "必备"
        assert scope.confirmation_status == "ai_assumption"
        workspace_row = await session.get(BranchWorkspaceModel, target["workspace_id"])
        assert workspace_row.kano_status == "generated"
        assert workspace_row.model_revision == revision_before + 1

    assert await _scope_counts(env, main_workspace_id) == 0
    assert await _draft_exists(env, draft_id) is False


@pytest.mark.asyncio
async def test_scope_confirm_http_rejects_other_branch_then_writes_target(env):
    """草稿绑定分支 B；在 A 上确认被拒绝且不写入，随后在 B 上确认落到 B。"""
    client = env.make_client()
    user_id = await register(client, "a04-scope-confirm-branch@test.com")
    workspace_a = await provision_workspace(client, name="A04 Scope 分支")
    project_db_id = await _project_db_id(env, workspace_a["project_id"])

    created_branch = await client.post(
        f"/api/projects/{workspace_a['project_id']}/branches",
        json={"name": "scope-target-b"},
    )
    assert created_branch.status_code == 201, created_branch.text
    branch_b_public_id = created_branch.json()["public_id"]
    branch_b = await _branch_info(env, project_db_id, branch_b_public_id)

    feature = await client.post(
        f"/api/projects/{workspace_a['project_id']}/features",
        params={"branch": branch_b_public_id},
        json={"name": "对账", "description": ""},
        headers={"X-Model-Revision": str(branch_b["revision"])},
    )
    assert feature.status_code == 200, feature.text
    feature_id = int(feature.json()["feature_id"])
    branch_b = await _branch_info(env, project_db_id, branch_b_public_id)

    draft_id = "scope-draft-branch-b"
    await _seed_scope_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        branch_info=branch_b,
        draft_id=draft_id,
        scopes=[
            {
                "feature_id": feature_id,
                "scope_status": "current",
                "reason": "目标分支 B",
                "positive_summary": "B 的收益",
                "negative_summary": None,
                "positive_picture_base64": None,
                "negative_picture_base64": None,
                "kano_category": "O",
                "kano_category_name": "一维属性",
            }
        ],
    )

    rejected = await client.post(
        f"/api/scope_generation_drafts/{draft_id}/confirm",
        params={"branch": workspace_a["branch"]},
        headers={"X-Model-Revision": str(branch_b["revision"])},
    )
    assert rejected.status_code == 400, rejected.text
    assert "draft_branch_mismatch" in rejected.text
    assert await _scope_counts(env, branch_b["workspace_id"]) == 0
    assert await _draft_exists(env, draft_id) is True
    branch_b_after_reject = await _branch_info(env, project_db_id, branch_b_public_id)
    assert branch_b_after_reject["revision"] == branch_b["revision"]

    confirmed = await client.post(
        f"/api/scope_generation_drafts/{draft_id}/confirm",
        params={"branch": branch_b_public_id},
        headers={"X-Model-Revision": str(branch_b["revision"])},
    )
    assert confirmed.status_code == 200, confirmed.text
    async with env.factory() as session:
        scope_workspaces = (
            await session.execute(select(ScopeModel.workspace_id))
        ).scalars().all()
        assert scope_workspaces == [branch_b["workspace_id"]]
        scope = await session.scalar(select(ScopeModel))
        assert scope.reason == "目标分支 B"
    assert await _scope_counts(env, branch_b["workspace_id"]) == 1


@pytest.mark.asyncio
async def test_scope_confirm_http_invalid_picture_rolls_back_whole_batch(env):
    client = env.make_client()
    user_id = await register(client, "a04-scope-confirm-invalid@test.com")
    workspace = await provision_workspace(client, name="A04 Scope 回滚")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    target = await _branch_info(env, project_db_id, workspace["branch"])

    first_feature = await _create_feature(
        client, workspace, name="结算", revision=target["revision"]
    )
    second_feature = await _create_feature(
        client, workspace, name="开票", revision=target["revision"] + 1
    )
    target = await _branch_info(env, project_db_id, workspace["branch"])

    draft_id = "scope-draft-invalid-picture"
    await _seed_scope_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        branch_info=target,
        draft_id=draft_id,
        scopes=[
            {
                "feature_id": first_feature,
                "scope_status": "current",
                "reason": "先写入的范围",
                "positive_summary": "有效",
                "negative_summary": None,
                "positive_picture_base64": base64.b64encode(b"ok").decode(),
                "negative_picture_base64": None,
                "kano_category": "must_be",
                "kano_category_name": "必备",
            },
            {
                "feature_id": second_feature,
                "scope_status": "exclude",
                "reason": "图片非法",
                "positive_summary": "将在解码时失败",
                "negative_summary": None,
                "positive_picture_base64": "@@@not-base64@@@",
                "negative_picture_base64": None,
                "kano_category": "attractive",
                "kano_category_name": "魅力",
            },
        ],
    )

    confirmed = await client.post(
        f"/api/scope_generation_drafts/{draft_id}/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(target["revision"])},
    )
    assert confirmed.status_code == 400, confirmed.text
    assert "invalid_picture_base64" in confirmed.text

    assert await _scope_counts(env, target["workspace_id"]) == 0
    target_after = await _branch_info(env, project_db_id, workspace["branch"])
    assert target_after["revision"] == target["revision"]
    assert target_after["kano_status"] != "generated"
    assert await _draft_exists(env, draft_id) is True
    async with env.factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(ScopeModel))
        ) == 0
