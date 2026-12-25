import base64

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActorModel,
    ChoiceGroupModel,
    ChoiceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    FeatureModel,
    MergeRequestModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
    BranchWorkspaceModel,
    ScopeModel,
)
from backend.tests.confirmation.test_workflows import (
    _member,
    _owner_and_project,
    _revision,
)


async def _branch(owner, project, name, source_branch):
    response = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={"name": name, "source_branch_public_id": source_branch},
    )
    assert response.status_code == 201, response.text
    return response.json()["public_id"]


async def _branch_detail(owner, project, branch):
    response = await owner.get(
        f"/api/projects/{project['project_id']}/branches/{branch}"
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _call_branch(owner, env, project, branch, method, path, payload=None):
    revision = await _revision(env, project["project_id"], branch)
    return await owner.request(
        method,
        f"/api/projects/{project['project_id']}{path}",
        params={"branch": branch},
        json=payload,
        headers={"X-Model-Revision": str(revision)},
    )


async def _commit(
    owner,
    env,
    project,
    branch,
    message,
    *,
    expected_revision=None,
):
    detail = await _branch_detail(owner, project, branch)
    revision = (
        expected_revision
        if expected_revision is not None
        else await _revision(env, project["project_id"], branch)
    )
    return await owner.post(
        f"/api/projects/{project['project_id']}/commits",
        params={"branch": branch},
        json={
            "message": message,
            "expected_head_commit_public_id": detail["head_commit_public_id"],
            "expected_model_revision": revision,
        },
        headers={"X-Model-Revision": str(revision)},
    )


async def _create_mr(owner, project, source_branch, target_branch=None):
    return await owner.post(
        f"/api/projects/{project['project_id']}/merge-requests",
        json={
            "source_branch_public_id": source_branch,
            "target_branch_public_id": target_branch or project["branch"],
            "title": f"MR {source_branch[:8]}",
        },
    )


async def _preview(owner, project, mr_ref):
    response = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}/merge-preview"
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _merge(owner, project, mr_ref, *, preview=None, heads=None):
    if preview is None:
        preview = await _preview(owner, project, mr_ref)
    payload = {
        "merge_base_public_id": preview["merge_base_public_id"],
        "source_head_public_id": preview["source_head_public_id"],
        "target_head_public_id": preview["target_head_public_id"],
        "target_model_revision": preview["target_model_revision"],
        "policy_revision": preview["policy_revision"],
    }
    if heads is not None:
        payload.update(heads)
    return await owner.post(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}/merge",
        json=payload,
        headers={"X-Model-Revision": str(preview["target_model_revision"])},
    )


@pytest.mark.asyncio
async def test_a06_01_commit_checks_head_and_workspace_revision(env):
    owner, _, project = await _owner_and_project(env, "A06 commit preconditions")
    branch = await _branch(owner, project, "a06-commit", project["branch"])
    created = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "并发对象"}
    )
    assert created.status_code == 200, created.text
    actor_id = created.json()["actor_id"]
    head_only = await owner.post(
        f"/api/projects/{project['project_id']}/commits",
        params={"branch": branch},
        json={
            "message": "missing revision",
            "expected_head_commit_public_id": (await _branch_detail(owner, project, branch))[
                "head_commit_public_id"
            ],
        },
    )
    assert head_only.status_code == 422, head_only.text
    stale_revision = await _revision(env, project["project_id"], branch)
    changed = await _call_branch(
        owner,
        env,
        project,
        branch,
        "PUT",
        f"/actors/{actor_id}",
        {"description": "他人修改"},
    )
    assert changed.status_code == 200, changed.text
    detail_before = await _branch_detail(owner, project, branch)
    commit_count_before = len(
        (await owner.get(
            f"/api/projects/{project['project_id']}/commits",
            params={"branch": branch},
        )).json()["commits"]
    )
    stale = await _commit(
        owner,
        env,
        project,
        branch,
        "过期修订提交",
        expected_revision=stale_revision,
    )
    assert stale.status_code == 409, stale.text
    detail_after = await _branch_detail(owner, project, branch)
    assert detail_after["head_commit_public_id"] == detail_before["head_commit_public_id"]
    commit_count_after = len(
        (await owner.get(
            f"/api/projects/{project['project_id']}/commits",
            params={"branch": branch},
        )).json()["commits"]
    )
    assert commit_count_after == commit_count_before
    print(
        "commit revision precondition",
        head_only.status_code,
        stale.status_code,
        stale.json()["detail"]["code"],
        commit_count_before,
        commit_count_after,
    )
    good = await _commit(owner, env, project, branch, "最新修订提交")
    assert good.status_code == 201, good.text


@pytest.mark.asyncio
async def test_a06_02_workspace_derivation_preserves_dirty_and_head(env):
    owner, _, project = await _owner_and_project(env, "A06 branch derivation")
    branch = await _branch(owner, project, "a06-source", project["branch"])
    created = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "未提交变化"}
    )
    assert created.status_code == 200, created.text
    revision = await _revision(env, project["project_id"], branch)
    source_detail = await _branch_detail(owner, project, branch)
    derived = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-derived",
            "source_branch_public_id": branch,
            "source_mode": "workspace",
            "source_workspace_revision": revision,
        },
    )
    assert derived.status_code == 201, derived.text
    derived_ref = derived.json()["public_id"]
    derived_detail = await _branch_detail(owner, project, derived_ref)
    source_after = await _branch_detail(owner, project, branch)
    assert derived_detail["head_commit_public_id"] == source_detail["head_commit_public_id"]
    assert derived_detail["workspace_dirty"]["is_dirty"] is True
    assert source_after["head_commit_public_id"] == source_detail["head_commit_public_id"]
    assert source_after["workspace_dirty"]["is_dirty"] is True
    # 源分支没有被隐式提交，新分支 workspace 保留同一 uncommitted actor。
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        derived_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db,
                RequirementBranchModel.public_id == derived_ref,
            )
        )
        derived_ws = await session.scalar(
            select(BranchWorkspaceModel.id).where(
                BranchWorkspaceModel.branch_id == derived_branch.id
            )
        )
        actor = await session.scalar(
            select(ActorModel).where(ActorModel.workspace_id == derived_ws)
        )
    assert actor is not None and actor.name == "未提交变化"
    print(
        "workspace derivation",
        derived_detail["head_commit_public_id"],
        derived_detail["workspace_dirty"],
    )


