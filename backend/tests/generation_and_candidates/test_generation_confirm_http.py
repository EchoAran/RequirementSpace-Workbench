"""A04 复验：功能与流程生成确认经真实 HTTP 与共同执行器落库。"""

import pytest
from sqlalchemy import func, select

from backend.api.modules.decision_workflow.public import GenerativeDraftStore
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    DomainRuleModel,
    FeatureModel,
    FeatureRelationModel,
    FlowModel,
    FlowStepModel,
    FlowTransitionModel,
    GenerativeDraftModel,
    ProjectModel,
    RequirementBranchModel,
    RuleLinkModel,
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


async def _branch_state(env, project_db_id: int, branch_public_id: str) -> dict:
    async with env.factory() as session:
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.public_id == branch_public_id,
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == branch.id)
        )
        main = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.name == "main",
            )
        )
        main_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == main.id)
        )
        return {
            "branch_name": branch.name,
            "head_commit_id": branch.head_commit_id,
            "workspace_id": int(workspace.id),
            "revision": int(workspace.model_revision),
            "main_workspace_id": int(main_workspace.id),
        }


async def _seed_draft(env, *, owner_user_id, project_db_id, workspace_id, draft_type, payload, draft_id):
    async with env.factory() as session:
        await GenerativeDraftStore.save_draft(
            project_id=project_db_id,
            draft_id=draft_id,
            draft_type=draft_type,
            payload={
                "project_id": project_db_id,
                "workspace_id": workspace_id,
                "branch_name": None,
                "head_commit_id": None,
                **payload,
            },
            owner_user_id=owner_user_id,
            session=session,
        )
        await session.commit()


@pytest.mark.asyncio
async def test_feature_generation_confirm_http_writes_tree_through_executor(env):
    client = env.make_client()
    user_id = await register(client, "a04-feature-confirm@test.com")
    workspace = await provision_workspace(client, name="A04 功能确认")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    state = await _branch_state(env, project_db_id, workspace["branch"])

    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "买家", "description": ""},
        headers={"X-Model-Revision": str(state["revision"])},
    )
    assert actor.status_code == 200, actor.text
    actor_id = int(actor.json()["actor_id"])
    state = await _branch_state(env, project_db_id, workspace["branch"])

    await _seed_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        workspace_id=state["workspace_id"],
        draft_type="feature",
        draft_id="feature-draft-http",
        payload={
            "features": [
                {
                    "feature_number": "F001",
                    "feature_name": "结算",
                    "feature_description": "根功能",
                    "actor_ids": [],
                },
                {
                    "feature_number": "F001-001",
                    "feature_name": "下单",
                    "feature_description": "子功能",
                    "actor_ids": [actor_id],
                },
            ]
        },
    )

    confirmed = await client.post(
        "/api/feature_generation_drafts/feature-draft-http/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(state["revision"])},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["projectId"] == workspace["project_id"]
    assert body["featureCount"] == 2
    assert body["message"] == "features_created"

    async with env.factory() as session:
        features = (
            await session.execute(
                select(FeatureModel)
                .where(FeatureModel.workspace_id == state["workspace_id"])
                .order_by(FeatureModel.id)
            )
        ).scalars().all()
        assert [item.name for item in features] == ["结算", "下单"]
        relation = await session.scalar(
            select(FeatureRelationModel).where(
                FeatureRelationModel.parent_feature_id == features[0].id,
                FeatureRelationModel.child_feature_id == features[1].id,
            )
        )
        assert relation is not None and relation.position == 1
        assert await session.scalar(
            select(func.count())
            .select_from(FeatureModel)
            .where(FeatureModel.workspace_id == state["main_workspace_id"])
        ) == 0
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "feature-draft-http"
                )
            )
        ) is None
    after = await _branch_state(env, project_db_id, workspace["branch"])
    assert after["revision"] == state["revision"] + 1


