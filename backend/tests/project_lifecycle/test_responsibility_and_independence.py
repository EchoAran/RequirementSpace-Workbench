"""A03-06～A03-07：分支负责人、撤权即时生效，以及生成/比较不隐式建项。"""

from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from backend.api.modules.project_lifecycle.application.creation_service import (
    LocalActorFeaturePreviewGenerator,
)
from backend.core.generators.actors_generator import ActorsGenerator
from backend.core.generators.features_generator import FeaturesGenerator
from backend.integration.skill_backed_services.project_creation_service import (
    SkillBackedActorFeaturePreviewGenerator,
)
from backend.database.model import (
    ActivityEventModel,
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    GenerativeDraftModel,
    OperationReceiptModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
)
from backend.tests.project_lifecycle.helpers import (
    add_member,
    create_actor,
    login,
    provision,
    register,
)


async def _count(session, model) -> int:
    return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def _member_id(client, project_id: str, email: str) -> int:
    response = await client.get(f"/api/projects/{project_id}/members")
    assert response.status_code == 200, response.text
    for member in response.json():
        if member["email"] == email:
            return int(member["memberId"])
    raise AssertionError(f"member {email} not found")


async def _workspace(session, branch_public_id: str):
    branch = await session.scalar(
        select(RequirementBranchModel).where(
            RequirementBranchModel.public_id == branch_public_id
        )
    )
    return branch, await session.scalar(
        select(BranchWorkspaceModel).where(BranchWorkspaceModel.branch_id == branch.id)
    )


async def test_a03_06_transfer_same_key_different_target_conflicts(env):
    """A03-06：分支是稳定资源、接收人是业务载荷；同键换人必须是 409 且无副作用。"""
    owner = env.make_client()
    await register(owner, "a03-06-idem-owner@test.com")
    created = await provision(owner, name="幂等转交", intent="验证转交幂等")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    branch_id = body["editableBranchId"]

    first_editor = env.make_client()
    first_id = await register(first_editor, "a03-06-idem-a@test.com")
    second_editor = env.make_client()
    second_id = await register(second_editor, "a03-06-idem-b@test.com")
    await add_member(owner, project_id, "a03-06-idem-a@test.com", "editor")
    await add_member(owner, project_id, "a03-06-idem-b@test.com", "editor")

    url = f"/api/projects/{project_id}/branches/{branch_id}/responsible"
    key = {"Idempotency-Key": "k-a03-06-transfer"}

    transferred = await owner.patch(url, json={"responsible_user_id": first_id}, headers=key)
    assert transferred.status_code == 200, transferred.text

    async with env.factory() as session:
        _branch, workspace = await _workspace(session, branch_id)
        revision_before = workspace.model_revision
        receipts_before = await _count(session, OperationReceiptModel)
        audits_before = await _count(session, AuditLogModel)
        events_before = await _count(session, ActivityEventModel)

    replayed = await owner.patch(url, json={"responsible_user_id": first_id}, headers=key)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == transferred.json()

    conflict = await owner.patch(url, json={"responsible_user_id": second_id}, headers=key)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    async with env.factory() as session:
        branch, workspace = await _workspace(session, branch_id)
        assert branch.responsible_user_id == first_id
        assert workspace.model_revision == revision_before
        assert await _count(session, OperationReceiptModel) == receipts_before
        assert await _count(session, AuditLogModel) == audits_before
        assert await _count(session, ActivityEventModel) == events_before


