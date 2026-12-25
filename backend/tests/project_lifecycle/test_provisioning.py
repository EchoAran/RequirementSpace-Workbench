"""A03-01～A03-03：零项目建项、草稿并发解析、失败全回滚。"""

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select, text, update

from backend.api.modules.project_lifecycle.application import (
    creation_claim,
    provision_service,
)
from backend.api.modules.project_lifecycle.application.creation_choice_service import (
    ProjectCreationChoiceGroupService,
)
from backend.api.modules.project_lifecycle.application.creation_service import (
    ProjectCreationService,
)
from backend.api.modules.project_lifecycle.application.provision_service import (
    ProjectProvisionService,
    ProvisionProjectCommand,
    provision_result_payload,
)
from backend.application.executor import ApplicationExecutor
from backend.application.operations import OperationReplay, prepare_application_operation
from backend.database.model import (
    ActivityEventModel,
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    FeatureModel,
    GenerativeDraftModel,
    OperationReceiptModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import (
    add_member,
    create_actor,
    create_knowledge_workspace,
    provision,
    register,
)


async def _count(session, model, *conditions) -> int:
    statement = select(func.count()).select_from(model)
    for condition in conditions:
        statement = statement.where(condition)
    return int(await session.scalar(statement) or 0)


async def _project_counts(session) -> dict[str, int]:
    return {
        "projects": await _count(session, ProjectModel),
        "members": await _count(session, ProjectMemberModel),
        "branches": await _count(session, RequirementBranchModel),
        "workspaces": await _count(session, BranchWorkspaceModel),
        "commits": await _count(session, RequirementCommitModel),
        "actors": await _count(session, ActorModel),
        "features": await _count(session, FeatureModel),
        "audit_logs": await _count(session, AuditLogModel),
        "events": await _count(session, ActivityEventModel),
        "receipts": await _count(session, OperationReceiptModel),
        "drafts": await _count(session, GenerativeDraftModel),
    }


async def test_a03_01_zero_project_account_creates_one_initial_resource_set(env):
    """A03-01：新账号无任何工作台模型配置，经真实 HTTP 一次建项即可写。"""
    client = env.make_client()
    user_id = await register(client, "a03-01@test.com")

    with patch(
        "backend.core.generators.blank_project_generator.BlankProjectGenerator.generate",
        new_callable=AsyncMock,
        side_effect=AssertionError("基础建项不得调用工作台模型"),
    ) as generator:
        response = await provision(
            client,
            name="零项目建项",
            intent="把需求澄清流程搬到工作台",
            description="",
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert generator.await_count == 0
    assert body["projectName"] == "零项目建项"
    assert body["projectDescription"] == ""
    assert body["editableBranchName"] == f"task-{user_id}"
    assert body["mainBranchId"] != body["editableBranchId"]
    assert body["modelRevision"] == 1
    assert body["activityCursor"] == f"workspace:{body['editableBranchId']}:1"
    assert body["viewLinks"]["overview"].endswith(f"branch={body['editableBranchId']}")

    async with env.factory() as session:
        counts = await _project_counts(session)
        assert counts == {
            "projects": 1,
            "members": 1,
            "branches": 2,
            "workspaces": 2,
            "commits": 1,
            "actors": 0,
            "features": 0,
            "audit_logs": 1,
            "events": 2,
            "receipts": 0,
            "drafts": 0,
        }
        project = await session.scalar(select(ProjectModel))
        member = await session.scalar(select(ProjectMemberModel))
        assert project.owner_user_id == user_id
        assert project.user_requirements == "把需求澄清流程搬到工作台"
        assert (member.user_id, member.role, member.status) == (user_id, "owner", "active")

        branches = (
            await session.execute(
                select(RequirementBranchModel).order_by(RequirementBranchModel.id)
            )
        ).scalars().all()
        main, editable = branches
        assert (main.name, main.is_protected, main.is_default) == ("main", True, True)
        assert main.responsible_user_id == user_id
        assert editable.name == f"task-{user_id}"
        assert editable.is_protected is False
        assert editable.responsible_user_id == user_id
        assert editable.created_by_user_id == user_id
        assert editable.source_commit_id == main.head_commit_id

        main_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main.id
            )
        )
        editable_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == editable.id
            )
        )
        assert main_workspace.user_requirements == "把需求澄清流程搬到工作台"
        assert editable_workspace.model_revision == 1

        audit = await session.scalar(select(AuditLogModel))
        assert audit.action_type == "project_provisioned"
        assert audit.target_id == project.public_id
        assert audit.payload["editable_branch_public_id"] == body["editableBranchId"]

    # 按返回的分支链接进入可写工作区：编辑分支可写，main 只读。
    created = await create_actor(
        client,
        body["projectId"],
        body["editableBranchId"],
        name="需求分析师",
        revision=1,
    )
    assert created.status_code == 200, created.text

    blocked = await create_actor(
        client,
        body["projectId"],
        body["mainBranchId"],
        name="main 直写",
        revision=1,
    )
    assert blocked.status_code in (403, 409), blocked.text

    async with env.factory() as session:
        actors = (await session.execute(select(ActorModel))).scalars().all()
        assert [actor.name for actor in actors] == ["需求分析师"]
        editable_workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.project_id == project.id,
                BranchWorkspaceModel.user_requirements == "把需求澄清流程搬到工作台",
                BranchWorkspaceModel.model_revision == 2,
            )
        )
        assert editable_workspace is not None