@pytest.mark.asyncio
async def test_flow_generation_confirm_http_writes_graph_through_executor(env):
    client = env.make_client()
    user_id = await register(client, "a04-flow-confirm@test.com")
    workspace = await provision_workspace(client, name="A04 流程确认")
    project_db_id = await _project_db_id(env, workspace["project_id"])
    state = await _branch_state(env, project_db_id, workspace["branch"])

    def _headers(revision: int) -> dict:
        return {"X-Model-Revision": str(revision)}

    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "买家", "description": ""},
        headers=_headers(state["revision"]),
    )
    assert actor.status_code == 200, actor.text
    actor_id = int(actor.json()["actor_id"])
    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "结算", "description": ""},
        headers=_headers(state["revision"] + 1),
    )
    assert feature.status_code == 200, feature.text
    feature_id = int(feature.json()["feature_id"])
    rule = await client.post(
        f"/api/projects/{workspace['project_id']}/rules",
        params={"branch": workspace["branch"]},
        json={"title": "支付规则", "statement": "支付需二次确认"},
        headers=_headers(state["revision"] + 2),
    )
    assert rule.status_code in (200, 201), rule.text
    async with env.factory() as session:
        rule_uuid = str(
            await session.scalar(
                select(DomainRuleModel.logical_uuid).where(
                    DomainRuleModel.title == "支付规则"
                )
            )
        )
    state = await _branch_state(env, project_db_id, workspace["branch"])

    await _seed_draft(
        env,
        owner_user_id=user_id,
        project_db_id=project_db_id,
        workspace_id=state["workspace_id"],
        draft_type="flow",
        draft_id="flow-draft-http",
        payload={
            "business_objects": [
                {
                    "business_object_number": "BO-001",
                    "business_object_name": "订单",
                    "business_object_description": "待支付订单",
                    "business_object_attributes": [
                        {
                            "business_object_attribute_name": "amount",
                            "business_object_attribute_description": "金额",
                            "business_object_attribute_type": "decimal",
                            "business_object_attribute_example": None,
                        }
                    ],
                }
            ],
            "flows": [
                {
                    "flow_name": "下单流程",
                    "flow_description": "提交并确认",
                    "feature_ids": [feature_id],
                    "rule_refs": [rule_uuid],
                    "flow_steps": [
                        {
                            "step_number": "S-001",
                            "step_name": "提交订单",
                            "step_description": "",
                            "step_type": "actorAction",
                            "actor_ids": [actor_id],
                            "input_business_object_numbers": [],
                            "output_business_object_numbers": ["BO-001"],
                            "rule_refs": [rule_uuid],
                        },
                        {
                            "step_number": "S-002",
                            "step_name": "确认支付",
                            "step_description": "",
                            "step_type": "systemAction",
                            "actor_ids": [],
                            "input_business_object_numbers": ["BO-001"],
                            "output_business_object_numbers": [],
                        },
                    ],
                    "transitions": [
                        {
                            "source_step_number": "S-001",
                            "target_step_number": "S-002",
                            "label": "提交成功",
                            "is_default": True,
                            "rule_refs": [rule_uuid],
                        }
                    ],
                }
            ],
        },
    )

    confirmed = await client.post(
        "/api/flow_generation_drafts/flow-draft-http/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(state["revision"])},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["projectId"] == workspace["project_id"]
    assert body["businessObjectCount"] == 1
    assert body["flowCount"] == 1
    assert body["flowStepCount"] == 2
    assert body["message"] == "flows_created"

    async with env.factory() as session:
        business_object = await session.scalar(
            select(BusinessObjectModel).where(
                BusinessObjectModel.workspace_id == state["workspace_id"]
            )
        )
        assert business_object.name == "订单"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(BusinessObjectAttributeModel)
                .where(
                    BusinessObjectAttributeModel.business_object_id == business_object.id
                )
            )
        ) == 1
        flow = await session.scalar(
            select(FlowModel).where(FlowModel.workspace_id == state["workspace_id"])
        )
        assert flow.name == "下单流程"
        steps = (
            await session.execute(
                select(FlowStepModel)
                .where(FlowStepModel.flow_id == flow.id)
                .order_by(FlowStepModel.position)
            )
        ).scalars().all()
        assert [item.name for item in steps] == ["提交订单", "确认支付"]
        transition = await session.scalar(
            select(FlowTransitionModel).where(
                FlowTransitionModel.flow_id == flow.id
            )
        )
        assert (transition.source_step_id, transition.target_step_id) == (
            steps[0].id,
            steps[1].id,
        )
        assert transition.origin == "ai_generated"
        assert transition.confirmation_status == "confirmed"
        links = (
            await session.execute(
                select(RuleLinkModel).where(
                    RuleLinkModel.workspace_id == state["workspace_id"]
                )
            )
        ).scalars().all()
        assert sorted(item.target_kind for item in links) == [
            "flow",
            "flow_step",
            "flow_transition",
        ]
        assert (
            await session.scalar(
                select(func.count())
                .select_from(BusinessObjectModel)
                .where(BusinessObjectModel.workspace_id == state["main_workspace_id"])
            )
        ) == 0
        assert (
            await session.scalar(
                select(GenerativeDraftModel.id).where(
                    GenerativeDraftModel.draft_id == "flow-draft-http"
                )
            )
        ) is None
    after = await _branch_state(env, project_db_id, workspace["branch"])
    assert after["revision"] == state["revision"] + 1