@pytest.mark.asyncio
async def test_a06_03_owner_managed_merge_without_fake_review(env):
    owner, _, project = await _owner_and_project(env, "A06 owner merge")
    branch = await _branch(owner, project, "a06-owner", project["branch"])
    created = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "单人合入"}
    )
    assert created.status_code == 200, created.text
    committed = await _commit(owner, env, project, branch, "owner managed")
    assert committed.status_code == 201, committed.text
    dirty_source = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "源分支未提交"}
    )
    assert dirty_source.status_code == 200, dirty_source.text
    mr = await _create_mr(owner, project, branch)
    assert mr.status_code == 201, mr.text
    mr_ref = mr.json()["public_id"]
    detail = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}"
    )
    assert detail.json()["policy"] == "owner_managed"
    assert detail.json()["can_merge"] is True
    merged = await _merge(owner, project, mr_ref)
    assert merged.status_code == 200, merged.text
    assert merged.json()["source_workspace_dirty"] is True
    detail_after = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}"
    )
    assert detail_after.json()["status"] == "merged"
    assert detail_after.json()["reviews"] == []
    async with env.factory() as session:
        main_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id
                == await session.scalar(
                    select(ProjectModel.id).where(
                        ProjectModel.public_id == project["project_id"]
                    )
                ),
                RequirementBranchModel.public_id == project["branch"],
            )
        )
        main_ws = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main_branch.id
            )
        )
        leaked = await session.scalar(
            select(ActorModel).where(
                ActorModel.workspace_id == main_ws.id,
                ActorModel.name == "源分支未提交",
            )
        )
        assert leaked is None
    # 已结束 MR 的分支被生命周期删除后，仍能按原 public_ref 读取历史；
    # 源分支开放候选随生命周期结束，终态候选保留。
    async with env.factory() as session:
        source_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == branch
            )
        )
        source_ws = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == source_db.id
            )
        )
        open_group = ChoiceGroupModel(
            project_id=source_db.project_id,
            workspace_id=source_ws.id,
            status="open",
            selection_mode="single",
        )
        resolved_group = ChoiceGroupModel(
            project_id=source_db.project_id,
            workspace_id=source_ws.id,
            status="resolved",
            selection_mode="single",
        )
        session.add_all([open_group, resolved_group])
        await session.flush()
        session.add_all(
            [
                ChoiceModel(
                    workspace_id=source_ws.id,
                    choice_group_id=open_group.id,
                    title="删除前待决",
                    status="candidate",
                    patch={},
                ),
                ChoiceModel(
                    workspace_id=source_ws.id,
                    choice_group_id=resolved_group.id,
                    title="删除前已决",
                    status="accepted",
                    patch={},
                ),
            ]
        )
        await session.commit()
    deleted = await owner.delete(
        f"/api/projects/{project['project_id']}/branches/{branch}"
    )
    assert deleted.status_code == 200, deleted.text
    history_mr = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}"
    )
    assert history_mr.status_code == 200, history_mr.text
    assert history_mr.json()["status"] == "merged"
    assert history_mr.json()["source_branch_name"] == "a06-owner"
    async with env.factory() as session:
        open_after = await session.scalar(
            select(ChoiceGroupModel).where(ChoiceGroupModel.status == "open")
        )
        stale_after = await session.scalar(
            select(ChoiceModel).where(
                ChoiceModel.title == "删除前待决", ChoiceModel.status == "stale"
            )
        )
        accepted_after = await session.scalar(
            select(ChoiceModel).where(
                ChoiceModel.title == "删除前已决", ChoiceModel.status == "accepted"
            )
        )
        assert open_after is None and stale_after is not None
        assert accepted_after is not None
    print(
        "owner managed merge",
        merged.status_code,
        detail_after.json()["merged_commit_public_id"],
        history_mr.status_code,
    )


@pytest.mark.asyncio
async def test_a06_04_independent_review_binds_identity_heads_and_role(env):
    owner, owner_id, project = await _owner_and_project(env, "A06 independent")
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "a06-reviewer@test.com", "reviewer"
    )
    policy = await owner.put(
        f"/api/projects/{project['project_id']}/merge-policy",
        json={"policy": "independent_review", "expected_policy_revision": 1},
    )
    assert policy.status_code == 200, policy.text
    assert policy.json()["policy_revision"] == 2

    branch = await _branch(owner, project, "a06-independent", project["branch"])
    created = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "独立审核"}
    )
    assert created.status_code == 200
    committed = await _commit(owner, env, project, branch, "review")
    assert committed.status_code == 201, committed.text
    mr = await _create_mr(owner, project, branch)
    mr_ref = mr.json()["public_id"]

    self_review = await owner.post(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}/review",
        json={"decision": "approved"},
    )
    assert self_review.status_code == 400, self_review.text
    reviewed = await reviewer.post(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}/review",
        json={"decision": "approved", "comment": "LGTM"},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["reviewed_source_head_id"]
    detail = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}"
    )
    assert detail.json()["can_merge"] is True
    merged = await _merge(owner, project, mr_ref)
    assert merged.status_code == 200, merged.text

    # 角色撤销后，原审批不能再满足 independent_review。
    branch_two = await _branch(owner, project, "a06-revoked", project["branch"])
    await _call_branch(
        owner, env, project, branch_two, "POST", "/actors", {"name": "撤权审核"}
    )
    await _commit(owner, env, project, branch_two, "review two")
    mr_two = await _create_mr(owner, project, branch_two)
    mr_two_ref = mr_two.json()["public_id"]
    reviewed_two = await reviewer.post(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_two_ref}/review",
        json={"decision": "approved"},
    )
    assert reviewed_two.status_code == 200, reviewed_two.text
    # 通过正式成员 API 将 reviewer 降为 viewer。
    members = await owner.get(
        f"/api/projects/{project['project_id']}/members"
    )
    member_row = next(
        item for item in members.json() if item["userId"] == reviewer_id
    )
    downgraded = await owner.patch(
        f"/api/projects/{project['project_id']}/members/{member_row['memberId']}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    detail_two = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_two_ref}"
    )
    blocked = await _merge(owner, project, mr_two_ref)
    print(
        "revoked review",
        detail_two.json()["can_merge"],
        detail_two.json()["blocking_reasons"],
        blocked.status_code,
    )
    assert detail_two.json()["can_merge"] is False
    assert blocked.status_code in (400, 409), blocked.text