async def test_a03_02_same_key_replay_returns_same_resources(env):
    """A03-02：同键等价重放返回同一组资源，不同前置产生幂等冲突。"""
    client = env.make_client()
    await register(client, "a03-02-replay@test.com")

    first = await provision(client, name="幂等建项", intent="只建一次", idempotency_key="k-a03")
    assert first.status_code == 200, first.text
    second = await provision(client, name="幂等建项", intent="只建一次", idempotency_key="k-a03")
    assert second.status_code == 200, second.text

    assert first.json() == second.json()

    conflict = await provision(
        client, name="幂等建项", intent="改过的意图", idempotency_key="k-a03"
    )
    assert conflict.status_code == 409, conflict.text

    async with env.factory() as session:
        counts = await _project_counts(session)
        assert counts["projects"] == 1
        assert counts["branches"] == 2
        assert counts["commits"] == 1
        assert counts["receipts"] == 1


async def _seed_onboarding_group(env, owner_user_id: int, intent: str) -> str:
    group_id = uuid.uuid4().hex
    payload = {
        "draft_type": "project_creation_choice_group",
        "status": "open",
        "user_requirements": intent,
        "knowledge_workspace_id": None,
        "choices": [
            {
                "id": "choice-1",
                "title": "方案一",
                "rationale": "先做澄清",
                "status": "candidate",
                "error": None,
                "payload": {
                    "project_preview": {
                        "project_name": "候选项目",
                        "project_description": "来自候选",
                    },
                    "user_requirements": intent,
                    "knowledge_workspace_id": None,
                    "actors": [
                        {
                            "actor_number": 1,
                            "actor_name": "评审员",
                            "actor_description": "负责评审",
                        }
                    ],
                    "features": [
                        {
                            "feature_number": "1",
                            "feature_name": "需求澄清",
                            "feature_description": "对话式澄清",
                            "actor_numbers": [1],
                        }
                    ],
                },
            },
            {
                "id": "choice-2",
                "title": "方案二",
                "rationale": "先做生成",
                "status": "candidate",
                "error": None,
                "payload": {
                    "project_preview": {
                        "project_name": "候选项目二",
                        "project_description": "来自候选二",
                    },
                    "user_requirements": intent,
                    "knowledge_workspace_id": None,
                    "actors": [
                        {
                            "actor_number": 1,
                            "actor_name": "需求负责人",
                            "actor_description": "负责需求",
                        }
                    ],
                    "features": [],
                },
            },
        ],
    }
    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=group_id,
                project_id=None,
                draft_type="project_creation_choice_group",
                payload=payload,
                owner_user_id=owner_user_id,
            )
        )
        await session.commit()
    return group_id


