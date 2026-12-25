import base64

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    FeatureModel,
    FlowStepModel,
    ProjectMemberModel,
    ProjectModel,
    OperationReceiptModel,
    AuditLogModel,
    ActivityEventModel,
    RequirementBranchModel,
    RuleLinkModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.generation_and_candidates.test_scope_confirm_http import (
    _branch_info,
    _project_db_id,
    _seed_scope_draft,
)
from backend.tests.confirmation.test_workflows import (
    _create_actor,
    _create_task,
    _decide,
    _member,
    _owner_and_project,
    _revision,
)


async def _call(env, client, work, method, path, payload=None, headers=None):
    revision = await _revision(env, work["project_id"], work["branch"])
    return await client.request(
        method,
        f"/api/projects/{work['project_id']}{path}",
        params={"branch": work["branch"]},
        json=payload,
        headers={"X-Model-Revision": str(revision), **(headers or {})},
    )


async def _scope(env, workspace_id, feature_id):
    async with env.factory() as session:
        return await session.scalar(
            select(ScopeModel).where(
                ScopeModel.workspace_id == workspace_id,
                ScopeModel.feature_id == feature_id,
            )
        )


async def _all_state(env, workspace_id):
    models = (
        CollaborationTaskModel,
        ConfirmationBindingModel,
        AuditLogModel,
        ActivityEventModel,
        OperationReceiptModel,
    )
    async with env.factory() as session:
        counts = [
            int(await session.scalar(select(func.count()).select_from(model)))
            for model in models
        ]
        revision = int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )
    return {"counts": counts, "revision": revision}


async def _workspace_for_branch(env, work):
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == work["project_id"])
        )
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.id)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
                )
                .where(
                    RequirementBranchModel.project_id == project_db_id,
                    RequirementBranchModel.public_id == work["branch"],
                )
            )
        )


async def _binding(env, kind, logical_uuid):
    async with env.factory() as session:
        return await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == kind,
                ConfirmationBindingModel.logical_uuid == logical_uuid,
            )
        )