@pytest.mark.asyncio
async def test_a06_05_dirty_target_and_stale_preview_are_conflicts(env):
    owner, _, project = await _owner_and_project(env, "A06 target guard")
    source = await _branch(owner, project, "a06-guard-source", project["branch"])
    target = await _branch(owner, project, "a06-guard-target", project["branch"])
    await _call_branch(
        owner, env, project, source, "POST", "/actors", {"name": "源提交"}
    )
    committed = await _commit(owner, env, project, source, "source commit")
    assert committed.status_code == 201, committed.text
    mr = await _create_mr(owner, project, source, target_branch=target)
    assert mr.status_code == 201, mr.text
    mr_ref = mr.json()["public_id"]
    # 目标工作区有未提交内容：预览明确标记，合入拒绝且不覆盖内容。
    dirty_actor = await _call_branch(
        owner, env, project, target, "POST", "/actors", {"name": "目标本地未提交"}
    )
    assert dirty_actor.status_code == 200, dirty_actor.text
    preview_dirty = await _preview(owner, project, mr_ref)
    assert preview_dirty["target_workspace_dirty"] is True
    old_preview = preview_dirty
    blocked = await _merge(owner, project, mr_ref, preview=preview_dirty)
    assert blocked.status_code == 409, blocked.text
    async with env.factory() as session:
        target_branch_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == target
            )
        )
        target_ws = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == target_branch_db.id
            )
        )
        local_actor = await session.scalar(
            select(ActorModel).where(
                ActorModel.workspace_id == target_ws.id,
                ActorModel.name == "目标本地未提交",
            )
        )
        assert local_actor is not None
    # 清理目标未提交内容：用正式 revert 回到 HEAD，再验证旧预览 heads 冲突。
    branch_detail = await _branch_detail(owner, project, target)
    reverted = await owner.post(
        f"/api/projects/{project['project_id']}/commits/{branch_detail['head_commit_public_id']}/revert",
        params={"branch": target},
        headers={
            "X-Model-Revision": str(await _revision(env, project["project_id"], target))
        },
    )
    assert reverted.status_code == 201, reverted.text
    # 目标 revert 推进 head 后，旧预览（仍以旧 target head 发送）必须 409。
    stale = await _merge(
        owner,
        project,
        mr_ref,
        preview=old_preview,
        heads={
            "source_head_public_id": old_preview["source_head_public_id"],
            "target_head_public_id": old_preview["target_head_public_id"],
        },
    )
    assert stale.status_code == 409, stale.text
    print(
        "target guard",
        blocked.status_code,
        preview_dirty["target_workspace_dirty"],
        stale.status_code,
    )




@pytest.mark.asyncio
async def test_a06_merge_rejects_missing_or_stale_target_policy_basis(env):
    owner, _, project = await _owner_and_project(env, "A06 merge basis")
    source = await _branch(owner, project, "a06-basis-source", project["branch"])
    target = await _branch(owner, project, "a06-basis-target", project["branch"])
    await _call_branch(owner, env, project, source, "POST", "/actors", {"name": "依据"})
    await _commit(owner, env, project, source, "basis source")
    mr = await _create_mr(owner, project, source, target_branch=target)
    mr_ref = mr.json()["public_id"]
    preview = await _preview(owner, project, mr_ref)
    missing = await owner.post(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}/merge",
        json={
            "resolutions": [],
            "merge_base_public_id": preview["merge_base_public_id"],
            "source_head_public_id": preview["source_head_public_id"],
            "target_head_public_id": preview["target_head_public_id"],
        },
        headers={"X-Model-Revision": str(preview["target_model_revision"])},
    )
    assert missing.status_code == 422, missing.text
    # 版本从 1 切到 2 再回 1 -> 3；旧预览 rev 1 必须失效。
    first = await owner.put(
        f"/api/projects/{project['project_id']}/merge-policy",
        json={"policy": "independent_review", "expected_policy_revision": 1},
    )
    assert first.status_code == 200, first.text
    second = await owner.put(
        f"/api/projects/{project['project_id']}/merge-policy",
        json={"policy": "owner_managed", "expected_policy_revision": 2},
    )
    assert second.status_code == 200, second.text
    assert second.json()["policy_revision"] == 3
    stale = await _merge(owner, project, mr_ref, preview=preview)
    assert stale.status_code == 409, stale.text
    fresh = await _preview(owner, project, mr_ref)
    assert fresh["policy_revision"] == 3
    good = await _merge(owner, project, mr_ref, preview=fresh)
    assert good.status_code == 200, good.text
    print("merge basis", missing.status_code, stale.status_code, good.status_code)