async def test_a03_02_concurrent_accept_resolves_once(env):
    """A03-02：同一草稿的并发接受两方都返回同一成功结果，只落地一组资源。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-accept@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "并发接受同一草稿")

    second = env.make_client()
    await register(second, "a03-02-accept-b@test.com")
    login = await second.post(
        "/api/auth/login",
        json={"email": "a03-02-accept@test.com", "password": "password123"},
    )
    assert login.status_code == 200, login.text

    url = f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"
    responses = await asyncio.gather(owner.post(url), second.post(url))
    statuses = [response.status_code for response in responses]
    assert statuses == [200, 200], [response.text for response in responses]
    assert responses[0].json() == responses[1].json(), [
        response.json() for response in responses
    ]

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, RequirementBranchModel) == 2
        assert await _count(session, RequirementCommitModel) == 1
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert draft.payload["status"] == "resolved"
        assert draft.resolution_payload["kind"] == "accepted"


async def test_a03_01_owner_comes_from_operation_identity(env):
    """A03-01：建项 owner 取自已授权操作身份，应用入口无法把项目归给另一个账号。"""
    from backend.api.modules.project_lifecycle.application.provision_service import (
        ProjectProvisionService,
        ProvisionProjectCommand,
    )
    from backend.application.executor import ApplicationExecutor
    from backend.application.operations import prepare_application_operation

    actor = env.make_client()
    actor_id = await register(actor, "a03-01-actor@test.com")
    other = env.make_client()
    other_id = await register(other, "a03-01-other@test.com")
    assert actor_id != other_id

    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action="project.blank.create",
            actor_user_id=actor_id,
            payload={"name": "应用入口建项", "initial_intent": "由操作身份决定 owner"},
            idempotency_key="k-a03-app-owner",
        )
        assert operation.actor_user_id == actor_id
        # 非 HTTP 入口同样按正常响应记录回执。
        operation.response_status = 200
        operation.response_media_type = "application/json"
        operation.response_body = '{"message":"project_created"}'
        provisioned = await ApplicationExecutor(session).execute(
            lambda: ProjectProvisionService().provision(
                ProvisionProjectCommand(
                    name="应用入口建项",
                    initial_intent="由操作身份决定 owner",
                ),
                session,
            )
        )

    async with env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == provisioned.project_public_id
            )
        )
        members = (
            await session.execute(select(ProjectMemberModel))
        ).scalars().all()
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.public_id == provisioned.editable_branch_public_id
            )
        )
        receipt = await session.scalar(select(OperationReceiptModel))

    assert project.owner_user_id == actor_id
    assert [(member.user_id, member.role) for member in members] == [(actor_id, "owner")]
    assert branch.responsible_user_id == actor_id
    assert branch.created_by_user_id == actor_id
    assert receipt.actor_user_id == actor_id
    assert receipt.idempotency_key == "k-a03-app-owner"

    # 命令不再携带 owner，跨账号指定在结构上不可达。
    assert "owner_user_id" not in ProvisionProjectCommand.__dataclass_fields__

    # 无键的应用入口同样由操作身份决定 owner。
    async with env.factory() as session:
        await prepare_application_operation(
            session,
            action="project.blank.create",
            actor_user_id=other_id,
            payload={"name": "无键建项", "initial_intent": "无键也不交叉设置身份"},
        )
        second = await ApplicationExecutor(session).execute(
            lambda: ProjectProvisionService().provision(
                ProvisionProjectCommand(
                    name="无键建项",
                    initial_intent="无键也不交叉设置身份",
                ),
                session,
            )
        )

    async with env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == second.project_public_id
            )
        )
        receipts = await session.scalar(select(func.count()).select_from(OperationReceiptModel))
    assert project.owner_user_id == other_id
    assert receipts == 1


async def _seed_creation_draft(
    env,
    owner_user_id: int,
    intent: str,
    knowledge_workspace_id: str | None = None,
) -> str:
    draft_id = uuid.uuid4().hex
    payload = {
        "user_requirements": intent,
        "project_preview": {"project_name": "草稿项目", "project_description": "草稿描述"},
        "project_name_provided": True,
        "project_description_provided": True,
        "knowledge_workspace_id": knowledge_workspace_id,
        "actors": [
            {"actor_number": 1, "actor_name": "草稿参与者", "actor_description": ""}
        ],
        "features": [],
    }
    async with env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=draft_id,
                project_id=None,
                draft_type="project_creation",
                payload=payload,
                owner_user_id=owner_user_id,
            )
        )
        await session.commit()
    return draft_id


async def test_a03_02_accept_rejects_other_choice_and_missing_choice(env):
    """A03-02：终态按实际候选判定——同候选收敛，不同候选冲突，无效引用 404。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-bounded@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "候选终态判定")

    first = await owner.post(
        f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"
    )
    assert first.status_code == 200, first.text
    project_id = first.json()["projectId"]

    same_choice = await owner.post(
        f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"
    )
    assert same_choice.status_code == 200, same_choice.text
    assert same_choice.json() == first.json()

    other_choice = await owner.post(
        f"/api/project_creation_choice_groups/{group_id}/choices/choice-2/accept"
    )
    assert other_choice.status_code == 409, other_choice.text
    assert other_choice.json()["detail"]["code"] == "draft_resolution_conflict"
    assert other_choice.json()["detail"]["resolved_subject_id"] == "choice-1"
    assert other_choice.json()["detail"]["requested_subject_id"] == "choice-2"

    missing_choice = await owner.post(
        f"/api/project_creation_choice_groups/{group_id}/choices/choice-missing/accept"
    )
    assert missing_choice.status_code == 404, missing_choice.text
    assert "choice_not_found" in missing_choice.text

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        project = await session.scalar(select(ProjectModel))
        assert project.public_id == project_id
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert draft.resolution_payload["subject_id"] == "choice-1"
        assert draft.resolution_payload["result"]["project_id"] == project_id