@pytest.mark.asyncio
async def test_scope_images_are_stable_for_direct_and_assigned_decisions(env):
    owner, owner_id, work = await _owner_and_project(env, "A05 review3 images")
    feature = await _call(
        env, owner, work, "POST", "/features", {"name": "图片范围", "description": ""}
    )
    assert feature.is_success, feature.text
    feature_id = feature.json()["feature_id"]
    project_db_id = await _project_db_id(env, work["project_id"])
    target = await _branch_info(env, project_db_id, work["branch"])
    positive = base64.b64encode(b"\x89PNG-positive").decode()
    negative = base64.b64encode(b"\x89PNG-negative").decode()

    def draft(draft_id, picture, *, valid=True):
        return _seed_scope_draft(
            env,
            owner_user_id=owner_id,
            project_db_id=project_db_id,
            branch_info=target,
            draft_id=draft_id,
            scopes=[
                {
                    "feature_id": feature_id,
                    "scope_status": "current",
                    "reason": "图片指纹",
                    "positive_summary": "正向",
                    "negative_summary": "负向",
                    "positive_picture_base64": picture if valid else "not base64!",
                    "negative_picture_base64": None,
                    "kano_category": "must_be",
                    "kano_category_name": "必备",
                }
            ],
        )

    await draft("scope-image-1", positive)
    confirmed = await owner.post(
        "/api/scope_generation_drafts/scope-image-1/confirm",
        params={"branch": work["branch"]},
        headers={"X-Model-Revision": str(await _revision(env, work["project_id"], work["branch"]))},
    )
    assert confirmed.status_code == 200, confirmed.text
    scope = await _scope(env, target["workspace_id"], feature_id)
    print("scope draft image confirmed", confirmed.status_code, scope.id, scope.positive_picture)
    assert scope.positive_picture == b"\x89PNG-positive"

    direct = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {
            "node_kind": "scope",
            "node_id": scope.id,
            "confirmation_status": "confirmed",
        },
    )
    assert direct.status_code == 200, direct.text
    direct_task_id = direct.json()["decision_task_id"]
    async with env.factory() as session:
        direct_task = await session.get(CollaborationTaskModel, direct_task_id)
        assert direct_task.content_snapshot["positive_picture"] == positive
        assert isinstance(direct_task.content_hash, str)

    reviewer, reviewer_id = await _member(
        owner, work["project_id"], env, "image-reviewer@a05.test", "reviewer"
    )
    task = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-node",
        {
            "node_kind": "scope",
            "node_id": scope.id,
            "assigned_to_user_id": reviewer_id,
        },
    )
    assert task.is_success, task.text
    decided = await _decide(
        reviewer, env, work, task.json()["publicRef"], {"decision": "approve"}
    )
    assert decided.status_code == 200, decided.text
    async with env.factory() as session:
        assigned_task = await session.get(CollaborationTaskModel, task.json()["id"])
        direct_task = await session.get(CollaborationTaskModel, direct_task_id)
        print(
            "scope image direct/assigned hash",
            direct_task.content_hash,
            assigned_task.content_hash,
        )
        assert assigned_task.content_hash == direct_task.content_hash
        assert assigned_task.content_snapshot["positive_picture"] == positive

    # 图片变更：同一对象的新图片必须使绑定和开放任务失效。
    open_task = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-node",
        {
            "node_kind": "scope",
            "node_id": scope.id,
            "assigned_to_user_id": reviewer_id,
        },
    )
    assert open_task.is_success, open_task.text
    await draft("scope-image-2", negative)
    changed = await owner.post(
        "/api/scope_generation_drafts/scope-image-2/confirm",
        params={"branch": work["branch"]},
        headers={"X-Model-Revision": str(await _revision(env, work["project_id"], work["branch"]))},
    )
    assert changed.status_code == 200, changed.text
    scope = await _scope(env, target["workspace_id"], feature_id)
    assert scope.confirmation_status == "needs_confirmation"
    assert scope.positive_picture == b"\x89PNG-negative"
    assert await _binding(env, "scope", scope.logical_uuid) is None
    async with env.factory() as session:
        task_row = await session.get(CollaborationTaskModel, open_task.json()["id"])
        assert task_row.status == "superseded"

    # 非法图片载荷整批拒绝，不改变模型或协议记录。
    before = await _all_state(env, target["workspace_id"])
    await draft("scope-image-invalid", "", valid=False)
    invalid = await owner.post(
        "/api/scope_generation_drafts/scope-image-invalid/confirm",
        params={"branch": work["branch"]},
        headers={"X-Model-Revision": str(await _revision(env, work["project_id"], work["branch"]))},
    )
    assert invalid.status_code == 400, invalid.text
    after = await _all_state(env, target["workspace_id"])
    print("scope invalid image counts", before, after, invalid.status_code)
    assert after == before


@pytest.mark.asyncio
async def test_feature_and_criterion_depend_on_actor_business_fields(env):
    owner, _, work = await _owner_and_project(env, "A05 review3 feature")
    actor_id, _ = await _create_actor(env, owner, work, "依赖参与者")
    feature = await _call(
        env, owner, work, "POST", "/features", {"name": "功能", "description": "功能语义"}
    )
    assert feature.is_success, feature.text
    feature_id = feature.json()["feature_id"]
    linked = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/features/{feature_id}",
        {"name": "功能", "description": "功能语义", "actor_ids": [actor_id]},
    )
    assert linked.is_success, linked.text
    scenario = await _call(
        env,
        owner,
        work,
        "POST",
        "/scenarios",
        {
            "feature_id": feature_id,
            "actor_id": actor_id,
            "name": "场景",
            "content": "场景正文",
        },
    )
    assert scenario.is_success, scenario.text
    scenario_id = scenario.json()["scenario_id"]
    criterion = await _call(
        env,
        owner,
        work,
        "POST",
        f"/scenarios/{scenario_id}/acceptance_criteria",
        {"content": "验收正文"},
    )
    assert criterion.is_success, criterion.text
    criterion_id = criterion.json()["criterion_id"]

    for kind, node_id in (("feature", feature_id), ("acceptance_criterion", criterion_id)):
        response = await _call(
            env,
            owner,
            work,
            "PATCH",
            "/node-status",
            {"node_kind": kind, "node_id": node_id, "confirmation_status": "confirmed"},
        )
        assert response.status_code == 200, response.text

    changed_actor = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/actors/{actor_id}",
        {"description": "职责已经改变"},
    )
    assert changed_actor.is_success, changed_actor.text
    async with env.factory() as session:
        feature_row = await session.get(FeatureModel, feature_id)
        criterion_row = await session.get(ScenarioAcceptanceCriterionModel, criterion_id)
        print(
            "feature/ac after actor duty",
            feature_row.confirmation_status,
            criterion_row.confirmation_status,
        )
        assert feature_row.confirmation_status == "needs_confirmation"
        assert criterion_row.confirmation_status == "needs_confirmation"
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "feature",
                ConfirmationBindingModel.logical_uuid == feature_row.logical_uuid,
            )
        ) is None
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "acceptance_criterion",
                ConfirmationBindingModel.logical_uuid == criterion_row.logical_uuid,
            )
        ) is None

    # 不相关对象的职责变化不应影响已确认功能/验收标准。
    for kind, node_id in (("feature", feature_id), ("acceptance_criterion", criterion_id)):
        await _call(
            env,
            owner,
            work,
            "PATCH",
            "/node-status",
            {"node_kind": kind, "node_id": node_id, "confirmation_status": "confirmed"},
        )
    unrelated, _ = await _create_actor(env, owner, work, "无关参与者")
    changed_unrelated = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/actors/{unrelated}",
        {"description": "无关变化"},
    )
    assert changed_unrelated.is_success
    async with env.factory() as session:
        assert (await session.get(FeatureModel, feature_id)).confirmation_status == "confirmed"
        assert (
            await session.get(ScenarioAcceptanceCriterionModel, criterion_id)
        ).confirmation_status == "confirmed"