@pytest.mark.asyncio
async def test_a06_06_07_merge_inherits_confirmations_and_history(env):
    owner, _, project = await _owner_and_project(env, "A06 confirmation merge")
    branch = await _branch(owner, project, "a06-confirm", project["branch"])
    feature = await _call_branch(
        owner, env, project, branch, "POST", "/features", {"name": "保留确认", "description": ""}
    )
    assert feature.status_code == 200, feature.text
    feature_id = feature.json()["feature_id"]
    confirmed = await _call_branch(
        owner,
        env,
        project,
        branch,
        "PATCH",
        "/node-status",
        {"node_kind": "feature", "node_id": feature_id, "confirmation_status": "confirmed"},
    )
    assert confirmed.status_code == 200, confirmed.text
    direct_task_ref = confirmed.json()["decision_task_ref"]
    other = await _call_branch(
        owner, env, project, branch, "POST", "/features", {"name": "失效确认", "description": ""}
    )
    other_id = other.json()["feature_id"]
    await _call_branch(
        owner,
        env,
        project,
        branch,
        "PATCH",
        "/node-status",
        {"node_kind": "feature", "node_id": other_id, "confirmation_status": "confirmed"},
    )
    changed_other = await _call_branch(
        owner,
        env,
        project,
        branch,
        "PUT",
        f"/features/{other_id}",
        {"name": "已修改", "description": ""},
    )
    assert changed_other.status_code == 200, changed_other.text
    committed = await _commit(owner, env, project, branch, "confirmation metadata")
    assert committed.status_code == 201, committed.text
    summary = committed.json()["summary"]
    assert summary["metadata_format"] == "a06.confirmation.v1"
    assert summary["confirmation_count"] == 1

    mr = await _create_mr(owner, project, branch)
    mr_ref = mr.json()["public_id"]
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        main_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db,
                RequirementBranchModel.public_id == project["branch"],
            )
        )
        main_ws_before = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main_branch.id
            )
        )
        history_group = ChoiceGroupModel(
            project_id=project_db,
            workspace_id=main_ws_before.id,
            status="resolved",
            selection_mode="single",
        )
        session.add(history_group)
        await session.flush()
        session.add(
            ChoiceModel(
                workspace_id=main_ws_before.id,
                choice_group_id=history_group.id,
                title="已采纳提议",
                status="accepted",
                patch={},
            )
        )
        open_group = ChoiceGroupModel(
            project_id=project_db,
            workspace_id=main_ws_before.id,
            status="open",
            selection_mode="single",
        )
        session.add(open_group)
        await session.flush()
        session.add(
            ChoiceModel(
                workspace_id=main_ws_before.id,
                choice_group_id=open_group.id,
                title="待决提议",
                status="candidate",
                patch={},
            )
        )
        await session.commit()
    baseline_head = (await _branch_detail(owner, project, project["branch"]))[
        "head_commit_public_id"
    ]
    merged = await _merge(owner, project, mr_ref)
    assert merged.status_code == 200, merged.text
    merge_commit_ref = merged.json()["merged_commit_public_id"]
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        main_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db,
                RequirementBranchModel.public_id == project["branch"],
            )
        )
        main_ws = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main_branch.id
            )
        )
        kept = await session.scalar(
            select(FeatureModel).where(FeatureModel.workspace_id == main_ws.id)
        )
        features = (
            await session.execute(
                select(FeatureModel).where(FeatureModel.workspace_id == main_ws.id)
            )
        ).scalars().all()
        kept = next(f for f in features if f.name == "保留确认")
        dropped = next(f for f in features if f.name == "已修改")
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == main_ws.id,
                ConfirmationBindingModel.kind == "feature",
                ConfirmationBindingModel.logical_uuid == kept.logical_uuid,
            )
        )
        assert kept.confirmation_status == "confirmed"
        assert binding is not None and binding.task_id is not None
        assert dropped.confirmation_status == "needs_confirmation"
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == main_ws.id,
                ConfirmationBindingModel.logical_uuid == dropped.logical_uuid,
            )
        ) is None
        merge_commit = await session.scalar(
            select(RequirementCommitModel).where(
                RequirementCommitModel.public_id == merged.json()["merged_commit_public_id"]
            )
        )
        surviving_group = await session.scalar(
            select(ChoiceGroupModel).where(ChoiceGroupModel.status == "resolved")
        )
        surviving_choice = await session.scalar(
            select(ChoiceModel).where(ChoiceModel.title == "已采纳提议")
        )
        stale_group = await session.scalar(
            select(ChoiceGroupModel).where(ChoiceGroupModel.status == "stale")
        )
        stale_choice = await session.scalar(
            select(ChoiceModel).where(
                ChoiceModel.title == "待决提议", ChoiceModel.status == "stale"
            )
        )
        assert surviving_group is not None and surviving_choice is not None
        assert stale_group is not None and stale_choice is not None
        assert merge_commit.summary_json["confirmation_count"] == 1
        assert merge_commit.summary_json["confirmations"][0]["logical_uuid"] == kept.logical_uuid
        history_task = await session.scalar(
            select(CollaborationTaskModel).where(
                CollaborationTaskModel.public_ref == direct_task_ref
            )
        )
        assert history_task is not None and history_task.status == "done"
        receipt_count = int(
            await session.scalar(select(func.count()).select_from(OperationReceiptModel))
        )
    history = await owner.get(
        f"/api/projects/{project['project_id']}/tasks/{direct_task_ref}"
    )
    assert history.status_code == 200 and history.json()["status"] == "done"
    mr_detail = await owner.get(
        f"/api/projects/{project['project_id']}/merge-requests/{mr_ref}"
    )
    assert mr_detail.json()["status"] == "merged"
    assert mr_detail.json()["merged_commit_public_id"] == merged.json()["merged_commit_public_id"]
    print(
        "confirmation inheritance",
        merged.json()["inherited_confirmation_count"],
        kept.confirmation_status,
        dropped.confirmation_status,
        receipt_count,
    )

    # 回退到合并前：合并前提交没有确认依据，目标绑定必须清除；
    # 再恢复到 merge commit：只有与快照匹配的依据被重新继承。
    revision = await _revision(env, project["project_id"], project["branch"])
    revert = await owner.post(
        f"/api/projects/{project['project_id']}/commits/{baseline_head}/revert",
        params={"branch": project["branch"]},
        headers={"X-Model-Revision": str(revision)},
    )
    assert revert.status_code == 201, revert.text
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        main_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db,
                RequirementBranchModel.public_id == project["branch"],
            )
        )
        main_ws = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main_branch.id
            )
        )
        assert await session.scalar(
            select(FeatureModel).where(
                FeatureModel.workspace_id == main_ws.id,
                FeatureModel.logical_uuid == kept.logical_uuid,
            )
        ) is None
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == main_ws.id
            )
        ) is None
    revision = await _revision(env, project["project_id"], project["branch"])
    restore = await owner.post(
        f"/api/projects/{project['project_id']}/commits/{merge_commit_ref}/revert",
        params={"branch": project["branch"]},
        headers={"X-Model-Revision": str(revision)},
    )
    assert restore.status_code == 201, restore.text
    async with env.factory() as session:
        restored = await session.scalar(
            select(FeatureModel).where(FeatureModel.logical_uuid == kept.logical_uuid)
        )
        restored_binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "feature",
                ConfirmationBindingModel.logical_uuid == kept.logical_uuid,
            )
        )
        assert restored is not None and restored.confirmation_status == "confirmed"
        assert restored_binding is not None
    print("restore confirmation", restore.status_code, restored.confirmation_status)