async def test_a03_02_concurrent_confirm_of_single_draft_converges(env):
    """A03-02：单条创建草稿的无键并发确认两方都返回同一成功结果。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-draft-race@test.com")
    draft_id = await _seed_creation_draft(env, owner_id, "并发确认单条草稿")

    second = env.make_client()
    login = await second.post(
        "/api/auth/login",
        json={"email": "a03-02-draft-race@test.com", "password": "password123"},
    )
    assert login.status_code == 200, login.text

    url = f"/api/project_creation_drafts/{draft_id}/confirm"
    responses = await asyncio.gather(owner.post(url), second.post(url))
    statuses = [response.status_code for response in responses]
    assert statuses == [200, 200], [r.text for r in responses]
    assert responses[0].json() == responses[1].json(), [r.json() for r in responses]

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        assert draft is not None
        assert draft.resolution_payload["kind"] == "accepted"
        assert draft.payload["status"] == "resolved"


async def test_a03_02_concurrent_confirm_with_key_returns_same_success(env):
    """A03-02：同一幂等键的并发确认双方都返回原成功，不写第二条回执。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-keyed-race@test.com")
    draft_id = await _seed_creation_draft(env, owner_id, "同键并发确认")

    second = env.make_client()
    login = await second.post(
        "/api/auth/login",
        json={"email": "a03-02-keyed-race@test.com", "password": "password123"},
    )
    assert login.status_code == 200, login.text

    url = f"/api/project_creation_drafts/{draft_id}/confirm"
    headers = {"Idempotency-Key": "a03-02-keyed-race"}
    responses = await asyncio.gather(
        owner.post(url, headers=headers),
        second.post(url, headers=headers),
    )
    assert [response.status_code for response in responses] == [200, 200], [
        response.text for response in responses
    ]
    assert responses[0].json() == responses[1].json()

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, OperationReceiptModel) == 1


async def test_a03_02_replay_keeps_initial_revision_and_cursor(env):
    """A03-02：分支继续编辑后，有键与无键重放仍返回首次建项的修订与游标。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-replay@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "重放修订与游标")

    url = f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"
    key = {"Idempotency-Key": "k-a03-replay"}
    first = await owner.post(url, headers=key)
    assert first.status_code == 200, first.text
    original = first.json()
    assert original["modelRevision"] == 2
    assert original["activityCursor"].endswith(":1")

    edited = await create_actor(
        owner,
        original["projectId"],
        original["editableBranchId"],
        name="建项后的编辑",
        revision=2,
    )
    assert edited.status_code == 200, edited.text

    keyed = await owner.post(url, headers=key)
    assert keyed.status_code == 200, keyed.text
    assert keyed.json() == original

    unkeyed = await owner.post(url)
    assert unkeyed.status_code == 200, unkeyed.text
    assert unkeyed.json() == original

    async with env.factory() as session:
        # 候选自带一名参与者，重放不得再写第二名以外的任何事实。
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, ActorModel) == 2
        assert await _count(session, OperationReceiptModel) == 1


async def test_a03_02_failed_resolution_releases_claim(env):
    """A03-02：建项失败整次回滚后，草稿仍可被下一次请求认领。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-release@test.com")
    stranger = env.make_client()
    await register(stranger, "a03-02-release-stranger@test.com")
    foreign_workspace = await create_knowledge_workspace(stranger)
    draft_id = await _seed_creation_draft(
        env,
        owner_id,
        "知识不属于当前账号",
        knowledge_workspace_id=foreign_workspace,
    )

    url = f"/api/project_creation_drafts/{draft_id}/confirm"
    failed = await owner.post(url)
    assert failed.status_code == 403, failed.text

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        assert draft.resolved_at is None
        assert draft.resolution_payload is None

    async with env.factory() as session:
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
        payload = dict(draft.payload)
        payload["knowledge_workspace_id"] = None
        draft.payload = payload
        await session.commit()

    retried = await owner.post(url)
    assert retried.status_code == 200, retried.text

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, RequirementCommitModel) == 1


