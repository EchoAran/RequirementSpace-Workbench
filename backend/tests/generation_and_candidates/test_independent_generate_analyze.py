"""A04-07 复验：独立 Generate/Analyze 入口只返回结果，不产生隐式承诺。

Generate 走正式参与者生成草稿入口（WorkspaceInput：初始意图 + 项目工作区），Analyze 走
只读 AI 解释入口；两者都不创建/推进候选、确认任务、修订或提交。InlineInput 目前不在
A00 已实现范围（A07 目标），本轮按各能力实际支持的来源核对。
"""

import pytest
from sqlalchemy import func, select

from backend.api.modules.ai_interaction.ai_explain.application.explain import AIExplainService
from backend.core.generators.actors_generator import ActorsGenerator
from backend.database.model import (
    ActorModel,
    ActivityEventModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    CollaborationTaskModel,
    GenerativeDraftModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementCommitModel,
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


async def _workspace_id(env, project_db_id: int) -> int:
    from backend.database.model import RequirementBranchModel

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
                    RequirementBranchModel.name != "main",
                )
            )
        )


async def _revision(env, workspace_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )


async def _counts(env) -> dict[str, int]:
    models = {
        "projects": ProjectModel,
        "drafts": GenerativeDraftModel,
        "actors": ActorModel,
        "choice_groups": ChoiceGroupModel,
        "choices": ChoiceModel,
        "tasks": CollaborationTaskModel,
        "commits": RequirementCommitModel,
        "receipts": OperationReceiptModel,
        "events": ActivityEventModel,
    }
    async with env.factory() as session:
        return {
            name: int(
                await session.scalar(select(func.count()).select_from(model))
            )
            for name, model in models.items()
        }


async def _configure_llm(client):
    response = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": "https://llm.example.test/v1",
            "api_key": "sk-a04-07",
            "model_name": "gpt-4o",
        },
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_a04_07_generate_entry_only_returns_suggestions(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-07-generate@test.com")
    workspace = await provision_workspace(client, name="A04-07 独立生成")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    workspace_id = await _workspace_id(env, project_db_id)
    await _configure_llm(client)
    before = await _counts(env)
    revision_before = await _revision(env, workspace_id)

    async def fake_generate(self, input_data):
        # 直接输入是建项时的初始意图；生成器不读需求模型事实。
        assert "在 Agent 中澄清和修改需求" in input_data.user_requirements
        return {
            "actors": [
                {"actor_name": "买家", "actor_description": "提交订单的人"},
            ]
        }

    monkeypatch.setattr(ActorsGenerator, "generate", fake_generate)

    generated = await client.post(
        "/api/actor_generation_drafts",
        params={"branch": workspace["branch"]},
        json={"project_id": workspace["project_id"]},
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    assert [item["actorName"] for item in body["actors"]] == ["买家"]
    assert body["draftId"]
    assert "choiceGroupId" not in body
    assert "choiceId" not in body

    after = await _counts(env)
    assert after["projects"] == before["projects"]
    assert after["drafts"] == before["drafts"] + 1
    for key in ("actors", "choice_groups", "choices", "tasks", "commits", "receipts"):
        assert after[key] == before[key], key
    # 生成草稿是本次调用的声明副作用：只新增草稿与对应活动记录，不推进模型修订。
    assert after["events"] == before["events"] + 1
    assert await _revision(env, workspace_id) == revision_before


@pytest.mark.asyncio
async def test_a04_07_analyze_entry_is_read_only(env, monkeypatch):
    client = env.make_client()
    await register(client, "a04-07-analyze@test.com")
    workspace = await provision_workspace(client, name="A04-07 独立分析")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    workspace_id = await _workspace_id(env, project_db_id)
    await _configure_llm(client)
    before = await _counts(env)
    revision_before = await _revision(env, workspace_id)

    async def fake_explain(self, project, scope, question, **kwargs):
        assert question == "当前需求下一步应该做什么？"
        return "先完成下单主链路，再补齐对账。"

    monkeypatch.setattr(AIExplainService, "_call_explain_llm", fake_explain)

    analyzed = await client.post(
        "/api/ai/explain",
        params={"branch": workspace["branch"]},
        json={
            "project_id": workspace["project_id"],
            "scope": {"kind": "workspace"},
            "question": "当前需求下一步应该做什么？",
        },
    )
    assert analyzed.status_code == 200, analyzed.text
    body = analyzed.json()
    assert "下单主链路" in body["answer"]
    assert body["context_summary"]["scope_label"]

    after = await _counts(env)
    for key in before:
        assert after[key] == before[key], key
    assert await _revision(env, workspace_id) == revision_before