async def _branch_revision(env, project_id, branch_public_id):
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision)
                .join(
                    RequirementBranchModel,
                    RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
                )
                .where(
                    RequirementBranchModel.project_id == project_db_id,
                    RequirementBranchModel.public_id == branch_public_id,
                )
            )
        )


@pytest.mark.asyncio
async def test_rule_link_fingerprint_is_workspace_scoped(env):
    owner, _, work = await _owner_and_project(env, "A05 review3 rules")
    flow = await _call(
        env, owner, work, "POST", "/flows", {"name": "规则流程", "description": ""}
    )
    assert flow.is_success, flow.text
    flow_id = flow.json()["flow_id"]
    step = await _call(
        env,
        owner,
        work,
        "POST",
        f"/flows/{flow_id}/steps",
        {"name": "步骤 A", "step_type": "systemAction", "description": ""},
    )
    assert step.is_success, step.text
    step_id = step.json()["stepId"]
    direct = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {"node_kind": "flow_step", "node_id": step_id, "confirmation_status": "confirmed"},
    )
    assert direct.status_code == 200, direct.text
    async with env.factory() as session:
        step_origin = await session.get(FlowStepModel, step_id)
        step_logical = step_origin.logical_uuid
        origin_workspace = step_origin.workspace_id
    reviewer, reviewer_id = await _member(
        owner, work["project_id"], env, "rule-reviewer@a05.test", "reviewer"
    )

    branch_detail = await owner.get(
        f"/api/projects/{work['project_id']}/branches/{work['branch']}"
    )
    committed = await owner.post(
        f"/api/projects/{work['project_id']}/commits",
        params={"branch": work["branch"]},
        json={
            "message": "规则分支夹具",
            "expected_head_commit_public_id": branch_detail.json()[
                "head_commit_public_id"
            ],
            "expected_model_revision": await _revision(
                env, work["project_id"], work["branch"]
            ),
        },
    )
    assert committed.status_code == 201, committed.text
    copied = await owner.post(
        f"/api/projects/{work['project_id']}/branches",
        json={"name": "a05-rule-copy", "source_branch_public_id": work["branch"]},
    )
    assert copied.status_code == 201, copied.text
    branch_b = copied.json()["public_id"]

    # 在 B 创建规则并关联 B 的同一逻辑步骤；A 的绑定和开放任务不得变化。
    revision_b = await _branch_revision(env, work["project_id"], branch_b)
    rule_b = await owner.post(
        f"/api/projects/{work['project_id']}/rules",
        params={"branch": branch_b},
        json={"title": "B 规则", "statement": "只属于 B"},
        headers={"X-Model-Revision": str(revision_b)},
    )
    assert rule_b.status_code in (200, 201), rule_b.text
    if rule_b.status_code != 201:
        assert rule_b.is_success, rule_b.text
    revision_b = await _branch_revision(env, work["project_id"], branch_b)
    link_b = await owner.post(
        f"/api/projects/{work['project_id']}/rules/{rule_b.json()['id']}/links",
        params={"branch": branch_b},
        json={
            "target_kind": "flow_step",
            "target_logical_uuid": step_logical,
            "link_purpose": "applies_to",
            "context_text": "B only",
        },
        headers={"X-Model-Revision": str(revision_b)},
    )
    assert link_b.status_code == 201, link_b.text
    async with env.factory() as session:
        step_row = await session.get(FlowStepModel, step_id)
        assert step_row.confirmation_status == "confirmed"
        binding_after_b = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace,
                ConfirmationBindingModel.kind == "flow_step",
                ConfirmationBindingModel.logical_uuid == step_logical,
            )
        )
        print(
            "A after B rule link",
            step_row.confirmation_status,
            bool(binding_after_b),
        )
        assert binding_after_b is not None

    # A 的无关参与者写入也不能串到 B 的规则关联。
    unrelated, _ = await _create_actor(env, owner, work, "A 无关参与者")
    async with env.factory() as session:
        assert (await session.get(FlowStepModel, step_id)).confirmation_status == "confirmed"
        binding_after_unrelated = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace,
                ConfirmationBindingModel.kind == "flow_step",
                ConfirmationBindingModel.logical_uuid == step_logical,
            )
        )
        print(
            "A after unrelated actor",
            (await session.get(FlowStepModel, step_id)).confirmation_status,
            bool(binding_after_unrelated),
        )
        assert binding_after_unrelated is not None

    revision_b = await _branch_revision(env, work["project_id"], branch_b)
    changed_b_rule = await owner.put(
        f"/api/projects/{work['project_id']}/rules/{rule_b.json()['id']}",
        params={"branch": branch_b},
        json={"title": "B 规则", "statement": "B 正文已变化"},
        headers={"X-Model-Revision": str(revision_b)},
    )
    assert changed_b_rule.status_code == 200, changed_b_rule.text
    async with env.factory() as session:
        assert (await session.get(FlowStepModel, step_id)).confirmation_status == "confirmed"
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace,
                ConfirmationBindingModel.kind == "flow_step",
                ConfirmationBindingModel.logical_uuid == step_logical,
            )
        ) is not None
        print("A after B rule body", "confirmed", True)

    open_task = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-node",
        {
            "node_kind": "flow_step",
            "node_id": step_id,
            "assigned_to_user_id": reviewer_id,
        },
    )
    assert open_task.is_success, open_task.text

    # 同工作区 A 新增规则关联，必须使 A 的开放任务失效。
    revision_a = await _revision(env, work["project_id"], work["branch"])
    rule_a = await owner.post(
        f"/api/projects/{work['project_id']}/rules",
        params={"branch": work["branch"]},
        json={"title": "A 规则", "statement": "属于 A"},
        headers={"X-Model-Revision": str(revision_a)},
    )
    assert rule_a.status_code in (200, 201), rule_a.text
    revision_a = await _revision(env, work["project_id"], work["branch"])
    link_a = await owner.post(
        f"/api/projects/{work['project_id']}/rules/{rule_a.json()['id']}/links",
        params={"branch": work["branch"]},
        json={
            "target_kind": "flow_step",
            "target_logical_uuid": step_logical,
            "link_purpose": "applies_to",
            "context_text": "A applies",
        },
        headers={"X-Model-Revision": str(revision_a)},
    )
    assert link_a.status_code == 201, link_a.text
    async with env.factory() as session:
        print(
            "A after same-workspace rule link",
            (await session.get(FlowStepModel, step_id)).confirmation_status,
            (await session.get(CollaborationTaskModel, open_task.json()["id"])).status,
        )
        assert (await session.get(FlowStepModel, step_id)).confirmation_status == "needs_confirmation"
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace,
                ConfirmationBindingModel.kind == "flow_step",
                ConfirmationBindingModel.logical_uuid == step_logical,
            )
        ) is None
        assert (await session.get(CollaborationTaskModel, open_task.json()["id"])).status == "superseded"

    # 重新确认后，同工作区新增第二个规则关联也必须删除当前绑定。
    reconfirmed = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {"node_kind": "flow_step", "node_id": step_id, "confirmation_status": "confirmed"},
    )
    assert reconfirmed.status_code == 200, reconfirmed.text
    revision_a = await _revision(env, work["project_id"], work["branch"])
    second_rule = await owner.post(
        f"/api/projects/{work['project_id']}/rules",
        params={"branch": work["branch"]},
        json={"title": "A 第二规则", "statement": "同工作区"},
        headers={"X-Model-Revision": str(revision_a)},
    )
    assert second_rule.is_success, second_rule.text
    revision_a = await _revision(env, work["project_id"], work["branch"])
    second_link = await owner.post(
        f"/api/projects/{work['project_id']}/rules/{second_rule.json()['id']}/links",
        params={"branch": work["branch"]},
        json={
            "target_kind": "flow_step",
            "target_logical_uuid": step_logical,
            "link_purpose": "applies_to",
            "context_text": "A second",
        },
        headers={"X-Model-Revision": str(revision_a)},
    )
    assert second_link.status_code == 201, second_link.text
    async with env.factory() as session:
        assert (await session.get(FlowStepModel, step_id)).confirmation_status == "needs_confirmation"
        assert await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace,
                ConfirmationBindingModel.kind == "flow_step",
                ConfirmationBindingModel.logical_uuid == step_logical,
            )
        ) is None