async def test_a03_02_accept_and_defer_contend_for_one_draft(env):
    """A03-02：接受与暂缓争用同一草稿时只有一个建项。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-defer@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "接受与暂缓争用")

    accept_url = f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"
    defer_url = f"/api/project_creation_choice_groups/{group_id}/defer"
    responses = await asyncio.gather(owner.post(accept_url), owner.post(defer_url))
    statuses = sorted(response.status_code for response in responses)
    assert statuses.count(200) == 1, [response.text for response in responses]
    assert statuses[1] == 409, [response.text for response in responses]

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, RequirementCommitModel) == 1
        assert await _count(session, ChoiceGroupModel) <= 1


async def test_a03_03_knowledge_binding_failure_rolls_back_everything(env):
    """A03-03：所选知识引用不属于当前账号时整次建项回滚。"""
    owner = env.make_client()
    await register(owner, "a03-03-knowledge@test.com")
    stranger = env.make_client()
    await register(stranger, "a03-03-stranger@test.com")
    foreign_workspace = await create_knowledge_workspace(stranger)

    response = await provision(
        owner,
        name="知识绑定失败",
        intent="引用别人的知识库",
        knowledge_refs=[foreign_workspace],
        idempotency_key="k-a03-knowledge",
    )
    assert response.status_code == 403, response.text

    async with env.factory() as session:
        counts = await _project_counts(session)
        assert counts["projects"] == 0
        assert counts["members"] == 0
        assert counts["branches"] == 0
        assert counts["workspaces"] == 0
        assert counts["commits"] == 0
        assert counts["audit_logs"] == 0
        assert counts["events"] == 0
        assert counts["receipts"] == 0


async def test_a03_03_reserved_initial_branch_name_is_business_error(env):
    """A03-03：初始分支名占用内置 main 时是明确 4xx，且不留下任何半成项目。"""
    client = env.make_client()
    await register(client, "a03-03-reserved@test.com")

    response = await provision(
        client,
        name="保留分支名",
        intent="初始分支名与 main 冲突",
        branch_name="main",
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "branch_name_reserved"

    async with env.factory() as session:
        counts = await _project_counts(session)
        assert counts["projects"] == 0
        assert counts["members"] == 0
        assert counts["branches"] == 0
        assert counts["workspaces"] == 0
        assert counts["commits"] == 0
        assert counts["audit_logs"] == 0
        assert counts["events"] == 0


async def test_a03_02_replay_keeps_draft_facts(env):
    """A03-02：等价重放不修改草稿行的任何事实，包括 updated_at。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-facts@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "重放不改草稿事实")
    url = f"/api/project_creation_choice_groups/{group_id}/choices/choice-1/accept"

    first = await owner.post(url)
    assert first.status_code == 200, first.text

    async with env.factory() as session:
        row = (
            await session.execute(
                select(
                    GenerativeDraftModel.updated_at,
                    GenerativeDraftModel.payload,
                ).where(GenerativeDraftModel.draft_id == group_id)
            )
        ).one()
        before = await _project_counts(session)

    await asyncio.sleep(0.03)
    replay = await owner.post(url)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    async with env.factory() as session:
        after_row = (
            await session.execute(
                select(
                    GenerativeDraftModel.updated_at,
                    GenerativeDraftModel.payload,
                ).where(GenerativeDraftModel.draft_id == group_id)
            )
        ).one()
        after = await _project_counts(session)

    assert after_row.updated_at == row.updated_at
    assert after_row.payload == row.payload
    assert after == before


async def test_a03_02_claim_keeps_caller_transaction(env):
    """A03-02：认领不结束调用方事务，同一会话里已执行的写入必须保留。"""
    from sqlalchemy import update

    from backend.api.modules.project_lifecycle.application.creation_choice_service import (
        ProjectCreationChoiceGroupService,
    )
    from backend.application.executor import ApplicationExecutor
    from backend.application.operations import prepare_application_operation
    from backend.database.model import UserModel

    owner = env.make_client()
    owner_id = await register(owner, "a03-02-tx@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "认领保留调用方事务")

    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action="project.creation.choice.accept",
            actor_user_id=owner_id,
            resources={"group_id": group_id, "choice_id": "choice-1"},
        )
        await session.execute(
            update(UserModel)
            .where(UserModel.id == owner_id)
            .values(preferred_locale="en-US")
        )

        async def execute():
            result = await ProjectCreationChoiceGroupService().accept_choice(
                group_id, "choice-1", session=session
            )
            operation.record_result(result)
            return result

        accepted = await ApplicationExecutor(session).execute(execute)

    async with env.factory() as session:
        locale = await session.scalar(
            select(UserModel.preferred_locale).where(UserModel.id == owner_id)
        )
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == accepted["project_id"]
            )
        )

    assert locale == "en-US"
    assert project is not None