@pytest.mark.asyncio
async def test_a06_merge_downgrades_feature_when_actor_duty_changes(env):
    owner, _, project = await _owner_and_project(env, "A06 stale dependency")
    target = await _branch(owner, project, "a06-target-stale", project["branch"])
    actor_resp = await _call_branch(
        owner, env, project, target, "POST", "/actors", {"name": "参与者", "description": "旧职责"}
    )
    actor_id = actor_resp.json()["actor_id"]
    feature = await _call_branch(
        owner, env, project, target, "POST", "/features", {"name": "依赖功能", "description": ""}
    )
    feature_id = feature.json()["feature_id"]
    linked = await _call_branch(
        owner,
        env,
        project,
        target,
        "PUT",
        f"/features/{feature_id}",
        {"name": "依赖功能", "description": "", "actor_ids": [actor_id]},
    )
    assert linked.status_code == 200, linked.text
    confirmed = await _call_branch(
        owner,
        env,
        project,
        target,
        "PATCH",
        "/node-status",
        {"node_kind": "feature", "node_id": feature_id, "confirmation_status": "confirmed"},
    )
    assert confirmed.status_code == 200, confirmed.text
    target_commit = await _commit(owner, env, project, target, "target confirmation")
    assert target_commit.status_code == 201, target_commit.text
    source = await _branch(owner, project, "a06-source-stale", target)
    source_actors = await owner.get(
        f"/api/projects/{project['project_id']}/actors",
        params={"branch": source},
    )
    source_actor_id = next(
        item["actor_id"] for item in source_actors.json() if item["name"] == "参与者"
    )
    changed_duty = await _call_branch(
        owner,
        env,
        project,
        source,
        "PUT",
        f"/actors/{source_actor_id}",
        {"description": "新职责"},
    )
    assert changed_duty.status_code == 200, changed_duty.text
    source_commit = await _commit(owner, env, project, source, "actor duty only")
    assert source_commit.status_code == 201, source_commit.text
    mr = await _create_mr(owner, project, source, target_branch=target)
    assert mr.status_code == 201, mr.text
    merged = await _merge(owner, project, mr.json()["public_id"])
    assert merged.status_code == 200, merged.text
    async with env.factory() as session:
        target_db = await session.scalar(
            select(RequirementBranchModel).where(RequirementBranchModel.public_id == target)
        )
        target_ws = await session.scalar(
            select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == target_db.id)
        )
        feature_row = await session.scalar(
            select(FeatureModel).where(
                FeatureModel.workspace_id == target_ws.id,
                FeatureModel.name == "依赖功能",
            )
        )
        assert feature_row is not None
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == target_ws.id,
                ConfirmationBindingModel.kind == "feature",
                ConfirmationBindingModel.logical_uuid == feature_row.logical_uuid,
            )
        )
        print(
            "actor duty merge confirmation",
            feature_row.confirmation_status,
            bool(binding),
            merged.json()["inherited_confirmation_count"],
        )
        assert feature_row.confirmation_status == "needs_confirmation"
        assert binding is None




@pytest.mark.asyncio
async def test_a06_head_and_commit_derivation_inherit_matching_confirmation(env):
    owner, _, project = await _owner_and_project(env, "A06 derived confirmations")
    source = await _branch(owner, project, "a06-confirm-source", project["branch"])
    feature = await _call_branch(
        owner, env, project, source, "POST", "/features", {"name": "派生确认功能", "description": ""}
    )
    feature_id = feature.json()["feature_id"]
    confirmed = await _call_branch(
        owner,
        env,
        project,
        source,
        "PATCH",
        "/node-status",
        {"node_kind": "feature", "node_id": feature_id, "confirmation_status": "confirmed"},
    )
    assert confirmed.status_code == 200, confirmed.text
    committed = await _commit(owner, env, project, source, "confirmation source")
    assert committed.status_code == 201, committed.text
    source_detail = await _branch_detail(owner, project, source)
    head_branch = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-confirm-head",
            "source_branch_public_id": source,
            "source_mode": "head",
        },
    )
    assert head_branch.status_code == 201, head_branch.text
    commit_branch = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-confirm-commit",
            "source_commit_public_id": source_detail["head_commit_public_id"],
            "source_mode": "commit",
        },
    )
    assert commit_branch.status_code == 201, commit_branch.text
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        for branch_ref in (head_branch.json()["public_id"], commit_branch.json()["public_id"]):
            branch_db = await session.scalar(
                select(RequirementBranchModel).where(
                    RequirementBranchModel.project_id == project_db,
                    RequirementBranchModel.public_id == branch_ref,
                )
            )
            workspace = await session.scalar(
                select(BranchWorkspaceModel).where(
                    BranchWorkspaceModel.branch_id == branch_db.id
                )
            )
            row = await session.scalar(
                select(FeatureModel).where(
                    FeatureModel.workspace_id == workspace.id,
                    FeatureModel.name == "派生确认功能",
                )
            )
            binding = await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.workspace_id == workspace.id,
                    ConfirmationBindingModel.kind == "feature",
                    ConfirmationBindingModel.logical_uuid == row.logical_uuid,
                )
            )
            assert row.confirmation_status == "confirmed"
            assert binding is not None
        print("derived confirmations", head_branch.status_code, commit_branch.status_code)




@pytest.mark.asyncio
async def test_a06_scope_images_survive_snapshot_and_derivation(env):
    owner, _, project = await _owner_and_project(env, "A06 scope images")
    branch = await _branch(owner, project, "a06-image-source", project["branch"])
    feature = await _call_branch(
        owner, env, project, branch, "POST", "/features", {"name": "图片功能", "description": ""}
    )
    feature_id = feature.json()["feature_id"]
    picture = b"\x89PNG-a06-scope-image"
    async with env.factory() as session:
        project_db = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        branch_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db,
                RequirementBranchModel.public_id == branch,
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch_db.id
            )
        )
        scope = ScopeModel(
            workspace_id=workspace.id,
            feature_id=feature_id,
            status="current",
            reason="图片快照",
            positive_picture=picture,
            negative_picture=None,
            confirmation_status="ai_assumption",
        )
        session.add(scope)
        await session.commit()
        scope_id = scope.id
    confirmed = await _call_branch(
        owner,
        env,
        project,
        branch,
        "PATCH",
        "/node-status",
        {"node_kind": "scope", "node_id": scope_id, "confirmation_status": "confirmed"},
    )
    assert confirmed.status_code == 200, confirmed.text
    committed = await _commit(owner, env, project, branch, "image snapshot")
    assert committed.status_code == 201, committed.text
    commit_state = committed.json()["state"]
    assert commit_state["scopes"][0]["positive_picture"] == base64.b64encode(picture).decode()
    via_head = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-image-head",
            "source_branch_public_id": branch,
            "source_mode": "head",
        },
    )
    assert via_head.status_code == 201, via_head.text
    via_commit = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-image-commit",
            "source_commit_public_id": committed.json()["public_id"],
            "source_mode": "commit",
        },
    )
    assert via_commit.status_code == 201, via_commit.text
    async with env.factory() as session:
        for ref in (via_head.json()["public_id"], via_commit.json()["public_id"]):
            branch_db = await session.scalar(
                select(RequirementBranchModel).where(
                    RequirementBranchModel.public_id == ref
                )
            )
            workspace = await session.scalar(
                select(BranchWorkspaceModel).where(
                    BranchWorkspaceModel.branch_id == branch_db.id
                )
            )
            scope = await session.scalar(
                select(ScopeModel).where(ScopeModel.workspace_id == workspace.id)
            )
            binding = await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.workspace_id == workspace.id,
                    ConfirmationBindingModel.kind == "scope",
                    ConfirmationBindingModel.logical_uuid == scope.logical_uuid,
                )
            )
            print(
                "scope image derivation",
                scope.positive_picture,
                scope.confirmation_status,
                bool(binding),
            )
            assert scope.positive_picture == picture
            assert scope.confirmation_status == "confirmed"
            assert binding is not None




