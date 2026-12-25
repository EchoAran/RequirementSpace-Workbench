"""A03-04～A03-05：候选接受落在可编辑分支、main 保持基线、双会话分支隔离。"""

import uuid

import pytest
from sqlalchemy import func, select

from backend.api.modules.project_lifecycle.application.creation_choice_service import (
    ProjectCreationChoiceAdapter,
)
from backend.database.model import (
    ActorModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    FeatureModel,
    GenerativeDraftModel,
    GherkinSpecModel,
    KnowledgeWorkspaceModel,
    ProjectModel,
    PrototypePreviewModel,
    RequirementBranchModel,
    RequirementCommitModel,
)
from backend.tests.project_lifecycle.helpers import (
    create_actor,
    create_knowledge_workspace,
    provision,
    register,
)

CANDIDATE_PAYLOAD = {
    "project_preview": {"project_name": "生成项目", "project_description": "生成描述"},
    "user_requirements": "生成内容不得写入 main",
    "actors": [
        {"actor_number": 1, "actor_name": "产品经理", "actor_description": "定义需求"}
    ],
    "features": [
        {
            "feature_number": "1",
            "feature_name": "需求澄清",
            "feature_description": "对话澄清",
            "actor_numbers": [1],
        }
    ],
}


async def _seed_creation_draft(env, owner_user_id: int) -> str:
    draft_id = uuid.uuid4().hex
    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=draft_id,
                project_id=None,
                draft_type="project_creation",
                payload=dict(CANDIDATE_PAYLOAD),
                owner_user_id=owner_user_id,
            )
        )
        await session.commit()
    return draft_id


async def _main_state_actor_count(session, project_db_id: int) -> int:
    main_branch = await session.scalar(
        select(RequirementBranchModel).where(
            RequirementBranchModel.project_id == project_db_id,
            RequirementBranchModel.is_default.is_(True),
        )
    )
    main_workspace = await session.scalar(
        select(BranchWorkspaceModel).where(
            BranchWorkspaceModel.branch_id == main_branch.id
        )
    )
    return int(
        await session.scalar(
            select(func.count())
            .select_from(ActorModel)
            .where(ActorModel.workspace_id == main_workspace.id)
        )
        or 0
    )


async def test_a03_04_confirm_draft_writes_only_to_editable_branch(env):
    """A03-04：接受建项草稿把生成内容写入编辑分支，main 只留意图与基线。"""
    client = env.make_client()
    user_id = await register(client, "a03-04-draft@test.com")
    draft_id = await _seed_creation_draft(env, user_id)

    response = await client.post(f"/api/project_creation_drafts/{draft_id}/confirm")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["projectName"] == "生成项目"
    assert body["editableBranchName"] == f"task-{user_id}"
    # 生成内容写入编辑分支即为一次初始化期模型变化：修订与游标都要反映它。
    assert body["modelRevision"] == 2
    assert body["activityCursor"] == f"workspace:{body['editableBranchId']}:1"

    async with env.factory() as session:
        project = await session.scalar(select(ProjectModel))
        editable_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == body["editableBranchId"]
            )
        )
        editable_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == editable_branch.id
            )
        )
        actors = (
            await session.execute(
                select(ActorModel).where(
                    ActorModel.workspace_id == editable_workspace.id
                )
            )
        ).scalars().all()
        assert [actor.name for actor in actors] == ["产品经理"]
        assert editable_workspace.model_revision == 2
        assert await _main_state_actor_count(session, project.id) == 0

        commit = await session.scalar(select(RequirementCommitModel))
        assert "产品经理" not in commit.state_json
        # 草稿终态保留在行上：同一草稿的等价确认可判定，不再靠删行掩盖竞态。
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        assert draft is not None
        assert draft.payload["status"] == "resolved"
        assert draft.payload["resolved_project_id"] == body["projectId"]
        assert draft.resolved_at is not None
        assert draft.resolution_payload["kind"] == "accepted"
        assert draft.resolution_payload["result"]["project_id"] == body["projectId"]