@pytest.mark.asyncio
async def test_downgraded_reviewer_cannot_replay_receipt_by_ref_or_numeric_id(env):
    owner, owner_id, work = await _owner_and_project(env, "A05 review3 replay")
    actor_id, _ = await _create_actor(env, owner, work, "回放对象")
    reviewer, reviewer_id = await _member(
        owner, work["project_id"], env, "replay-reviewer@a05.test", "reviewer"
    )
    task = await _create_task(
        owner,
        work["project_id"],
        actor_id,
        reviewer_id,
        revision=await _revision(env, work["project_id"], work["branch"]),
    )
    public_ref = task["publicRef"]
    revision = await _revision(env, work["project_id"], work["branch"])
    key = "a05-replay-key"
    body = {"decision": "approve", "decisionNote": "回放证据"}
    first = await reviewer.patch(
        f"/api/projects/{work['project_id']}/tasks/{public_ref}/decision",
        json=body,
        headers={"X-Model-Revision": str(revision), "Idempotency-Key": key},
    )
    assert first.status_code == 200, first.text
    async with env.factory() as session:
        member = await session.scalar(
            select(ProjectMemberModel).where(
                ProjectMemberModel.project_id
                == await session.scalar(
                    select(ProjectModel.id).where(
                        ProjectModel.public_id == work["project_id"]
                    )
                ),
                ProjectMemberModel.user_id == reviewer_id,
            )
        )
        member_id = member.id
    downgraded = await owner.patch(
        f"/api/projects/{work['project_id']}/members/{member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    before_denied = await _all_state(
        env, await _workspace_for_branch(env, work)
    )

    ref_replay = await reviewer.patch(
        f"/api/projects/{work['project_id']}/tasks/{public_ref}/decision",
        json=body,
        headers={"X-Model-Revision": str(revision), "Idempotency-Key": key},
    )
    numeric_replay = await reviewer.patch(
        f"/api/projects/{work['project_id']}/tasks/{task['id']}/decision",
        json=body,
        headers={"X-Model-Revision": str(revision), "Idempotency-Key": key},
    )
    print(
        "downgraded replay",
        ref_replay.status_code,
        numeric_replay.status_code,
        ref_replay.text,
    )
    assert ref_replay.status_code == 403, ref_replay.text
    assert numeric_replay.status_code == 403, numeric_replay.text
    assert (
        await _all_state(env, await _workspace_for_branch(env, work))
        == before_denied
    )

    # 恢复 reviewer 后，有效授权仍返回首次回执。
    restored = await owner.patch(
        f"/api/projects/{work['project_id']}/members/{member_id}",
        json={"role": "reviewer", "status": "active"},
    )
    assert restored.status_code == 200, restored.text
    valid_replay = await reviewer.patch(
        f"/api/projects/{work['project_id']}/tasks/{public_ref}/decision",
        json=body,
        headers={"X-Model-Revision": str(revision), "Idempotency-Key": key},
    )
    assert valid_replay.status_code == 200, valid_replay.text
    assert valid_replay.json() == first.json()
    print(
        "replay authorization", first.status_code, ref_replay.status_code,
        numeric_replay.status_code, valid_replay.status_code,
        ref_replay.text,
    )