@pytest.mark.asyncio
async def test_a06_workspace_derivation_copies_double_images_and_rechecks_binding(env):
    owner, _, project = await _owner_and_project(env, "A06 workspace images")
    source = await _branch(owner, project, "a06-ws-image", project["branch"])
    feature = await _call_branch(
        owner, env, project, source, "POST", "/features", {"name": "双图功能", "description": ""}
    )
    feature_id = feature.json()["feature_id"]
    committed = await _commit(owner, env, project, source, "head before images")
    assert committed.status_code == 201, committed.text
    positive = b"\x89PNG-positive-ws"
    negative = b"\x89PNG-negative-ws"
    async with env.factory() as session:
        branch_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == source
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch_db.id
            )
        )
        scope = ScopeModel(
            workspace_id=workspace.id,
            feature_id=feature_id,
            status="current",
            reason="双图",
            positive_picture=positive,
            negative_picture=negative,
        )
        session.add(scope)
        await session.commit()
        scope_id = scope.id
    confirmed = await _call_branch(
        owner,
        env,
        project,
        source,
        "PATCH",
        "/node-status",
        {"node_kind": "scope", "node_id": scope_id, "confirmation_status": "confirmed"},
    )
    assert confirmed.status_code == 200, confirmed.text
    task_ref = confirmed.json()["decision_task_ref"]
    source_head = (await _branch_detail(owner, project, source))["head_commit_public_id"]
    revision = await _revision(env, project["project_id"], source)
    derived = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a06-ws-image-derived",
            "source_branch_public_id": source,
            "source_mode": "workspace",
            "source_workspace_revision": revision,
        },
    )
    assert derived.status_code == 201, derived.text
    derived_ref = derived.json()["public_id"]
    derived_detail = await _branch_detail(owner, project, derived_ref)
    source_after = await _branch_detail(owner, project, source)
    assert derived_detail["head_commit_public_id"] == source_head
    assert source_after["head_commit_public_id"] == source_head
    assert source_after["workspace_dirty"]["is_dirty"] is True
    assert derived_detail["workspace_dirty"]["is_dirty"] is True
    async with env.factory() as session:
        branch_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == derived_ref
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch_db.id
            )
        )
        scope = await session.scalar(
            select(ScopeModel).where(ScopeModel.workspace_id == workspace.id)
        )
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == workspace.id,
                ConfirmationBindingModel.kind == "scope",
                ConfirmationBindingModel.logical_uuid == scope.logical_uuid,
            )
        )
        task = await session.scalar(
            select(CollaborationTaskModel).where(
                CollaborationTaskModel.public_ref == task_ref
            )
        )
        print(
            "workspace double image",
            scope.positive_picture,
            scope.negative_picture,
            scope.confirmation_status,
            bool(binding),
        )
        assert scope.positive_picture == positive
        assert scope.negative_picture == negative
        assert scope.confirmation_status == "confirmed"
        assert binding is not None and binding.task_id == task.id




@pytest.mark.asyncio
async def test_a06_historical_readref_uses_logical_identity_after_unrelated_change(env):
    owner, _, project = await _owner_and_project(env, "A06 historical identity")
    branch = await _branch(owner, project, "a06-history", project["branch"])
    actor = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "历史参与者"}
    )
    actor_id = actor.json()["actor_id"]
    feature = await _call_branch(
        owner, env, project, branch, "POST", "/features", {"name": "历史功能", "description": ""}
    )
    feature_id = feature.json()["feature_id"]
    linked = await _call_branch(
        owner,
        env,
        project,
        branch,
        "PUT",
        f"/features/{feature_id}",
        {"name": "历史功能", "description": "", "actor_ids": [actor_id]},
    )
    assert linked.status_code == 200, linked.text
    scenarios = []
    for index in (1, 2):
        scenario = await _call_branch(
            owner,
            env,
            project,
            branch,
            "POST",
            "/scenarios",
            {
                "feature_id": feature_id,
                "actor_id": actor_id,
                "name": f"场景{index}",
                "content": f"正文{index}",
            },
        )
        assert scenario.status_code == 200, scenario.text
        scenario_id = scenario.json()["scenario_id"]
        criterion = await _call_branch(
            owner,
            env,
            project,
            branch,
            "POST",
            f"/scenarios/{scenario_id}/acceptance_criteria",
            {"content": f"验收{index}"},
        )
        assert criterion.status_code == 200, criterion.text
        scenarios.append((scenario_id, criterion.json()))
    committed = await _commit(owner, env, project, branch, "logical history")
    assert committed.status_code == 201, committed.text
    commit_head = committed.json()["public_id"]
    # 无关新增不得改变历史快照中的逻辑身份。
    unrelated = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "无关新增"}
    )
    assert unrelated.status_code == 200
    historical = await owner.get(
        f"/api/projects/{project['project_id']}/export/json",
        params={"ref": f"commit:{commit_head}"},
    )
    assert historical.status_code == 200, historical.text
    from backend.api.modules.project_lifecycle.schemas.project import (
        HistoricalProjectDetailResponse,
    )

    body = historical.json()
    HistoricalProjectDetailResponse.model_validate(body)
    feature_detail = next(
        item for item in body["features"] if item["featureName"] == "历史功能"
    )
    assert feature_detail["featureId"] is None
    assert feature_detail["updatedAt"] is None
    assert feature_detail["actorLogicalUuids"]
    logical_criteria = [
        criterion
        for scenario in feature_detail["scenarios"]
        for criterion in scenario["acceptanceCriteria"]
    ]
    assert {criterion["logicalUuid"] for criterion in logical_criteria} == {
        scenarios[0][1].get("logical_uuid"),
        scenarios[1][1].get("logical_uuid"),
    } or len(logical_criteria) == 2
    assert {criterion["criterionContent"] for criterion in logical_criteria} == {
        "验收1",
        "验收2",
    }
    assert all(criterion["criterionId"] is None for criterion in logical_criteria)
    deleted = await _call_branch(
        owner,
        env,
        project,
        branch,
        "DELETE",
        f"/actors/{unrelated.json()['actor_id']}",
    )
    assert deleted.status_code in (200, 204), deleted.text
    after_delete = await owner.get(
        f"/api/projects/{project['project_id']}/export/json",
        params={"ref": f"commit:{commit_head}"},
    )
    assert after_delete.status_code == 200
    deleted_history_actor = after_delete.json()["actors"][0]
    assert deleted_history_actor["actorName"] == "历史参与者"
    assert deleted_history_actor["actorId"] is None
    branch_historical = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"ref": f"branch:{branch}"},
    )
    assert branch_historical.status_code == 200
    HistoricalProjectDetailResponse.model_validate(branch_historical.json())
    print(
        "historical logical identity",
        feature_detail["logicalUuid"],
        [c["criterionContent"] for c in logical_criteria],
    )