async def test_a03_04_defer_binds_knowledge_and_single_workspace(env):
    """A03-04：暂缓绑定已选知识，且候选组与候选行指向同一编辑工作区。"""
    owner = env.make_client()
    user_id = await register(owner, "a03-04-defer@test.com")
    knowledge_public_id = await create_knowledge_workspace(owner)
    group_id = f"pcg_{uuid.uuid4().hex[:12]}"

    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=group_id,
                project_id=None,
                draft_type="project_creation_choice_group",
                owner_user_id=user_id,
                payload={
                    "choice_group_id": group_id,
                    "status": "open",
                    "generation_type": "project_creation",
                    "user_requirements": "暂缓建立项目",
                    "knowledge_workspace_id": knowledge_public_id,
                    "candidate_count": 2,
                    "success_count": 2,
                    "failure_count": 0,
                    "choices": [
                        {
                            "id": "choice-1",
                            "title": "方案一",
                            "rationale": "",
                            "status": "candidate",
                            "draft_type": "project_creation",
                            "apply_mode": "draft_payload",
                            "payload": dict(CANDIDATE_PAYLOAD),
                        },
                        {
                            "id": "choice-2",
                            "title": "方案二",
                            "rationale": "",
                            "status": "candidate",
                            "draft_type": "project_creation",
                            "apply_mode": "draft_payload",
                            "payload": dict(CANDIDATE_PAYLOAD),
                        },
                    ],
                },
            )
        )
        await session.commit()

    response = await owner.post(f"/api/project_creation_choice_groups/{group_id}/defer")
    assert response.status_code == 200, response.text
    body = response.json()

    async with env.factory() as session:
        project = await session.scalar(select(ProjectModel))
        knowledge = await session.scalar(
            select(KnowledgeWorkspaceModel).where(
                KnowledgeWorkspaceModel.public_id == knowledge_public_id
            )
        )
        assert knowledge.project_id == project.id
        assert knowledge.status == "attached"

        editable_branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == body["editableBranchId"]
            )
        )
        editable_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == editable_branch.id
            )
        )
        migrated_group = await session.scalar(
            select(ChoiceGroupModel).where(ChoiceGroupModel.project_id == project.id)
        )
        migrated_choices = (
            await session.execute(
                select(ChoiceModel).where(
                    ChoiceModel.choice_group_id == migrated_group.id
                )
            )
        ).scalars().all()
        assert migrated_group.workspace_id == editable_workspace.id
        assert [choice.workspace_id for choice in migrated_choices] == [
            editable_workspace.id,
            editable_workspace.id,
        ]
        assert len(migrated_choices) == 2


async def test_a03_04_existing_project_requires_explicit_branch_and_revision(env):
    """A03-04：已有项目替换创建型候选必须给出显式分支，并按当前修订做 CAS。"""
    owner = env.make_client()
    await register(owner, "a03-04-existing@test.com")
    created = await provision(owner, name="已有项目", intent="已有项目的原始意图")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    editable_branch_id = body["editableBranchId"]

    other_branch = await owner.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "task-other"},
    )
    assert other_branch.status_code == 201, other_branch.text
    other_branch_id = other_branch.json()["public_id"]

    # 采纳已生成内容不调用工作台模型：账号没有任何模型配置也可以执行。
    async with env.factory() as session:
        project = await session.scalar(select(ProjectModel))
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == editable_branch_id
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == branch.id
            )
        )
        other = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == other_branch_id
            )
        )
        other_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == other.id
            )
        )
        source_actor = ActorModel(
            project_id=project.id,
            workspace_id=workspace.id,
            name="被替换的参与者",
            description="",
        )
        session.add(source_actor)
        other_actor = ActorModel(
            project_id=project.id,
            workspace_id=other_workspace.id,
            name="另一分支参与者",
            description="",
        )
        session.add(other_actor)
        await session.flush()
        other_feature = FeatureModel(
            project_id=project.id,
            workspace_id=other_workspace.id,
            name="另一分支功能",
            description="",
        )
        session.add(other_feature)
        await session.flush()
        session.add(
            GherkinSpecModel(
                project_id=project.id,
                feature_id=other_feature.id,
                actor_id=other_actor.id,
                gherkin_json={"scenarios": ["另一分支场景"]},
            )
        )
        session.add(
            PrototypePreviewModel(
                project_id=project.id,
                status="ready",
                source="placeholder",
            )
        )
        group = ChoiceGroupModel(
            project_id=project.id,
            workspace_id=workspace.id,
            status="open",
            generation_type="project_creation",
            candidate_count=1,
            success_count=1,
        )
        session.add(group)
        await session.flush()
        choice = ChoiceModel(
            workspace_id=workspace.id,
            choice_group_id=group.id,
            title="创建型候选",
            rationale="替换当前分支内容",
            status="candidate",
            patch={},
            payload=dict(CANDIDATE_PAYLOAD),
            draft_type="project_creation",
            apply_mode="draft_payload",
        )
        session.add(choice)
        await session.commit()
        choice_id = choice.id
        workspace_id = workspace.id
        other_workspace_id = other_workspace.id

    accept_url = f"/api/projects/{project_id}/choices/{choice_id}/accept"

    stale = await owner.post(
        accept_url,
        params={"branch": editable_branch_id},
        headers={"X-Model-Revision": "99"},
    )
    assert stale.status_code == 409, stale.text

    accepted = await owner.post(
        accept_url,
        params={"branch": editable_branch_id},
        headers={"X-Model-Revision": "1"},
    )
    assert accepted.status_code == 200, accepted.text

    async with env.factory() as session:
        actors = (
            await session.execute(
                select(ActorModel).where(ActorModel.workspace_id == workspace_id)
            )
        ).scalars().all()
        assert [actor.name for actor in actors] == ["产品经理"]
        project = await session.scalar(select(ProjectModel))
        # 项目级元数据不属于候选采纳的写入范围。
        assert project.user_requirements == "已有项目的原始意图"
        assert project.name == "已有项目"
        assert await _main_state_actor_count(session, project.id) == 0
        # 其他分支与项目级派生物不在替换范围内。
        other_actors = (
            await session.execute(
                select(ActorModel).where(ActorModel.workspace_id == other_workspace_id)
            )
        ).scalars().all()
        assert [actor.name for actor in other_actors] == ["另一分支参与者"]
        other_gherkin = (
            await session.execute(select(GherkinSpecModel))
        ).scalars().all()
        assert [row.gherkin_json for row in other_gherkin] == [{"scenarios": ["另一分支场景"]}]
        assert await session.scalar(select(func.count()).select_from(PrototypePreviewModel)) == 1

    adapter = ProjectCreationChoiceAdapter()
    with pytest.raises(ValueError, match="creation_choice_requires_explicit_workspace"):
        await adapter.apply_candidate(dict(CANDIDATE_PAYLOAD), None, project_id=1)


