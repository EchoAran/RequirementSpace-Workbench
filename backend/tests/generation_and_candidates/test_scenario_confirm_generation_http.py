"""A04 复验：场景确认的显式追加生成走真实 HTTP，并回滚整批失败。

纯应用分支的配置分流已由 test_scenario_confirm_config_split 覆盖；这里补有模型配置时
`generate_acceptance_criteria=true` 真正生成并追加到正确场景，以及生成失败时整批回滚。
"""

import pytest
from sqlalchemy import func, select

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.core.generators.acceptance_criteria_generator import AcceptanceCriteriaGenerator
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    GenerativeDraftModel,
    ProjectModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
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


async def _workspace_id(env, project_db_id: int, branch_public_id: str) -> int:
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
                    RequirementBranchModel.public_id == branch_public_id,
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


async def _create_reference_nodes(client, workspace, *, revision):
    for index, (name, path) in enumerate((("下单", "features"), ("买家", "actors"))):
        created = await client.post(
            f"/api/projects/{workspace['project_id']}/{path}",
            params={"branch": workspace["branch"]},
            json={"name": name, "description": ""},
            headers={"X-Model-Revision": str(revision + index)},
        )
        assert created.status_code == 200, created.text


async def _seed_scenario_draft(env, *, owner_user_id, project_db_id, workspace_id, draft_id):
    async with env.factory() as session:
        feature_id = int(
            await session.scalar(select(FeatureModel.id).where(FeatureModel.name == "下单"))
        )
        actor_id = int(
            await session.scalar(select(ActorModel.id).where(ActorModel.name == "买家"))
        )
        await GenerativeDraftStore.save_draft(
            project_id=project_db_id,
            draft_id=draft_id,
            draft_type="scenario",
            payload={
                "project_id": project_db_id,
                "workspace_id": workspace_id,
                "branch_name": None,
                "head_commit_id": None,
                "scenarios": [
                    {
                        "feature_id": feature_id,
                        "actor_id": actor_id,
                        "scenario_name": "正常下单",
                        "scenario_content": "买家提交订单",
                        "acceptance_criteria": ["订单生成"],
                    }
                ],
            },
            owner_user_id=owner_user_id,
            session=session,
        )
        await session.commit()


async def _configure_llm(client):
    response = await client.put(
        "/api/account/llm-config",
        json={
            "api_url": "https://llm.example.test/v1",
            "api_key": "sk-a04-scenario-confirm",
            "model_name": "gpt-4o",
        },
    )
    assert response.status_code == 200, response.text


def _fake_generator(scenario_ids_by_call_answer):
    async def fake_generate(self, input_data):
        return scenario_ids_by_call_answer(input_data)

    return fake_generate


@pytest.mark.asyncio
async def test_scenario_confirm_true_generates_and_appends_to_target_scenario(
    env, monkeypatch
):
    client = env.make_client()
    user_id = await register(client, "a04-scenario-generate@test.com")
    workspace = await provision_workspace(client, name="A04 场景追加生成")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    workspace_id = await _workspace_id(env, project_db_id, workspace["branch"])
    await _create_reference_nodes(client, workspace, revision=workspace["revision"])
    await _configure_llm(client)
    await _seed_scenario_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        workspace_id=workspace_id,
        draft_id="scenario-draft-generate-ok",
    )
    revision_before = await _revision(env, workspace_id)

    def generated_criteria(input_data):
        return {
            "scenario_acceptance_criteria": [
                {
                    "scenario_id": scenario.scenarioId,
                    "acceptance_criteria": ["支付成功", "库存扣减"],
                }
                for scenario in input_data.scenarios
            ]
        }

    monkeypatch.setattr(
        AcceptanceCriteriaGenerator,
        "generate",
        _fake_generator(generated_criteria),
    )

    confirmed = await client.post(
        "/api/scenario_generation_drafts/scenario-draft-generate-ok/confirm",
        params={"branch": workspace["branch"]},
        json={"generate_acceptance_criteria": True},
        headers={"X-Model-Revision": str(revision_before)},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["projectId"] == workspace["project_id"]
    assert body["scenarioCount"] == 1
    assert body["acceptanceCriterionCount"] == 3

    async with env.factory() as session:
        scenarios = (await session.execute(select(ScenarioModel))).scalars().all()
        assert len(scenarios) == 1
        scenario = scenarios[0]
        assert scenario.name == "正常下单"
        assert scenario.workspace_id == workspace_id
        criteria = (
            await session.execute(
                select(ScenarioAcceptanceCriterionModel)
                .where(ScenarioAcceptanceCriterionModel.scenario_id == scenario.id)
                .order_by(ScenarioAcceptanceCriterionModel.position)
            )
        ).scalars().all()
        assert [item.content for item in criteria] == ["订单生成", "支付成功", "库存扣减"]
        assert [item.position for item in criteria] == [1, 2, 3]
        assert [item.workspace_id for item in criteria] == [workspace_id] * 3
        row = await session.get(BranchWorkspaceModel, workspace_id)
        assert row.model_revision == revision_before + 1
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "scenario-draft-generate-ok"
                )
            )
        ) is None


@pytest.mark.asyncio
async def test_scenario_confirm_generation_failure_rolls_back_whole_batch(env, monkeypatch):
    client = env.make_client()
    user_id = await register(client, "a04-scenario-generate-fail@test.com")
    workspace = await provision_workspace(client, name="A04 场景生成回滚")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    workspace_id = await _workspace_id(env, project_db_id, workspace["branch"])
    await _create_reference_nodes(client, workspace, revision=workspace["revision"])
    await _configure_llm(client)
    await _seed_scenario_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        workspace_id=workspace_id,
        draft_id="scenario-draft-generate-fail",
    )
    revision_before = await _revision(env, workspace_id)

    def invalid_reference(input_data):
        return {
            "scenario_acceptance_criteria": [
                {"scenario_id": 999999, "acceptance_criteria": ["不会落库"]}
            ]
        }

    monkeypatch.setattr(
        AcceptanceCriteriaGenerator,
        "generate",
        _fake_generator(invalid_reference),
    )

    confirmed = await client.post(
        "/api/scenario_generation_drafts/scenario-draft-generate-fail/confirm",
        params={"branch": workspace["branch"]},
        json={"generate_acceptance_criteria": True},
        headers={"X-Model-Revision": str(revision_before)},
    )
    assert confirmed.status_code == 400, confirmed.text
    assert "invalid_scenario_reference" in confirmed.text

    async with env.factory() as session:
        assert (
            await session.scalar(select(func.count()).select_from(ScenarioModel))
        ) == 0
        assert (
            await session.scalar(
                select(func.count()).select_from(ScenarioAcceptanceCriterionModel)
            )
        ) == 0
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "scenario-draft-generate-fail"
                )
            )
        ) is not None
    assert await _revision(env, workspace_id) == revision_before