async def test_a03_03_branch_creation_failure_rolls_back_everything(env):
    """A03-03：编辑分支创建失败时项目、成员与基线都不落地。"""
    client = env.make_client()
    await register(client, "a03-03-branch@test.com")

    with patch.object(
        provision_service,
        "create_branch",
        side_effect=RuntimeError("branch provisioning failed"),
    ):
        with pytest.raises(RuntimeError):
            await provision(
                client,
                name="分支失败",
                intent="分支创建失败要整体回滚",
                idempotency_key="k-a03-branch",
            )

    async with env.factory() as session:
        counts = await _project_counts(session)
        assert counts["projects"] == 0
        assert counts["members"] == 0
        assert counts["branches"] == 0
        assert counts["workspaces"] == 0
        assert counts["commits"] == 0
        assert counts["audit_logs"] == 0
        assert counts["events"] == 0
        assert counts["receipts"] == 0


async def test_a03_02_discarded_group_rejects_accept(env):
    """A03-02：已丢弃的候选组不再被接受，也不会建项。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-discarded@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "丢弃先提交")
    base = f"/api/project_creation_choice_groups/{group_id}"

    discarded = await owner.post(f"{base}/discard")
    assert discarded.status_code == 200, discarded.text

    blocked = await owner.post(f"{base}/choices/choice-1/accept")
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "draft_discarded"

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 0
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert draft.payload["status"] == "discarded"
        assert draft.resolved_at is None


async def test_a03_02_resolved_group_cannot_be_discarded(env):
    """A03-02：已接受的候选组保留终态，不能再被丢弃覆盖。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-02-resolved@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, "接受后不可丢弃")
    base = f"/api/project_creation_choice_groups/{group_id}"

    accepted = await owner.post(f"{base}/choices/choice-1/accept")
    assert accepted.status_code == 200, accepted.text

    blocked = await owner.post(f"{base}/discard")
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "draft_already_resolved"

    async with env.factory() as session:
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert draft.payload["status"] == "resolved"
        assert draft.resolution_payload["kind"] == "accepted"
        assert await _count(session, ProjectModel) == 1


CALLER_WRITE_STYLES = ("orm", "text", "sync")


async def _apply_caller_write(write_style: str, session, user_id: int) -> None:
    """认领之前在同一事务里改当前账号语言的三种数据库写入路径。"""
    statement = (
        update(UserModel)
        .where(UserModel.id == user_id)
        .values(preferred_locale="en-US")
    )
    if write_style == "orm":
        await session.execute(statement)
    elif write_style == "text":
        await session.execute(
            text("UPDATE users SET preferred_locale = 'en-US' WHERE id = :user_id"),
            {"user_id": user_id},
        )
    else:
        await session.run_sync(lambda db: db.execute(statement))


@pytest.mark.parametrize("write_style", CALLER_WRITE_STYLES)
async def test_a03_02_claim_commits_callers_writes(env, write_style):
    """A03-02：认领保留调用方事务，ORM、文本 DML 与同步 DML 的写入随建项一起提交。"""
    owner = env.make_client()
    owner_id = await register(owner, f"a03-02-tx-{write_style}@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, f"认领提交 {write_style} 写入")

    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action="project.creation.choice.accept",
            actor_user_id=owner_id,
            resources={"group_id": group_id, "choice_id": "choice-1"},
        )
        await _apply_caller_write(write_style, session, owner_id)

        async def execute():
            result = await ProjectCreationChoiceGroupService().accept_choice(
                group_id, "choice-1", session=session
            )
            operation.record_result(result)
            return result

        accepted = await ApplicationExecutor(session).execute(execute)

    async with env.factory() as session:
        locale = await session.scalar(
            select(UserModel.preferred_locale).where(UserModel.id == owner_id)
        )
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == accepted["project_id"]
            )
        )

    assert locale == "en-US"
    assert project is not None


@pytest.mark.parametrize("write_style", CALLER_WRITE_STYLES)
async def test_a03_02_failed_claim_rolls_back_callers_writes(env, write_style):
    """A03-02：建项失败时调用方的三种写入与业务写入一起整体回滚。"""
    owner = env.make_client()
    owner_id = await register(owner, f"a03-02-fail-{write_style}@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, f"失败回滚 {write_style} 写入")

    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action="project.creation.choice.accept",
            actor_user_id=owner_id,
            resources={"group_id": group_id, "choice_id": "choice-missing"},
        )
        await _apply_caller_write(write_style, session, owner_id)

        async def execute():
            result = await ProjectCreationChoiceGroupService().accept_choice(
                group_id, "choice-missing", session=session
            )
            operation.record_result(result)
            return result

        with pytest.raises(ValueError, match="choice_not_found"):
            await ApplicationExecutor(session).execute(execute)

    async with env.factory() as session:
        locale = await session.scalar(
            select(UserModel.preferred_locale).where(UserModel.id == owner_id)
        )
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert locale == "zh-CN"
        assert draft.resolved_at is None
        assert draft.payload["status"] == "open"
        assert await _count(session, ProjectModel) == 0


