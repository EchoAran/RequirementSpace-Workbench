"""A04 复验：场景、验收标准与范围的已生成草稿经共同执行链落库。"""

import base64

import pytest
from sqlalchemy import select

from backend.api.modules.requirements_core.scenario.application.acceptance_criteria_generation_service import (
    AcceptanceCriteriaGenerationService,
)
from backend.api.modules.requirements_core.scenario.application.scenario_generation_service import (
    ScenarioGenerationService,
)
from backend.api.modules.requirements_core.scope.application.scope_generation_service import (
    ScopeGenerationService,
)
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    FeatureModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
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


@pytest.mark.asyncio
async def test_scenario_draft_writes_scenarios_and_criteria_through_operations(env):
    client = env.make_client()
    await register(client, "a04-draft-scenario@test.com")
    workspace = await provision_workspace(client, name="A04 场景草稿")
    ids = await db_ids(env, workspace["project_id"])

    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "下单", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert feature.status_code == 200, feature.text
    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "买家", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"] + 1)},
    )
    assert actor.status_code == 200, actor.text

    async with env.factory() as session:
        feature_id = int(
            await session.scalar(select(FeatureModel.id).where(FeatureModel.name == "下单"))
        )
        actor_id = int(
            await session.scalar(select(ActorModel.id).where(ActorModel.name == "买家"))
        )
        result = await ScenarioGenerationService._persist_scenario_generation_draft(
            {
                "project_id": ids["project_db_id"],
                "scenarios": [
                    {
                        "feature_id": feature_id,
                        "actor_id": actor_id,
                        "scenario_name": "正常下单",
                        "scenario_content": "买家提交订单",
                        "acceptance_criteria": ["订单生成", "库存扣减"],
                    }
                ],
            },
            session,
            ids["workspace_id"],
        )
        await session.commit()

    assert result["scenario_count"] == 1
    assert result["acceptance_criterion_count"] == 2
    assert result["scenario_ids"] == [int(result["scenario_ids"][0])]
    assert result["scenario_logical_uuids"] == [str(result["scenario_logical_uuids"][0])]

    async with env.factory() as session:
        scenario = await session.scalar(select(ScenarioModel))
        assert scenario is not None
        assert scenario.name == "正常下单"
        assert scenario.feature_id == feature_id
        assert scenario.actor_id == actor_id
        assert scenario.confirmation_status == "ai_assumption"
        criteria = (
            await session.execute(
                select(ScenarioAcceptanceCriterionModel)
                .where(ScenarioAcceptanceCriterionModel.scenario_id == scenario.id)
                .order_by(ScenarioAcceptanceCriterionModel.position)
            )
        ).scalars().all()
        assert [item.content for item in criteria] == ["订单生成", "库存扣减"]
        assert [item.workspace_id for item in criteria] == [ids["workspace_id"]] * 2
    assert await _revision(env, ids["workspace_id"]) == workspace["revision"] + 2


@pytest.mark.asyncio
async def test_acceptance_criteria_draft_appends_through_operations(env):
    client = env.make_client()
    await register(client, "a04-draft-ac@test.com")
    workspace = await provision_workspace(client, name="A04 验收标准草稿")
    ids = await db_ids(env, workspace["project_id"])

    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "退款", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert feature.status_code == 200, feature.text
    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "买家", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"] + 1)},
    )
    assert actor.status_code == 200, actor.text
    async with env.factory() as session:
        feature_id = int(
            await session.scalar(select(FeatureModel.id).where(FeatureModel.name == "退款"))
        )
        actor_id = int(
            await session.scalar(select(ActorModel.id).where(ActorModel.name == "买家"))
        )
        scenario = ScenarioModel(
            project_id=ids["project_db_id"],
            workspace_id=ids["workspace_id"],
            feature_id=feature_id,
            actor_id=actor_id,
            name="退款到账",
            content="买家申请退款",
            confirmation_status="ai_assumption",
        )
        session.add(scenario)
        await session.commit()
        scenario_id = int(scenario.id)

    async with env.factory() as session:
        result = await AcceptanceCriteriaGenerationService._persist_acceptance_criteria_generation_draft(
            {
                "project_id": ids["project_db_id"],
                "scenario_ids": [scenario_id],
                "scenario_acceptance_criteria": [
                    {"scenario_id": scenario_id, "acceptance_criteria": ["原路退回"]}
                ],
            },
            session,
            ids["workspace_id"],
        )
        await session.commit()

    assert result["acceptance_criterion_count"] == 1
    async with env.factory() as session:
        criteria = (
            await session.execute(
                select(ScenarioAcceptanceCriterionModel).where(
                    ScenarioAcceptanceCriterionModel.scenario_id == scenario_id
                )
            )
        ).scalars().all()
        assert [item.content for item in criteria] == ["原路退回"]
        assert [item.position for item in criteria] == [1]


@pytest.mark.asyncio
async def test_scope_draft_preserves_pictures_and_kano_through_operations(env):
    client = env.make_client()
    await register(client, "a04-draft-scope@test.com")
    workspace = await provision_workspace(client, name="A04 范围草稿")
    ids = await db_ids(env, workspace["project_id"])

    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "结算", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert feature.status_code == 200, feature.text
    async with env.factory() as session:
        feature_id = int(
            await session.scalar(select(FeatureModel.id).where(FeatureModel.name == "结算"))
        )

    picture = base64.b64encode(b"\x89PNG-fake-positive").decode()
    draft = {
        "project_id": ids["project_db_id"],
        "scopes": [
            {
                "feature_id": feature_id,
                "scope_status": "current",
                "reason": "核心链路",
                "positive_summary": "减少对账成本",
                "negative_summary": "需要额外对账任务",
                "positive_picture_base64": picture,
                "negative_picture_base64": None,
                "kano_category": "must_be",
                "kano_category_name": "必备",
            }
        ],
    }

    async with env.factory() as session:
        result = await ScopeGenerationService._persist_scope_generation_draft(
            draft, session, ids["workspace_id"]
        )
        await session.commit()

    assert result["scope_count"] == 1
    async with env.factory() as session:
        scope = await session.scalar(select(ScopeModel))
        assert scope.status == "current"
        assert scope.reason == "核心链路"
        assert scope.positive_summary == "减少对账成本"
        assert scope.positive_picture == b"\x89PNG-fake-positive"
        assert scope.negative_picture is None
        assert scope.kano_category == "must_be"
        assert scope.kano_category_name == "必备"
        assert scope.confirmation_status == "ai_assumption"

    # 再次确认同一范围：update 路径覆盖摘要与 Kano，缺图时清空既有图片。
    draft["scopes"][0].update(
        {
            "scope_status": "postponed",
            "reason": "排期后移",
            "positive_summary": "暂不投入",
            "negative_summary": "",
            "positive_picture_base64": None,
            "kano_category": "nice_to_have",
            "kano_category_name": "期望",
        }
    )
    async with env.factory() as session:
        await ScopeGenerationService._persist_scope_generation_draft(
            draft, session, ids["workspace_id"]
        )
        await session.commit()

    async with env.factory() as session:
        scopes = (await session.execute(select(ScopeModel))).scalars().all()
        assert len(scopes) == 1
        scope = scopes[0]
        assert scope.status == "postponed"
        assert scope.reason == "排期后移"
        assert scope.positive_summary == "暂不投入"
        assert scope.positive_picture is None
        assert scope.kano_category == "nice_to_have"
        assert scope.kano_category_name == "期望"