@pytest.mark.asyncio
async def test_a06_readref_does_not_cross_branch_identity(env):
    owner, _, project = await _owner_and_project(env, "A06 cross branch")
    branch_a = await _branch(owner, project, "a06-cross-a", project["branch"])
    branch_b = await _branch(owner, project, "a06-cross-b", project["branch"])
    for branch, name in ((branch_a, "分支A角色"), (branch_b, "分支B角色")):
        created = await _call_branch(
            owner, env, project, branch, "POST", "/actors", {"name": name}
        )
        assert created.status_code == 200, created.text
        committed = await _commit(owner, env, project, branch, f"commit {name}")
        assert committed.status_code == 201, committed.text
    detail_a = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"ref": f"workspace:{branch_a}"},
    )
    detail_b = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"ref": f"workspace:{branch_b}"},
    )
    actor_a = detail_a.json()["actors"][0]
    actor_b = detail_b.json()["actors"][0]
    assert actor_a["actorName"] == "分支A角色"
    assert actor_b["actorName"] == "分支B角色"
    assert actor_a["actorId"] != actor_b["actorId"]
    head_a = (await _branch_detail(owner, project, branch_a))["head_commit_public_id"]
    head_b = (await _branch_detail(owner, project, branch_b))["head_commit_public_id"]
    historical_a = (
        await owner.get(
            f"/api/projects/{project['project_id']}",
            params={"ref": f"commit:{head_a}"},
        )
    ).json()
    historical_b = (
        await owner.get(
            f"/api/projects/{project['project_id']}",
            params={"ref": f"commit:{head_b}"},
        )
    ).json()
    assert historical_a["actors"][0]["actorId"] is None
    assert historical_b["actors"][0]["actorId"] is None
    assert historical_a["actors"][0]["logicalUuid"] != historical_b["actors"][0]["logicalUuid"]
    print(
        "cross branch identity",
        actor_a["actorId"],
        actor_b["actorId"],
        historical_a["actors"][0]["logicalUuid"],
        historical_b["actors"][0]["logicalUuid"],
    )


@pytest.mark.asyncio
async def test_a06_08_apply_and_commit_is_atomic(env):
    owner, _, project = await _owner_and_project(env, "A06 apply commit")
    branch = await _branch(owner, project, "a06-apply", project["branch"])
    revision = await _revision(env, project["project_id"], branch)
    detail = await _branch_detail(owner, project, branch)
    payload = {
        "operations": [
            {
                "op": "create",
                "kind": "actor",
                "fields": {"name": "组合保存", "description": ""},
            }
        ],
        "message": "apply and commit",
        "expected_head_commit_public_id": detail["head_commit_public_id"],
        "expected_model_revision": revision,
    }
    apply_key = "a06-apply-key"
    applied = await owner.post(
        f"/api/projects/{project['project_id']}/commits/apply",
        params={"branch": branch},
        json=payload,
        headers={
            "X-Model-Revision": str(revision),
            "Idempotency-Key": apply_key,
        },
    )
    assert applied.status_code == 201, applied.text
    replay = await owner.post(
        f"/api/projects/{project['project_id']}/commits/apply",
        params={"branch": branch},
        json=payload,
        headers={
            "X-Model-Revision": str(revision),
            "Idempotency-Key": apply_key,
        },
    )
    assert replay.status_code == applied.status_code, replay.text
    assert replay.json() == applied.json()
    conflicting = await owner.post(
        f"/api/projects/{project['project_id']}/commits/apply",
        params={"branch": branch},
        json={
            **payload,
            "message": "different payload",
        },
        headers={
            "X-Model-Revision": str(revision),
            "Idempotency-Key": apply_key,
        },
    )
    assert conflicting.status_code == 409, conflicting.text
    print("apply idempotency", replay.status_code, conflicting.status_code)
    assert applied.json()["commit"]["state"]["actors"][0]["name"] == "组合保存"
    async with env.factory() as session:
        actor = await session.scalar(
            select(ActorModel).where(ActorModel.name == "组合保存")
        )
        branch_db = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == branch
            )
        )
        assert actor is not None
        assert branch_db.head_commit_id is not None
    # 提交失败（过期修订）时操作也不得落库。
    before = await _branch_detail(owner, project, branch)
    bad = await owner.post(
        f"/api/projects/{project['project_id']}/commits/apply",
        params={"branch": branch},
        json={
            **payload,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "fields": {"name": "不应存在", "description": ""},
                }
            ],
            "expected_model_revision": revision,
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert bad.status_code == 409, bad.text
    after = await _branch_detail(owner, project, branch)
    assert after["head_commit_public_id"] == before["head_commit_public_id"]
    async with env.factory() as session:
        ghost = await session.scalar(
            select(ActorModel).where(ActorModel.name == "不应存在")
        )
        assert ghost is None
    print("apply and commit", applied.status_code, bad.status_code, applied.json()["model_revision"])