async def test_a03_06_responsible_transfer_and_revocation(env):
    """A03-06：转交前后与撤权后的真实写权限，历史与被拒绝操作无副作用。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-06-owner@test.com")
    created = await provision(owner, name="负责人项目", intent="验证负责人写权限")
    assert created.status_code == 200, created.text
    body = created.json()
    project_id = body["projectId"]
    branch_id = body["editableBranchId"]

    editor = env.make_client()
    editor_id = await register(editor, "a03-06-editor@test.com")
    viewer = env.make_client()
    viewer_id = await register(viewer, "a03-06-viewer@test.com")
    await add_member(owner, project_id, "a03-06-editor@test.com", "editor")
    await add_member(owner, project_id, "a03-06-viewer@test.com", "viewer")

    # 转交前：普通 editor 不是负责人，不能写这条分支。
    before_transfer = await create_actor(
        editor, project_id, branch_id, name="转交前写入", revision=1
    )
    assert before_transfer.status_code == 403, before_transfer.text

    async with env.factory() as session:
        _branch, workspace = await _workspace(session, branch_id)
        revision_before = workspace.model_revision
        actors_before = await _count(session, ActorModel)
        audits_before = await _count(session, AuditLogModel)
        events_before = await _count(session, ActivityEventModel)
        receipts_before = await _count(session, OperationReceiptModel)

    # 转移目标必须是当前有效的 editor 及以上成员。
    transfer = await owner.patch(
        f"/api/projects/{project_id}/branches/{branch_id}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert transfer.status_code == 200, transfer.text
    assert transfer.json()["responsible_user_id"] == editor_id

    # 非 owner/admin 不能转交。
    forbidden_transfer = await editor.patch(
        f"/api/projects/{project_id}/branches/{branch_id}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert forbidden_transfer.status_code == 403, forbidden_transfer.text

    # 转交后：新负责人可写，创建人历史保留。
    after_transfer = await create_actor(
        editor, project_id, branch_id, name="转交后写入", revision=revision_before
    )
    assert after_transfer.status_code == 200, after_transfer.text

    async with env.factory() as session:
        branch, workspace = await _workspace(session, branch_id)
        assert branch.created_by_user_id == owner_id
        assert branch.responsible_user_id == editor_id
        assert workspace.model_revision == revision_before + 1

    # 降权后立即失去写权限：同一分支再写被拒绝，且不产生任何副作用。
    member_id = await _member_id(owner, project_id, "a03-06-editor@test.com")
    demoted = await owner.patch(
        f"/api/projects/{project_id}/members/{member_id}",
        json={"role": "viewer", "status": "active"},
    )
    assert demoted.status_code == 200, demoted.text

    async with env.factory() as session:
        _branch, workspace = await _workspace(session, branch_id)
        revision_after_demotion = workspace.model_revision
        actors_after_demotion = await _count(session, ActorModel)
        audits_after_demotion = await _count(session, AuditLogModel)
        events_after_demotion = await _count(session, ActivityEventModel)
        receipts_after_demotion = await _count(session, OperationReceiptModel)

    denied = await create_actor(
        editor,
        project_id,
        branch_id,
        name="降权后写入",
        revision=revision_after_demotion,
    )
    assert denied.status_code == 403, denied.text

    async with env.factory() as session:
        _branch, workspace = await _workspace(session, branch_id)
        assert workspace.model_revision == revision_after_demotion
        assert await _count(session, ActorModel) == actors_after_demotion
        assert await _count(session, AuditLogModel) == audits_after_demotion
        assert await _count(session, ActivityEventModel) == events_after_demotion
        assert await _count(session, OperationReceiptModel) == receipts_after_demotion
        member = await session.scalar(
            select(ProjectMemberModel).where(
                ProjectMemberModel.project_id == 1,
                ProjectMemberModel.user_id == editor_id,
            )
        )
        assert member.role == "viewer"

    # 降权成员不能再被指定为负责人。
    rejected_target = await owner.patch(
        f"/api/projects/{project_id}/branches/{branch_id}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert rejected_target.status_code == 400, rejected_target.text

    # 观察者同样写不了；owner 仍按 owner 权限可写。
    viewer_write = await create_actor(
        viewer, project_id, branch_id, name="观察者写入", revision=revision_after_demotion
    )
    assert viewer_write.status_code == 403, viewer_write.text

    owner_write = await create_actor(
        owner, project_id, branch_id, name="owner 写入", revision=revision_after_demotion
    )
    assert owner_write.status_code == 200, owner_write.text


async def test_a03_07_generation_and_comparison_do_not_create_projects(env):
    """A03-07：仅生成、仅比较不建项目，也不隐式保存候选或版本。"""
    client = env.make_client()
    await register(client, "a03-07@test.com")

    fake_config = {
        "api_url": "http://llm.test",
        "api_key": "test-key",
        "model_name": "test-model",
    }
    actor_draft = [
        {"actor_number": "A001", "actor_name": "评审员", "actor_description": "评审需求"}
    ]
    actor_response = [
        {"actor_name": "评审员", "actor_description": "评审需求"}
    ]
    feature_draft = [
        {
            "feature_number": "1",
            "feature_name": "需求澄清",
            "feature_description": "对话澄清",
            "actor_numbers": ["A001"],
        }
    ]
    feature_response = [
        {
            "feature_name": "需求澄清",
            "feature_description": "对话澄清",
            "actors": ["评审员"],
        }
    ]
    preview_tasks = AsyncMock(
        return_value=(actor_draft, actor_response, feature_draft, feature_response)
    )
    with patch(
        "backend.api.dependencies.llm.llm_config_service.resolve_for_user",
        new=AsyncMock(return_value=fake_config),
    ), patch(
        "backend.core.generators.blank_project_generator.BlankProjectGenerator.generate",
        new=AsyncMock(
            return_value={"project_name": "生成项目", "project_description": "生成描述"}
        ),
    ), patch.object(
        LocalActorFeaturePreviewGenerator,
        "generate_actor_and_feature_previews",
        new=preview_tasks,
    ), patch.object(
        SkillBackedActorFeaturePreviewGenerator,
        "generate_actor_and_feature_previews",
        new=preview_tasks,
    ), patch.object(
        ActorsGenerator, "generate", new=AsyncMock(return_value={"actors": []})
    ), patch.object(
        FeaturesGenerator, "generate", new=AsyncMock(return_value={"features": []})
    ):
        draft_response = await client.post(
            "/api/project_creation_drafts",
            json={"user_requirements": "只生成建议，不建项目"},
        )
        assert draft_response.status_code == 200, draft_response.text

        group_response = await client.post(
            "/api/project_creation_choice_groups",
            json={"user_requirements": "只生成候选方案", "candidate_count": 1},
        )
        assert group_response.status_code == 200, group_response.text

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        assert await _count(session, RequirementBranchModel) == 0
        assert await _count(session, BranchWorkspaceModel) == 0
        assert await _count(session, RequirementCommitModel) == 0
        drafts = (await session.execute(select(GenerativeDraftModel))).scalars().all()
        assert {draft.draft_type for draft in drafts} == {
            "project_creation",
            "project_creation_choice_group",
        }

    # 仅比较：已有项目内的语义比较不新增项目、分支、提交或候选。
    created = await provision(client, name="比较项目", intent="只比较不建项")
    assert created.status_code == 200, created.text
    body = created.json()

    async with env.factory() as session:
        projects_before = await _count(session, ProjectModel)
        branches_before = await _count(session, RequirementBranchModel)
        commits_before = await _count(session, RequirementCommitModel)
        drafts_before = await _count(session, GenerativeDraftModel)

    diff_response = await client.get(
        f"/api/projects/{body['projectId']}/diff",
        params={"branch": body["editableBranchId"]},
    )
    assert diff_response.status_code == 200, diff_response.text

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == projects_before
        assert await _count(session, RequirementBranchModel) == branches_before
        assert await _count(session, RequirementCommitModel) == commits_before
        assert await _count(session, GenerativeDraftModel) == drafts_before
