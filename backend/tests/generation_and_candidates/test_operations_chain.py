"""A04-01 / A04-02：Web 单项编辑与共享应用命令共用同一条变更链。"""

import pytest
from sqlalchemy import func, select

from backend.application.errors import ApplicationError
from backend.database.model import (
    ActivityEventModel,
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    FeatureModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import (
    apply_via_application,
    create_feature,
    db_ids,
    logical_uuid,
    provision_workspace,
)


async def _count(session, model, *conditions) -> int:
    statement = select(func.count()).select_from(model)
    for condition in conditions:
        statement = statement.where(condition)
    return int(await session.scalar(statement) or 0)


async def _revision(session, workspace_id: int) -> int:
    return int(
        await session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
    )


@pytest.mark.asyncio
async def test_a04_01_web_and_application_produce_same_object_revision_audit(env):
    """同一合法修改从 Web 与共享应用执行后，对象、修订、影响与审计一致。"""
    client = env.make_client()
    user_id = await register(client, "a04-01@test.com")
    web = await provision_workspace(client, name="A04-01 Web")
    application = await provision_workspace(client, name="A04-01 Application")
    web_db = await db_ids(env, web["project_id"])
    app_db = await db_ids(env, application["project_id"])

    web_actor = await client.post(
        f"/api/projects/{web['project_id']}/actors",
        params={"branch": web["branch"]},
        json={"name": "复核员", "description": "负责复核"},
        headers={"X-Model-Revision": str(web["revision"])},
    )
    assert web_actor.status_code == 200, web_actor.text

    outcome = await apply_via_application(
        env,
        project_id=application["project_id"],
        branch=application["branch"],
        actor_user_id=user_id,
        operations=[
            {
                "op": "create",
                "kind": "actor",
                "fields": {"name": "复核员", "description": "负责复核"},
            }
        ],
        expected_revision=application["revision"],
        idempotency_key="a04-01-app-actor",
    )
    assert [item["change"] for item in outcome["affected"]] == ["create"]
    assert outcome["model_revision"] == application["revision"] + 1

    async with env.factory() as session:
        web_row = await session.scalar(
            select(ActorModel).where(ActorModel.workspace_id == web_db["workspace_id"])
        )
        app_row = await session.scalar(
            select(ActorModel).where(ActorModel.workspace_id == app_db["workspace_id"])
        )
        assert web_row is not None and app_row is not None
        assert (web_row.name, web_row.description, web_row.confirmation_status) == (
            app_row.name,
            app_row.description,
            app_row.confirmation_status,
        )

        assert await _revision(session, web_db["workspace_id"]) == web["revision"] + 1
        assert (
            await _revision(session, app_db["workspace_id"]) == application["revision"] + 1
        )

        web_audit = await session.scalar(
            select(AuditLogModel)
            .where(AuditLogModel.project_id == web_db["project_db_id"])
            .where(AuditLogModel.action_type == "create_actor")
        )
        app_audit = await session.scalar(
            select(AuditLogModel)
            .where(AuditLogModel.project_id == app_db["project_db_id"])
            .where(AuditLogModel.action_type == "create_actor")
        )
        assert web_audit is not None and app_audit is not None
        assert (web_audit.summary, web_audit.target_type) == (
            app_audit.summary,
            app_audit.target_type,
        )

        web_events = await _count(
            session,
            ActivityEventModel,
            ActivityEventModel.project_id == web_db["project_db_id"],
        )
        app_events = await _count(
            session,
            ActivityEventModel,
            ActivityEventModel.project_id == app_db["project_db_id"],
        )
        assert web_events == app_events and web_events >= 2


@pytest.mark.asyncio
async def test_a04_02_client_ref_batch_resolves_and_rolls_back_whole_group(env):
    """组合操作用组内 client_ref 解析临时依赖；中途引用错误整组回滚。"""
    client = env.make_client()
    user_id = await register(client, "a04-02@test.com")
    workspace = await provision_workspace(client, name="A04-02")
    ids = await db_ids(env, workspace["project_id"])

    actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "下单人", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert actor.status_code == 200, actor.text
    feature = await create_feature(
        client,
        workspace["project_id"],
        workspace["branch"],
        name="下单",
        revision=workspace["revision"] + 1,
    )
    assert feature.status_code == 200, feature.text
    revision = workspace["revision"] + 2

    async with env.factory() as session:
        actor_ref = {
            "kind": "actor",
            "logical_uuid": await logical_uuid(session, ActorModel, actor.json()["actor_id"]),
        }
        feature_ref = {
            "kind": "feature",
            "logical_uuid": await logical_uuid(
                session, FeatureModel, feature.json()["feature_id"]
            ),
        }

    outcome = await apply_via_application(
        env,
        project_id=workspace["project_id"],
        branch=workspace["branch"],
        actor_user_id=user_id,
        operations=[
            {
                "op": "create",
                "kind": "scenario",
                "client_ref": "new-scenario",
                "fields": {
                    "name": "下单成功",
                    "content": "已登录用户提交订单",
                    "feature": feature_ref,
                    "actor": actor_ref,
                },
            },
            {
                "op": "create",
                "kind": "acceptance_criterion",
                "fields": {
                    "content": "订单状态为已创建",
                    "scenario": {"kind": "scenario", "client_ref": "new-scenario"},
                },
            },
        ],
        expected_revision=revision,
        idempotency_key="a04-02-batch",
    )
    assert list(outcome["refs"]) == ["new-scenario"]
    assert [item["change"] for item in outcome["affected"]] == ["create", "create"]
    assert outcome["model_revision"] == revision + 1

    async with env.factory() as session:
        assert await _count(session, ScenarioModel) == 1
        assert await _count(session, ScenarioAcceptanceCriterionModel) == 1
        before = {
            "revision": await _revision(session, ids["workspace_id"]),
            "scenarios": await _count(session, ScenarioModel),
            "criteria": await _count(session, ScenarioAcceptanceCriterionModel),
            "audit": await _count(
                session,
                AuditLogModel,
                AuditLogModel.project_id == ids["project_db_id"],
            ),
            "events": await _count(
                session,
                ActivityEventModel,
                ActivityEventModel.project_id == ids["project_db_id"],
            ),
        }

    # 同一批中引用错误的临时对象：整组回滚，模型、修订、审计与事件都不变。
    with pytest.raises(ApplicationError) as failure:
        await apply_via_application(
            env,
            project_id=workspace["project_id"],
            branch=workspace["branch"],
            actor_user_id=user_id,
            operations=[
                {
                    "op": "create",
                    "kind": "scenario",
                    "client_ref": "rolled-back",
                    "fields": {
                        "name": "回滚场景",
                        "content": "",
                        "feature": feature_ref,
                        "actor": actor_ref,
                    },
                },
                {
                    "op": "create",
                    "kind": "acceptance_criterion",
                    "fields": {
                        "content": "不该落库",
                        "scenario": {"kind": "scenario", "client_ref": "missing-ref"},
                    },
                },
            ],
            expected_revision=before["revision"],
            idempotency_key="a04-02-rollback",
        )
    assert failure.value.code == "requirement_operation_invalid"
    assert failure.value.detail["reason"] == "unknown_client_ref"

    async with env.factory() as session:
        assert await _revision(session, ids["workspace_id"]) == before["revision"]
        assert await _count(session, ScenarioModel) == before["scenarios"]
        assert await _count(session, ScenarioAcceptanceCriterionModel) == before["criteria"]
        assert (
            await _count(
                session,
                AuditLogModel,
                AuditLogModel.project_id == ids["project_db_id"],
            )
            == before["audit"]
        )
        assert (
            await _count(
                session,
                ActivityEventModel,
                ActivityEventModel.project_id == ids["project_db_id"],
            )
            == before["events"]
        )