@pytest.mark.parametrize(
    ("resolution_path", "draft_status", "resolution_kind"),
    [
        ("choices/choice-1/accept", "resolved", "accepted"),
        ("defer", "deferred", "deferred"),
    ],
    ids=["accept", "defer"],
)
async def test_a03_02_discard_after_first_resolution_commits_is_conflict(
    env, monkeypatch, resolution_path, draft_status, resolution_kind
):
    """A03-02：接受或暂缓先提交时，随后放行的丢弃得到 409 且不写入任何事实。"""
    owner = env.make_client()
    owner_id = await register(owner, f"a03-02-race-{resolution_kind}@test.com")
    group_id = await _seed_onboarding_group(
        env, owner_id, f"{resolution_kind} 先提交"
    )
    base = f"/api/project_creation_choice_groups/{group_id}"

    original = creation_claim.require_unresolved_draft
    resolved = {}

    async def resolve_then_check(session, draft_id, owner_user_id):
        # 丢弃请求已进入：另一真实请求先解析并提交同一候选组，再放行终态判定。
        resolved["response"] = await owner.post(f"{base}/{resolution_path}")
        await original(session, draft_id, owner_user_id)

    monkeypatch.setattr(
        creation_claim, "require_unresolved_draft", resolve_then_check
    )

    blocked = await owner.post(f"{base}/discard")

    assert resolved["response"].status_code == 200, resolved["response"].text
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "draft_already_resolved"

    async with env.factory() as session:
        draft = await session.scalar(
            select(GenerativeDraftModel).where(
                GenerativeDraftModel.draft_id == group_id
            )
        )
        assert draft.payload["status"] == draft_status
        assert draft.resolution_payload["kind"] == resolution_kind
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, RequirementCommitModel) == 1


PUBLIC_PROVISION_FIELDS = frozenset(
    {
        "projectId",
        "projectName",
        "projectDescription",
        "mainBranchId",
        "initialCommitId",
        "editableBranchId",
        "editableBranchName",
        "modelRevision",
        "activityCursor",
        "viewLinks",
        "message",
    }
)


async def _register_neutral_provision_result(
    env,
    *,
    owner_id: int,
    action: str,
    idempotency_key: str,
    call,
    resources: dict | None = None,
    payload: dict | None = None,
) -> dict:
    """共享应用入口执行一次建项，并把中立结果直接登记为本操作的幂等回执。"""
    async with env.factory() as session:
        operation = await prepare_application_operation(
            session,
            action=action,
            actor_user_id=owner_id,
            resources=resources,
            payload=payload,
            idempotency_key=idempotency_key,
        )

        async def execute():
            neutral = await call(session)
            operation.record_result(neutral)
            return neutral

        return await ApplicationExecutor(session).execute(execute)


def _assert_public_provision_body(body: dict, neutral: dict) -> None:
    """重放正文必须是端点的公开成功模式，而不是内部结果。

    字段名、字段集合、原修订与原游标都与首次建项一致；内部标识不得出现在线上。
    """
    assert set(body) == set(PUBLIC_PROVISION_FIELDS)
    assert body["projectId"] == neutral["project_id"]
    assert body["projectName"] == neutral["project_name"]
    assert body["mainBranchId"] == neutral["main_branch_id"]
    assert body["initialCommitId"] == neutral["initial_commit_id"]
    assert body["editableBranchId"] == neutral["editable_branch_id"]
    assert body["modelRevision"] == neutral["model_revision"]
    assert body["activityCursor"] == neutral["activity_cursor"]
    assert body["activityCursor"] == f"workspace:{neutral['editable_branch_id']}:1"
    assert body["message"] == "project_created"
    assert "editable_workspace_id" not in body
    assert "activity_cursor" not in body


async def _assert_single_initialization(env) -> None:
    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
        assert await _count(session, ProjectMemberModel) == 1
        assert await _count(session, RequirementBranchModel) == 2
        assert await _count(session, BranchWorkspaceModel) == 2
        assert await _count(session, RequirementCommitModel) == 1
        assert await _count(session, OperationReceiptModel) == 1


