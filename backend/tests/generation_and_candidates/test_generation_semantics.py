"""A04-06：生成候选的追加、替换与合并语义，以及目标分支之外的边界。"""

import uuid

import pytest
from sqlalchemy import select

from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    DomainRuleModel,
    FeatureModel,
    GenerativeDraftModel,
    RequirementBranchModel,
    RuleLinkModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import db_ids, provision_workspace


async def _workspace_revision(session, workspace_id: int) -> int:
    return int(
        await session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
    )


async def _main_workspace_id(session, project_db_id: int) -> int:
    main = await session.scalar(
        select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_db_id,
            RequirementBranchModel.name == "main",
        )
    )
    return int(
        await session.scalar(
            select(BranchWorkspaceModel.id).where(
                BranchWorkspaceModel.branch_id == main.id
            )
        )
    )


async def _seed_choice_group(
    env,
    *,
    project_db_id: int,
    workspace_id: int,
    draft_type: str,
    payload: dict,
    apply_behavior: str,
) -> int:
    async with env.factory() as session:
        group = ChoiceGroupModel(
            project_id=project_db_id,
            workspace_id=workspace_id,
            status="open",
            selection_mode="single",
            generation_type=draft_type,
            candidate_count=1,
            success_count=1,
            failure_count=0,
        )
        session.add(group)
        await session.flush()
        choice = ChoiceModel(
            choice_group_id=group.id,
            workspace_id=workspace_id,
            title=f"{draft_type} 候选",
            rationale="生成结果",
            status="candidate",
            patch={},
            payload=payload,
            draft_type=draft_type,
            apply_mode="draft_payload",
            preview={"apply_behavior": apply_behavior},
        )
        session.add(choice)
        await session.commit()
        return choice.id


@pytest.mark.asyncio
async def test_a04_06_generation_candidates_keep_declared_semantics(env):
    """替换删除目标分支既有参与者；追加保留既有；合并保留既有规则；main 不被越界改动。"""
    client = env.make_client()
    user_id = await register(client, "a04-06@test.com")
    workspace = await provision_workspace(client, name="A04-06")
    ids = await db_ids(env, workspace["project_id"])
    async with env.factory() as session:
        main_workspace_id = await _main_workspace_id(session, ids["project_db_id"])
        main_revision_before = await _workspace_revision(session, main_workspace_id)

    old_actor = await client.post(
        f"/api/projects/{workspace['project_id']}/actors",
        params={"branch": workspace["branch"]},
        json={"name": "旧参与者", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"])},
    )
    assert old_actor.status_code == 200, old_actor.text
    feature = await client.post(
        f"/api/projects/{workspace['project_id']}/features",
        params={"branch": workspace["branch"]},
        json={"name": "对账", "description": ""},
        headers={"X-Model-Revision": str(workspace["revision"] + 1)},
    )
    assert feature.status_code == 200, feature.text
    existing_rule = await client.post(
        f"/api/projects/{workspace['project_id']}/rules",
        params={"branch": workspace["branch"]},
        json={"title": "已有规则", "statement": "人工维护的规则"},
        headers={"X-Model-Revision": str(workspace["revision"] + 2)},
    )
    assert existing_rule.status_code in (200, 201), existing_rule.text

    async with env.factory() as session:
        feature_uuid = await session.scalar(
            select(FeatureModel.logical_uuid).where(
                FeatureModel.id == feature.json()["feature_id"]
            )
        )

    # 1) 替换：参与者候选按 overwrite 语义替换目标工作区参与者列表。
    actor_choice_id = await _seed_choice_group(
        env,
        project_db_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        draft_type="actor",
        payload={
            "project_id": ids["project_db_id"],
            "actors": [
                {"actor_name": "新参与者一", "actor_description": "外部提议"},
                {"actor_name": "新参与者二", "actor_description": ""},
            ],
        },
        apply_behavior="overwrite",
    )
    overwritten = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{actor_choice_id}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": f"a04-06-overwrite-{uuid.uuid4()}",
            "X-Model-Revision": str(workspace["revision"] + 3),
        },
    )
    assert overwritten.status_code == 200, overwritten.text

    async with env.factory() as session:
        names = sorted(
            (
                await session.execute(
                    select(ActorModel.name).where(
                        ActorModel.workspace_id == ids["workspace_id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert names == ["新参与者一", "新参与者二"]
        assert await _workspace_revision(session, ids["workspace_id"]) == (
            workspace["revision"] + 4
        )

    # 2) 追加：生成草稿确认只追加参与者，既有参与者保持不动。
    draft_id = f"a04-06-draft-{uuid.uuid4().hex[:12]}"
    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=draft_id,
                draft_type="actor",
                project_id=ids["project_db_id"],
                owner_user_id=user_id,
                payload={
                    "project_id": ids["project_db_id"],
                    "actors": [{"actor_name": "追加参与者", "actor_description": ""}],
                },
            )
        )
        await session.commit()

    appended = await client.post(
        f"/api/actor_generation_drafts/{draft_id}/confirm",
        params={"branch": workspace["branch"]},
        headers={"X-Model-Revision": str(workspace["revision"] + 4)},
    )
    assert appended.status_code == 200, appended.text

    async with env.factory() as session:
        names = sorted(
            (
                await session.execute(
                    select(ActorModel.name).where(
                        ActorModel.workspace_id == ids["workspace_id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert names == ["新参与者一", "新参与者二", "追加参与者"]

    # 3) 合并：规则候选只新增规则与来源关联，既有规则保持不动。
    rule_choice_id = await _seed_choice_group(
        env,
        project_db_id=ids["project_db_id"],
        workspace_id=ids["workspace_id"],
        draft_type="rule",
        payload={
            "project_id": ids["project_db_id"],
            "rules": [
                {
                    "temp_id": "rule-1",
                    "title": "对账规则",
                    "statement": "每日对账一次",
                    "source_links": [
                        {
                            "target_kind": "feature",
                            "target_logical_uuid": feature_uuid,
                            "context_text": "来自功能描述",
                        }
                    ],
                }
            ],
        },
        apply_behavior="merge",
    )
    merged = await client.post(
        f"/api/projects/{workspace['project_id']}/choices/{rule_choice_id}/accept",
        params={"branch": workspace["branch"]},
        headers={
            "Idempotency-Key": f"a04-06-merge-{uuid.uuid4()}",
            "X-Model-Revision": str(workspace["revision"] + 5),
        },
    )
    assert merged.status_code == 200, merged.text

    async with env.factory() as session:
        titles = sorted(
            (
                await session.execute(
                    select(DomainRuleModel.title).where(
                        DomainRuleModel.workspace_id == ids["workspace_id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert titles == ["对账规则", "已有规则"]
        link = await session.scalar(
            select(RuleLinkModel).where(RuleLinkModel.workspace_id == ids["workspace_id"])
        )
        assert link is not None
        assert (link.target_kind, link.target_logical_uuid) == ("feature", feature_uuid)
        assert link.link_purpose == "source"

        # 非目标分支：main 的修订与事实都不受影响。
        assert await _workspace_revision(session, main_workspace_id) == main_revision_before
        assert (
            await session.scalar(
                select(ActorModel.id).where(ActorModel.workspace_id == main_workspace_id)
            )
            is None
        )
        assert (
            await session.scalar(
                select(FeatureModel.id).where(FeatureModel.workspace_id == main_workspace_id)
            )
            is None
        )