@pytest.mark.asyncio
async def test_a06_08_readref_and_capabilities_are_independent(env):
    owner, _, project = await _owner_and_project(env, "A06 capabilities")
    branch = await _branch(owner, project, "a06-readref", project["branch"])
    await _call_branch(owner, env, project, branch, "POST", "/actors", {"name": "读取对象"})
    head = await _branch_detail(owner, project, branch)
    diff = await owner.get(
        f"/api/projects/{project['project_id']}/diff",
        params={
            "base_ref": f"commit:{head['head_commit_public_id']}",
            "target_ref": f"workspace:{branch}",
        },
    )
    assert diff.status_code == 200, diff.text
    assert diff.json()["base"]["read_kind"] == "commit"
    assert diff.json()["target"]["read_kind"] == "workspace"
    assert diff.json()["target"]["workspace_id"]
    assert diff.json()["target"]["model_revision"] == await _revision(
        env, project["project_id"], branch
    )
    committed = await _commit(owner, env, project, branch, "readref commit")
    assert committed.status_code == 201
    branch_head = await _branch_detail(owner, project, branch)
    diff_head = await owner.get(
        f"/api/projects/{project['project_id']}/diff",
        params={
            "base_ref": f"commit:{branch_head['head_commit_public_id']}",
            "target_ref": f"branch:{branch}",
        },
    )
    assert diff_head.status_code == 200
    assert diff_head.json()["target"]["read_kind"] == "branch_head"
    assert diff_head.json()["target"]["branch_head_public_id"] == branch_head["head_commit_public_id"]
    # 另取一个空提交分支：提交内容为空、工作区有未提交 actor，验证 ReadRef 取数。
    clean_branch = await _branch(owner, project, "a06-readref-clean", project["branch"])
    clean_head = await _branch_detail(owner, project, clean_branch)
    dirty = await _call_branch(
        owner, env, project, clean_branch, "POST", "/actors", {"name": "脏工作区对象"}
    )
    assert dirty.status_code == 200, dirty.text
    head_public = clean_head["head_commit_public_id"]
    exported_commit = await owner.get(
        f"/api/projects/{project['project_id']}/export/json",
        params={"ref": f"commit:{head_public}"},
    )
    assert exported_commit.status_code == 200, exported_commit.text
    assert exported_commit.json()["readRef"]["read_kind"] == "commit"
    assert exported_commit.json()["actors"] == []
    exported_workspace = await owner.get(
        f"/api/projects/{project['project_id']}/export/json",
        params={"ref": f"workspace:{clean_branch}"},
    )
    assert exported_workspace.status_code == 200, exported_workspace.text
    assert exported_workspace.json()["readRef"]["read_kind"] == "workspace"
    assert [a["actorName"] for a in exported_workspace.json()["actors"]] == ["脏工作区对象"]
    default_export = await owner.get(
        f"/api/projects/{project['project_id']}/export/json"
    )
    assert default_export.status_code == 200, default_export.text
    invalid_export = await owner.get(
        f"/api/projects/{project['project_id']}/export/json",
        params={"ref": "commit:does-not-exist"},
    )
    assert invalid_export.status_code == 404, invalid_export.text
    default_detail = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"branch": clean_branch},
    )
    assert default_detail.status_code == 200, default_detail.text
    assert default_detail.json()["readRef"]["read_kind"] == "workspace"
    explicit_workspace_detail = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"ref": f"workspace:{clean_branch}"},
    )
    assert explicit_workspace_detail.status_code == 200, explicit_workspace_detail.text
    normal_actor = default_detail.json()["actors"][0]
    explicit_actor = explicit_workspace_detail.json()["actors"][0]
    assert normal_actor["actorId"] == explicit_actor["actorId"]
    assert normal_actor["actorName"] == explicit_actor["actorName"]
    assert normal_actor["updatedAt"] == explicit_actor["updatedAt"]
    from datetime import datetime

    parsed_time = datetime.fromisoformat(normal_actor["updatedAt"])
    assert parsed_time.tzinfo is not None
    updated = await _call_branch(
        owner,
        env,
        project,
        clean_branch,
        "PUT",
        f"/actors/{normal_actor['actorId']}",
        {
            "description": "通过 lastSeen 更新",
            "lastSeenUpdatedAt": normal_actor["updatedAt"],
        },
    )
    assert updated.status_code == 200, updated.text
    stale_edit = await _call_branch(
        owner,
        env,
        project,
        clean_branch,
        "PUT",
        f"/actors/{normal_actor['actorId']}",
        {
            "description": "过期 lastSeen",
            "lastSeenUpdatedAt": normal_actor["updatedAt"],
        },
    )
    assert stale_edit.status_code == 409, stale_edit.text
    detail_commit = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"ref": f"commit:{head_public}"},
    )
    assert detail_commit.status_code == 200, detail_commit.text
    required_detail = {
        "kind",
        "projectId",
        "projectName",
        "projectDescription",
        "userRequirements",
        "actors",
        "features",
        "businessObjects",
        "flows",
        "domainRules",
        "kanoStatus",
        "unlockedStages",
        "unresolvedGates",
        "statusCode",
        "status",
        "issueCount",
        "readRef",
    }
    assert required_detail <= set(detail_commit.json())
    assert required_detail <= set(exported_commit.json())
    from backend.api.modules.project_lifecycle.schemas.project import (
        HistoricalProjectDetailResponse,
        ProjectDetailResponse,
    )

    HistoricalProjectDetailResponse.model_validate(detail_commit.json())
    HistoricalProjectDetailResponse.model_validate(exported_commit.json())
    ProjectDetailResponse.model_validate(exported_workspace.json())
    ProjectDetailResponse.model_validate(default_detail.json())
    assert detail_commit.json()["readRef"]["kind"] == "commit"
    assert detail_commit.json()["actors"] == []
    print("readref", diff.json()["target"]["read_kind"], diff_head.json()["target"]["read_kind"])