async def test_a03_01_application_entry_receipt_follows_public_response(env):
    """A03-01：共享入口登记的中立结果按端点公开模式回放，而不是内部字段。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-01-app-cursor@test.com")
    name = "应用入口游标"
    intent = "共享入口提供原修订与游标"
    key = "k-a03-app-cursor"

    async def call(session):
        provisioned = await ProjectProvisionService().provision(
            ProvisionProjectCommand(name=name, initial_intent=intent),
            session,
        )
        return provision_result_payload(provisioned)

    neutral = await _register_neutral_provision_result(
        env,
        owner_id=owner_id,
        action="project.blank.create",
        idempotency_key=key,
        call=call,
        payload={"name": name, "initial_intent": intent},
    )

    assert neutral["model_revision"] == 1
    assert neutral["activity_cursor"] == f"workspace:{neutral['editable_branch_id']}:1"

    async with env.factory() as session:
        receipt = await session.scalar(select(OperationReceiptModel))
        assert receipt.activity_cursor == neutral["activity_cursor"]
        receipt_text = receipt.response_body
    receipt_body = json.loads(receipt_text)
    assert receipt_body["activityCursor"] == neutral["activity_cursor"]
    assert "editable_workspace_id" not in receipt_body

    replay = await provision(owner, name=name, intent=intent, idempotency_key=key)
    assert replay.status_code == 200, replay.text
    _assert_public_provision_body(replay.json(), neutral)
    assert replay.text == receipt_text

    await _assert_single_initialization(env)


async def test_a03_01_confirm_entry_receipt_follows_public_response(env):
    """A03-01：确认建项入口登记的中立结果同样按端点公开模式回放。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-01-confirm-public@test.com")
    draft_id = await _seed_creation_draft(env, owner_id, "确认草稿的公开响应")
    key = "k-a03-confirm-public"

    async def call(session):
        return await ProjectCreationService().confirm_draft(draft_id, session)

    neutral = await _register_neutral_provision_result(
        env,
        owner_id=owner_id,
        action="project.creation.confirm",
        idempotency_key=key,
        call=call,
        resources={"draft_id": draft_id},
    )

    replay = await owner.post(
        f"/api/project_creation_drafts/{draft_id}/confirm",
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 200, replay.text
    _assert_public_provision_body(replay.json(), neutral)

    await _assert_single_initialization(env)


@pytest.mark.parametrize(
    ("resolution", "action", "path_suffix"),
    [
        ("accept", "project.creation.choice.accept", "choices/choice-1/accept"),
        ("defer", "project.creation.choice.defer", "defer"),
    ],
    ids=["accept", "defer"],
)
async def test_a03_02_choice_entry_receipts_follow_public_response(
    env, resolution, action, path_suffix
):
    """A03-02：接受与暂缓的中立结果回执同样遵守端点公开成功模式。"""
    owner = env.make_client()
    owner_id = await register(owner, f"a03-02-public-{resolution}@test.com")
    group_id = await _seed_onboarding_group(env, owner_id, f"{resolution} 公开响应")
    key = f"k-a03-public-{resolution}"
    resources = {"group_id": group_id}
    if resolution == "accept":
        resources["choice_id"] = "choice-1"

    async def call(session):
        service = ProjectCreationChoiceGroupService()
        if resolution == "accept":
            return await service.accept_choice(group_id, "choice-1", session=session)
        return await service.defer_choice_group(group_id, session=session)

    neutral = await _register_neutral_provision_result(
        env,
        owner_id=owner_id,
        action=action,
        idempotency_key=key,
        call=call,
        resources=resources,
    )

    replay = await owner.post(
        f"/api/project_creation_choice_groups/{group_id}/{path_suffix}",
        headers={"Idempotency-Key": key},
    )
    assert replay.status_code == 200, replay.text
    _assert_public_provision_body(replay.json(), neutral)

    await _assert_single_initialization(env)


async def test_a03_01_http_first_replay_serves_original_cursor_to_application_entry(env):
    """A03-01：HTTP 首次建项后，共享应用入口的同键重放拿到同一修订与游标。"""
    owner = env.make_client()
    owner_id = await register(owner, "a03-01-http-cursor@test.com")
    name = "HTTP 首次建项"
    intent = "HTTP 首次即确定游标"

    first = await provision(
        owner, name=name, intent=intent, idempotency_key="k-a03-http-cursor"
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["modelRevision"] == 1
    assert body["activityCursor"] == f"workspace:{body['editableBranchId']}:1"

    async with env.factory() as session:
        with pytest.raises(OperationReplay) as replayed:
            await prepare_application_operation(
                session,
                action="project.blank.create",
                actor_user_id=owner_id,
                payload={"name": name, "initial_intent": intent},
                idempotency_key="k-a03-http-cursor",
            )

    assert json.loads(replayed.value.body) == body
    assert replayed.value.activity_cursor == body["activityCursor"]

    async with env.factory() as session:
        assert await _count(session, ProjectModel) == 1
