"""A04 §10.2 阻断回归：直接输入、共同执行器、对象并发与人工确认边界。"""

import uuid

import pytest
from sqlalchemy import func, select

from backend.api.modules.ai_interaction.ai_add.application.session import AIAddSessionService
from backend.api.modules.ai_interaction.ai_explain.application.explain import AIExplainService
from backend.api.modules.requirements_core.application import operations
from backend.core.generators.actors_generator import ActorsGenerator
from backend.core.issue_resolution.fingerprint import compute_context_hash
from backend.database.model import (
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    DomainRuleModel,
    FlowTransitionModel,
    GenerativeDraftModel,
    ScopeModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace
from backend.tests.generation_and_candidates.test_independent_generate_analyze import _configure_llm, _counts


async def _counts_with_audit(env) -> dict[str, int]:
    counts = await _counts(env)
    async with env.factory() as session:
        counts["audits"] = int(
            await session.scalar(select(func.count()).select_from(AuditLogModel))
        )
    return counts


async def _workspace_rows(env) -> list[tuple]:
    async with env.factory() as session:
        rows = (
            await session.execute(
                select(
                    BranchWorkspaceModel.id,
                    BranchWorkspaceModel.user_requirements,
                    BranchWorkspaceModel.model_revision,
                ).order_by(BranchWorkspaceModel.id)
            )
        ).all()
    return [tuple(row) for row in rows]


async def _revision(env, workspace_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )


async def _traced_executor(monkeypatch):
    calls = []
    real = operations.execute_requirement_operations

    async def trace(*args, **kwargs):
        calls.append(kwargs["workspace_id"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(operations, "execute_requirement_operations", trace)
    return calls


@pytest.mark.asyncio
async def test_zero_project_inline_generate_and_analyze_only_return_results(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-inline@test.com")
    await _configure_llm(client)
    before_counts = await _counts_with_audit(env)
    before_workspaces = await _workspace_rows(env)
    assert before_counts["projects"] == 0

    async def fake_generate(self, input_data):
        assert "物流" in input_data.user_requirements
        return {
            "actors": [
                {"actor_name": "客服", "actor_description": "处理物流延误"}
            ]
        }

    async def fake_explain(self, project_name, scope, question, **kwargs):
        assert "物流" in kwargs["user_requirements"]
        return "识别到延误通知分支。"

    monkeypatch.setattr(ActorsGenerator, "generate", fake_generate)
    monkeypatch.setattr(AIExplainService, "_call_explain_llm", fake_explain)

    generated = await client.post(
        "/api/actor_generation_drafts",
        json={"user_requirements": "客户按订单号查询物流，延误时通知客服。"},
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert [item["actorName"] for item in body["actors"]] == ["客服"]
    assert body["draftId"] is None and body["projectId"] is None

    analyzed = await client.post(
        "/api/ai/explain",
        json={
            "scope": {"kind": "workspace"},
            "question": "识别流程中的异常分支。",
            "requirements": "客户按订单号查询物流，延误时通知客服。",
        },
    )
    assert analyzed.status_code == 200, analyzed.text
    assert "延误通知分支" in analyzed.json()["answer"]

    assert await _counts_with_audit(env) == before_counts
    assert await _workspace_rows(env) == before_workspaces
    async with env.factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(GenerativeDraftModel))
        ) == 0


@pytest.mark.asyncio
async def test_refine_user_requirements_enters_shared_executor(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-refine@test.com")
    await _configure_llm(client)
    workspace = await provision_workspace(client, name="A04 refine")
    ids = await db_ids(env, workspace["project_id"])

    from backend.api.modules.project_lifecycle.routes import requirements

    class _FakeLLM:
        async def call_llm(self, **kwargs):
            return "客户可通过订单号查询物流，延误时告知预计送达时间。"

    monkeypatch.setattr(requirements._service, "_llm_handler", _FakeLLM())

    updated = await client.put(
        f"/api/projects/{workspace['project_id']}/user-requirements",
        params={"branch": workspace["branch"]},
        json={"userRequirements": "客户可按订单号查询物流。"},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert updated.status_code == 200, updated.text
    revision = await _revision(env, ids["workspace_id"])

    calls = await _traced_executor(monkeypatch)
    refined = await client.post(
        f"/api/projects/{workspace['project_id']}/user-requirements/refine",
        params={"branch": workspace["branch"]},
        json={"userFeedback": "补充延误处理"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert refined.status_code == 200, refined.text
    assert refined.json()["userRequirements"] == "客户可通过订单号查询物流，延误时告知预计送达时间。"
    assert calls == [ids["workspace_id"]]
    assert await _revision(env, ids["workspace_id"]) == revision + 1
    async with env.factory() as session:
        workspace_row = await session.get(BranchWorkspaceModel, ids["workspace_id"])
        assert workspace_row.user_requirements == "客户可通过订单号查询物流，延误时告知预计送达时间。"
        audit = await session.scalar(
            select(AuditLogModel).where(
                AuditLogModel.action_type == "update_user_requirements"
            )
        )
        assert audit is not None


@pytest.mark.asyncio
async def test_ai_add_confirmation_enters_shared_executor(env, monkeypatch):
    client = env.make_client()
    email = "a04-ai-add@test.com"
    await register(client, email)
    workspace = await provision_workspace(client, name="A04 AI Add")
    ids = await db_ids(env, workspace["project_id"])
    revision = await _revision(env, ids["workspace_id"])
    async with env.factory() as session:
        uid = await session.scalar(select(UserModel.id).where(UserModel.email == email))
        context = await AIAddSessionService()._load_context(
            ids["project_db_id"],
            ["actors"],
            session,
            branch_name=workspace["branch"],
        )
        session.add(
            GenerativeDraftModel(
                draft_id="a04-ai-add-draft",
                owner_user_id=uid,
                project_id=ids["project_db_id"],
                draft_type="single_actor",
                payload={
                    "project_id": ids["project_db_id"],
                    "workspace_id": ids["workspace_id"],
                    "target_type": "actor",
                    "generated_object": {
                        "name": "物流查询人员",
                        "description": "按订单查询物流",
                    },
                    "context_hash": compute_context_hash(context),
                },
            )
        )
        await session.commit()

    calls = await _traced_executor(monkeypatch)
    confirmed = await client.post(
        "/api/ai_object_generation_drafts/a04-ai-add-draft/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert calls == [ids["workspace_id"]]
    async with env.factory() as session:
        actor = await session.scalar(
            select(ActorModel).where(ActorModel.name == "物流查询人员")
        )
        assert actor is not None and actor.workspace_id == ids["workspace_id"]
        assert actor.confirmation_status == "ai_assumption"
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "a04-ai-add-draft"
                )
            )
        ) is None
    assert await _revision(env, ids["workspace_id"]) == revision + 1


@pytest.mark.asyncio
async def test_ai_add_edit_confirmation_enters_shared_executor(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-ai-edit@test.com")
    workspace = await provision_workspace(client, name="A04 AI Edit")
    ids = await db_ids(env, workspace["project_id"])
    revision = await _revision(env, ids["workspace_id"])
    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"name": "旧参与者名", "description": ""},
    )
    assert actor.status_code == 200, actor.text
    actor_id = int(actor.json()["actor_id"])
    revision = await _revision(env, ids["workspace_id"])
    async with env.factory() as session:
        uid = await session.scalar(
            select(UserModel.id).where(UserModel.email == "a04-ai-edit@test.com")
        )
        session.add(
            GenerativeDraftModel(
                draft_id="a04-ai-edit-draft",
                owner_user_id=uid,
                project_id=ids["project_db_id"],
                draft_type="edit_actor",
                payload={
                    "project_id": ids["project_db_id"],
                    "workspace_id": ids["workspace_id"],
                    "target_type": "edit_actor",
                    "original_object": {"id": actor_id},
                    "diff": {"name": {"old": "旧参与者名", "new": "新参与者名"}},
                },
            )
        )
        await session.commit()

    calls = await _traced_executor(monkeypatch)
    confirmed = await client.post(
        "/api/ai_object_generation_drafts/a04-ai-edit-draft/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert calls == [ids["workspace_id"]]
    async with env.factory() as session:
        actor_row = await session.get(ActorModel, actor_id)
        assert actor_row.name == "新参与者名"
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "a04-ai-edit-draft"
                )
            )
        ) is None
    assert await _revision(env, ids["workspace_id"]) == revision + 1


@pytest.mark.asyncio
async def test_kano_reset_enters_shared_executor_and_preserves_decision(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-kano-reset@test.com")
    workspace = await provision_workspace(client, name="A04 Kano reset")
    ids = await db_ids(env, workspace["project_id"])
    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "运输状态", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert feature.status_code == 200, feature.text
    feature_id = int(feature.json()["feature_id"])
    revision = await _revision(env, ids["workspace_id"])
    created = await client.put(
        f"/api/projects/{workspace['project_id']}/features/{feature_id}/scope",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "status": "current",
            "reason": "手工决定",
            "positiveSummary": "手工摘要",
        },
    )
    assert created.status_code == 200, created.text
    revision = await _revision(env, ids["workspace_id"])

    calls = await _traced_executor(monkeypatch)
    reset = await client.post(
        f"/api/projects/{workspace['project_id']}/scope/reset_kano",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
    )
    assert reset.status_code == 200, reset.text
    assert calls == [ids["workspace_id"]]
    async with env.factory() as session:
        scope = await session.scalar(
            select(ScopeModel).where(ScopeModel.workspace_id == ids["workspace_id"])
        )
        assert scope.positive_summary is None
        assert scope.negative_summary is None
        assert scope.kano_category is None
        assert scope.reason == "手工决定"
        assert scope.status == "current"
    assert await _revision(env, ids["workspace_id"]) == revision + 1


@pytest.mark.asyncio
async def test_scope_stale_timestamp_rejected_without_side_effects(env):
    client = env.make_client()
    await register(client, "a04-scope-stale@test.com")
    workspace = await provision_workspace(client, name="A04 Scope 并发")
    ids = await db_ids(env, workspace["project_id"])
    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "开票", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert feature.status_code == 200, feature.text
    feature_id = int(feature.json()["feature_id"])
    revision = await _revision(env, ids["workspace_id"])
    uri = f"/api/projects/{workspace['project_id']}/features/{feature_id}/scope"
    first = await client.put(
        uri,
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"status": "current", "reason": "首次决定", "positiveSummary": "首次摘要"},
    )
    assert first.status_code == 200, first.text
    revision = await _revision(env, ids["workspace_id"])

    async with env.factory() as session:
        scope = await session.scalar(
            select(ScopeModel).where(ScopeModel.workspace_id == ids["workspace_id"])
        )
        updated_at = scope.updated_at
        scope_before = (
            scope.status,
            scope.reason,
            scope.positive_summary,
            scope.negative_summary,
        )
    before_counts = await _counts_with_audit(env)

    stale = await client.put(
        uri,
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "status": "postponed",
            "reason": "旧表单覆盖",
            "positiveSummary": "旧摘要",
            "lastSeenUpdatedAt": "2000-01-01T00:00:00Z",
        },
    )
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    message = detail.get("message") if isinstance(detail, dict) else detail
    assert message == "node_content_changed"

    assert await _counts_with_audit(env) == before_counts
    assert await _revision(env, ids["workspace_id"]) == revision
    async with env.factory() as session:
        scope = await session.scalar(
            select(ScopeModel).where(ScopeModel.workspace_id == ids["workspace_id"])
        )
        assert (
            scope.status,
            scope.reason,
            scope.positive_summary,
            scope.negative_summary,
        ) == scope_before

    accepted = await client.put(
        uri,
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "status": "postponed",
            "reason": "新决定",
            "positiveSummary": "新摘要",
            "lastSeenUpdatedAt": updated_at.isoformat(),
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["reason"] == "新决定"


@pytest.mark.asyncio
async def test_confirmed_boundary_rejects_crud_shared_and_external_writes(env):
    client = env.make_client()
    await register(client, "a04-confirmed@test.com")
    workspace = await provision_workspace(client, name="A04 confirmed 边界")
    ids = await db_ids(env, workspace["project_id"])
    base = f"/api/projects/{workspace['project_id']}"
    revision = await _revision(env, ids["workspace_id"])

    rule = await client.post(
        base + "/rules",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"title": "运输约束", "statement": "通知应包含预计到货时间。"},
    )
    assert rule.status_code in (200, 201), rule.text
    assert rule.json()["confirmationStatus"] == "needs_confirmation"
    rule_id = rule.json()["id"]
    revision = await _revision(env, ids["workspace_id"])
    before_counts = await _counts_with_audit(env)

    rejected_create = await client.post(
        base + "/rules",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "title": "直接确认规则",
            "statement": "普通创建不得写 confirmed。",
            "confirmationStatus": "confirmed",
        },
    )
    assert rejected_create.status_code == 400, rejected_create.text
    assert rejected_create.json()["detail"]["code"] == "confirmation_status_forbidden"
    assert await _counts_with_audit(env) == before_counts
    assert await _revision(env, ids["workspace_id"]) == revision

    rejected_update = await client.put(
        base + f"/rules/{rule_id}",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"confirmationStatus": "confirmed"},
    )
    assert rejected_update.status_code == 400, rejected_update.text
    assert rejected_update.json()["detail"]["code"] == "confirmation_status_forbidden"
    assert await _counts_with_audit(env) == before_counts
    assert await _revision(env, ids["workspace_id"]) == revision
    async with env.factory() as session:
        stored = await session.get(DomainRuleModel, rule_id)
        assert stored.confirmation_status == "needs_confirmation"

    # 流程转移：普通创建与更新同样不能写 confirmed。
    flow = await client.post(
        base + "/flows",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"name": "运输流程", "description": ""},
    )
    assert flow.status_code == 200, flow.text
    revision = await _revision(env, ids["workspace_id"])
    flow_id = int(flow.json()["flow_id"])
    step_a = await client.post(
        base + f"/flows/{flow_id}/steps",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"name": "步骤甲", "description": "", "step_type": "systemAction"},
    )
    assert step_a.status_code == 200, step_a.text
    revision = await _revision(env, ids["workspace_id"])
    step_b = await client.post(
        base + f"/flows/{flow_id}/steps",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"name": "步骤乙", "description": "", "step_type": "systemAction"},
    )
    assert step_b.status_code == 200, step_b.text
    revision = await _revision(env, ids["workspace_id"])
    before_transition_counts = await _counts_with_audit(env)
    transition = await client.post(
        base + f"/flows/{flow_id}/transitions",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "sourceStepId": int(step_a.json()["stepId"]),
            "targetStepId": int(step_b.json()["stepId"]),
            "confirmationStatus": "confirmed",
        },
    )
    assert transition.status_code == 400, transition.text
    assert transition.json()["detail"]["code"] == "confirmation_status_forbidden"
    assert await _counts_with_audit(env) == before_transition_counts
    assert await _revision(env, ids["workspace_id"]) == revision
    revision = await _revision(env, ids["workspace_id"])
    created_transition = await client.post(
        base + f"/flows/{flow_id}/transitions",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "sourceStepId": int(step_a.json()["stepId"]),
            "targetStepId": int(step_b.json()["stepId"]),
        },
    )
    assert created_transition.status_code == 200, created_transition.text
    assert created_transition.json()["confirmationStatus"] == "needs_confirmation"
    revision = await _revision(env, ids["workspace_id"])
    before_transition_update = await _counts_with_audit(env)
    rejected_transition_update = await client.put(
        base + f"/flows/{flow_id}/transitions/{created_transition.json()['id']}",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"confirmationStatus": "confirmed", "lastSeenUpdatedAt": None},
    )
    assert rejected_transition_update.status_code == 400, rejected_transition_update.text
    assert await _counts_with_audit(env) == before_transition_update
    assert await _revision(env, ids["workspace_id"]) == revision
    async with env.factory() as session:
        stored_transition = await session.get(
            FlowTransitionModel, int(created_transition.json()["id"])
        )
        assert stored_transition.confirmation_status == "needs_confirmation"

    # 外部 operations 候选：提交阶段即拒绝，不创建候选。
    revision = await _revision(env, ids["workspace_id"])
    before_counts = await _counts_with_audit(env)
    rejected_candidate = await client.post(
        base + "/choice_groups/operations",
        params={"branch": workspace["branch"]},
        json={
            "title": "外部确认规则",
            "baseRevision": revision,
            "operations": [
                {
                    "op": "create",
                    "kind": "domain_rule",
                    "client_ref": "unsafe-confirmed",
                    "fields": {
                        "title": "配送约束",
                        "statement": "延误须主动通知。",
                        "confirmation_status": "confirmed",
                    },
                }
            ],
        },
    )
    assert rejected_candidate.status_code == 400, rejected_candidate.text
    assert await _counts_with_audit(env) == before_counts
    assert await _revision(env, ids["workspace_id"]) == revision

    # 共享应用写入：直接落库的旧候选也必须被共同执行器拒绝且不改变候选状态。
    async with env.factory() as session:
        group = ChoiceGroupModel(
            project_id=ids["project_db_id"],
            workspace_id=ids["workspace_id"],
            status="open",
            selection_mode="single",
            generation_type="rule",
            candidate_count=1,
            success_count=1,
            failure_count=0,
        )
        session.add(group)
        await session.flush()
        choice = ChoiceModel(
            choice_group_id=group.id,
            workspace_id=ids["workspace_id"],
            title="旧确认候选",
            rationale="历史候选",
            status="candidate",
            patch={},
            payload={
                "operations": [
                    {
                        "op": "create",
                        "kind": "domain_rule",
                        "fields": {
                            "title": "历史确认规则",
                            "statement": "旧候选不得伪造确认。",
                            "confirmation_status": "confirmed",
                        },
                    }
                ],
                "base_revision": revision,
            },
            draft_type="requirement_operations",
            apply_mode="operations",
        )
        session.add(choice)
        await session.commit()
        choice_id = int(choice.id)
        group_id = int(group.id)

    before_counts = await _counts_with_audit(env)
    shared = await client.post(
        base + f"/choices/{choice_id}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": f"a04-confirmed-{uuid.uuid4()}",
            "X-Model-Revision": str(revision),
        },
    )
    assert shared.status_code == 400, shared.text
    assert shared.json()["detail"]["code"] == "confirmation_status_forbidden"
    assert await _counts_with_audit(env) == before_counts
    assert await _revision(env, ids["workspace_id"]) == revision
    async with env.factory() as session:
        group = await session.get(ChoiceGroupModel, group_id)
        choice = await session.get(ChoiceModel, choice_id)
        assert group.status == "open"
        assert choice.status == "candidate"
        assert (
            await session.scalar(
                select(func.count()).select_from(DomainRuleModel)
            )
        ) == 1

    # 明确确认入口仍可用：节点状态 PATCH 直接确认成功。
    actor = await client.post(
        base + "/actors",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={"name": "确认人", "description": ""},
    )
    assert actor.status_code == 200, actor.text
    revision = await _revision(env, ids["workspace_id"])
    confirmed = await client.patch(
        base + "/node-status",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(revision)},
        json={
            "node_kind": "actor",
            "node_id": int(actor.json()["actor_id"]),
            "confirmation_status": "confirmed",
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["confirmation_status"] == "confirmed"