async def test_a03_05_two_sessions_write_their_own_branch(env):
    """A03-05：两个会话各自选择分支，写请求落在各自目标且互不覆盖。"""
    owner = env.make_client()
    await register(owner, "a03-05@test.com")
    created = await provision(owner, name="双会话", intent="两个会话各自编辑")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    first_branch = body["editableBranchId"]

    second_branch_response = await owner.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "task-second"},
    )
    assert second_branch_response.status_code == 201, second_branch_response.text
    second_branch = second_branch_response.json()["public_id"]

    session_a = env.make_client()
    session_b = env.make_client()
    for client in (session_a, session_b):
        login = await client.post(
            "/api/auth/login",
            json={"email": "a03-05@test.com", "password": "password123"},
        )
        assert login.status_code == 200, login.text

    written_a = await create_actor(
        session_a, project_id, first_branch, name="会话A角色", revision=1
    )
    assert written_a.status_code == 200, written_a.text
    written_b = await create_actor(
        session_b, project_id, second_branch, name="会话B角色", revision=1
    )
    assert written_b.status_code == 200, written_b.text

    # 会话 A 切到第二条分支后写入，不得改写会话 B 已写入的目标。
    switched = await create_actor(
        session_a, project_id, second_branch, name="会话A切换后角色", revision=2
    )
    assert switched.status_code == 200, switched.text
    still_b = await create_actor(
        session_b, project_id, first_branch, name="会话B继续写自己的分支", revision=2
    )
    assert still_b.status_code == 200, still_b.text

    async with env.factory() as session:
        branches = (
            await session.execute(
                select(RequirementBranchModel).where(
                    RequirementBranchModel.project_id == 1
                )
            )
        ).scalars().all()
        by_public = {branch.public_id: branch for branch in branches}
        workspaces = {
            branch.public_id: await session.scalar(
                select(BranchWorkspaceModel).where(
                    BranchWorkspaceModel.branch_id == branch.id
                )
            )
            for branch in branches
        }
        actors = {}
        for public_id, workspace in workspaces.items():
            rows = (
                await session.execute(
                    select(ActorModel).where(ActorModel.workspace_id == workspace.id)
                )
            ).scalars().all()
            actors[public_id] = sorted(actor.name for actor in rows)

        assert actors[first_branch] == sorted(["会话A角色", "会话B继续写自己的分支"])
        assert actors[second_branch] == sorted(["会话B角色", "会话A切换后角色"])
        main_branch = by_public[body["mainBranchId"]]
        assert actors[main_branch.public_id] == []
        assert workspaces[first_branch].model_revision == 3
        assert workspaces[second_branch].model_revision == 3
