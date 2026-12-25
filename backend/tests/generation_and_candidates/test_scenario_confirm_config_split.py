"""A04 复验：场景确认的纯应用不依赖模型配置，显式追加生成才要求配置。"""

import pytest
from sqlalchemy import func, select

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _revision(env, workspace_id: int) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )


async def _seed_scenario_draft(env, client, workspace, ids, owner_user_id, draft_id):
    async with env.factory() as session:
        feature_id = int(
            await session.scalar(select(FeatureModel.id).where(FeatureModel.name == "下单"))
        )
        actor_id = int(
            await session.scalar(select(ActorModel.id).where(ActorModel.name == "买家"))
        )
        await GenerativeDraftStore.save_draft(
            project_id=ids["project_db_id"],
            draft_id=draft_id,
            draft_type="scenario",
            payload={
                "project_id": ids["project_db_id"],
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


@pytest.mark.asyncio
async def test_scenario_confirm_without_generation_needs_no_llm_config(env):
    client = env.make_client()
    user_id = await register(client, "a04-scenario-confirm@test.com")
    workspace = await provision_workspace(client, name="A04 场景确认")
    ids = await db_ids(env, workspace["project_id"])

    for index, (name, path) in enumerate((("下单", "features"), ("买家", "actors"))):
        created = await client.post(
            f"/api/projects/{workspace['project_id']}/{path}",
            params={"branch": workspace["branch"]},
            json={"name": name, "description": ""},
            headers={"X-Model-Revision": str(workspace["revision"] + index)},
        )
        assert created.status_code == 200, created.text

    await _seed_scenario_draft(env, client, workspace, ids, user_id, "scenario-draft-plain")
    confirmed = await client.post(
        f"/api/scenario_generation_drafts/scenario-draft-plain/confirm",
        params={"branch": workspace["branch"]},
        json={"generate_acceptance_criteria": False},
        headers={"X-Model-Revision": str(await _revision(env, ids["workspace_id"]))},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["scenarioCount"] == 1
    assert body["acceptanceCriterionCount"] == 1
    assert body["projectId"] == workspace["project_id"]

    async with env.factory() as session:
        assert await session.scalar(select(func.count()).select_from(ScenarioModel)) == 1
        assert (
            await session.scalar(
                select(func.count()).select_from(ScenarioAcceptanceCriterionModel)
            )
            == 1
        )

    await _seed_scenario_draft(env, client, workspace, ids, user_id, "scenario-draft-generate")
    generated = await client.post(
        "/api/scenario_generation_drafts/scenario-draft-generate/confirm",
        params={"branch": workspace["branch"]},
        json={"generate_acceptance_criteria": True},
        headers={"X-Model-Revision": str(await _revision(env, ids["workspace_id"]))},
    )
    assert generated.status_code == 409, generated.text
    assert "llm_config_required" in generated.text
