import asyncio

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActorModel,
    AuditLogModel,
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
    RequirementCommitModel,
    ScenarioModel,
)
from backend.tests.project_lifecycle.helpers import add_member, login, register
from backend.tests.generation_and_candidates.helpers import provision_workspace


async def _owner_and_project(env, name: str):
    owner = env.make_client()
    owner_id = await register(owner, f"{name}@a05.test")
    project = await provision_workspace(owner, name=name)
    return owner, owner_id, project


async def _create_actor(env, owner, project, name="A05 对象"):
    revision = await _revision(env, project["project_id"], project["branch"])
    response = await owner.post(
        f"/api/projects/{project['project_id']}/actors",
        params={"branch": project["branch"]},
        json={"name": name, "description": "内容"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["actor_id"], int(response.headers["x-model-revision"])


async def _member(owner, project_id, env, email, role):
    member = env.make_client()
    user_id = await register(member, email)
    await add_member(owner, project_id, email, role)
    return member, user_id


async def _revision(env, project_id, branch_public_id):
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project_id)
        )
        return int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision)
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


async def _decide(client, env, project, task_id, payload):
    revision = await _revision(env, project["project_id"], project["branch"])
    return await client.patch(
        f"/api/projects/{project['project_id']}/tasks/{task_id}/decision",
        json=payload,
        headers={"X-Model-Revision": str(revision)},
    )


async def _create_task(owner, project_id, actor_id, assignee_id, revision=None):
    headers = (
        {"X-Model-Revision": str(revision)} if revision is not None else None
    )
    response = await owner.post(
        f"/api/projects/{project_id}/tasks/confirm-node",
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "assigned_to_user_id": assignee_id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _binding(env, workspace_id, kind, logical_uuid):
    async with env.factory() as session:
        return await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == workspace_id,
                ConfirmationBindingModel.kind == kind,
                ConfirmationBindingModel.logical_uuid == logical_uuid,
            )
        )


@pytest.mark.asyncio
async def test_reviewer_decides_own_task_without_edit_and_admin_proxy(env):
    owner, owner_id, project = await _owner_and_project(env, "A05 reviewer")
    actor_id, _ = await _create_actor(env, owner, project)
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "reviewer@a05.test", "reviewer"
    )
    task = await _create_task(owner, project["project_id"], actor_id, reviewer_id)
    task_id = task["id"]

    my_tasks = await reviewer.get("/api/me/tasks?status=open")
    assert my_tasks.status_code == 200, my_tasks.text
    assert any(item["task"]["id"] == task_id for item in my_tasks.json())

    decided = await _decide(
        reviewer,
        env,
        project,
        task_id,
        {"decision": "approve", "decision_note": "本人已核对"},
    )
    assert decided.status_code == 200, decided.text
    body = decided.json()
    assert body["status"] == "done"
    assert body["decisionSource"] == "assignee"
    assert body["completedByUserId"] == reviewer_id

    edit = await reviewer.put(
        f"/api/projects/{project['project_id']}/actors/{actor_id}",
        params={"branch": project["branch"]},
        json={"name": "reviewer 不应能改", "description": ""},
        headers={
            "X-Model-Revision": str(
                await _revision(env, project["project_id"], project["branch"])
            )
        },
    )
    assert edit.status_code == 403, edit.text

    async with env.factory() as session:
        actor = await session.get(ActorModel, actor_id)
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "actor",
                ConfirmationBindingModel.logical_uuid == actor.logical_uuid,
            )
        )
        assert actor.confirmation_status == "confirmed"
        assert binding is not None and binding.task_id == task_id

    # 管理员代办：原任务责任人保持不变，实际决定人单独记录。
    proxy_actor_id, _ = await _create_actor(env, owner, project, name="代办对象")
    proxy_task = await _create_task(
        owner, project["project_id"], proxy_actor_id, reviewer_id
    )
    proxy = await _decide(
        owner,
        env,
        project,
        proxy_task["id"],
        {"decision": "approve", "decision_note": "管理员代办"},
    )
    assert proxy.status_code == 200, proxy.text
    assert proxy.json()["decisionSource"] == "admin_proxy"
    assert proxy.json()["assignedToUserId"] == reviewer_id
    assert proxy.json()["completedByUserId"] == owner_id

    async with env.factory() as session:
        proxy_row = await session.get(CollaborationTaskModel, proxy_task["id"])
        assert proxy_row.assigned_to_user_id == reviewer_id
        assert proxy_row.completed_by_user_id == owner_id
        assert proxy_row.decision_source == "admin_proxy"


@pytest.mark.asyncio
async def test_revoked_reviewer_immediately_cannot_decide(env):
    owner, _, project = await _owner_and_project(env, "A05 revoke")
    actor_id, _ = await _create_actor(env, owner, project)
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "revoked@a05.test", "reviewer"
    )
    task = await _create_task(owner, project["project_id"], actor_id, reviewer_id)

    async with env.factory() as session:
        member = await session.scalar(
            select(ProjectMemberModel).where(
                ProjectMemberModel.project_id
                == await session.scalar(
                    select(ProjectModel.id).where(
                        ProjectModel.public_id == project["project_id"]
                    )
                ),
                ProjectMemberModel.user_id == reviewer_id,
            )
        )
        member.role = "viewer"
        await session.commit()

    denied = await _decide(
        reviewer, env, project, task["id"], {"decision": "approve"}
    )
    assert denied.status_code == 403, denied.text
    async with env.factory() as session:
        row = await session.get(CollaborationTaskModel, task["id"])
        actor = await session.get(ActorModel, actor_id)
        assert row.status == "open"
        assert actor.confirmation_status == "needs_confirmation"


@pytest.mark.asyncio
async def test_direct_confirmation_has_no_open_task_and_no_commit(env):
    owner, _, project = await _owner_and_project(env, "A05 direct-only")
    actor_id, revision = await _create_actor(env, owner, project)

    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        commits_before = await session.scalar(
            select(func.count()).select_from(RequirementCommitModel).where(
                RequirementCommitModel.project_id == project_db_id
            )
        )

    response = await owner.patch(
        f"/api/projects/{project['project_id']}/node-status",
        params={"branch": project["branch"]},
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert response.status_code == 200, response.text

    async with env.factory() as session:
        open_tasks = await session.scalar(
            select(func.count()).select_from(CollaborationTaskModel).where(
                CollaborationTaskModel.project_id == project_db_id,
                CollaborationTaskModel.status == "open",
            )
        )
        commits_after = await session.scalar(
            select(func.count()).select_from(RequirementCommitModel).where(
                RequirementCommitModel.project_id == project_db_id
            )
        )
        assert open_tasks == 0
        assert commits_after == commits_before
        assert (
            await session.scalar(
                select(func.count()).select_from(CollaborationTaskModel).where(
                    CollaborationTaskModel.project_id == project_db_id,
                    CollaborationTaskModel.status == "done",
                    CollaborationTaskModel.decision_source == "direct",
                )
            )
            == 1
        )


@pytest.mark.asyncio
async def test_main_branch_direct_confirmation_is_refused_without_side_effects(env):
    owner, _, project = await _owner_and_project(env, "A05 main")
    async with env.factory() as session:
        project_db_id = await session.scalar(
            select(ProjectModel.id).where(ProjectModel.public_id == project["project_id"])
        )
        main = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.name == "main",
            )
        )
        workspace = await session.scalar(
            select(BranchWorkspaceModel).where(
                BranchWorkspaceModel.branch_id == main.id
            )
        )
        actor = ActorModel(
            project_id=project_db_id,
            workspace_id=workspace.id,
            name="main 对象",
            description="",
            confirmation_status="needs_confirmation",
        )
        session.add(actor)
        await session.commit()
        actor_id = actor.id

    response = await owner.patch(
        f"/api/projects/{project['project_id']}/node-status",
        params={"branch": main.public_id},
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
    )
    assert response.status_code in (403, 409), response.text
    async with env.factory() as session:
        assert (await session.get(ActorModel, actor_id)).confirmation_status == "needs_confirmation"
        assert (
            await session.scalar(
                select(func.count()).select_from(CollaborationTaskModel).where(
                    CollaborationTaskModel.project_id == project_db_id
                )
            )
            == 0
        )


@pytest.mark.asyncio
async def test_branch_copy_keeps_logical_identity_and_isolates_decision(env):
    owner, _, project = await _owner_and_project(env, "A05 branch copy")
    actor_id, revision = await _create_actor(env, owner, project)
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "branch-reviewer@a05.test", "reviewer"
    )
    task = await _create_task(owner, project["project_id"], actor_id, reviewer_id)

    branch_detail = await owner.get(
        f"/api/projects/{project['project_id']}/branches/{project['branch']}"
    )
    assert branch_detail.status_code == 200, branch_detail.text
    committed = await owner.post(
        f"/api/projects/{project['project_id']}/commits",
        params={"branch": project["branch"]},
        json={
            "message": "A05 branch copy fixture",
            "expected_head_commit_public_id": branch_detail.json()[
                "head_commit_public_id"
            ],
            "expected_model_revision": await _revision(
                env, project["project_id"], project["branch"]
            ),
        },
    )
    assert committed.status_code == 201, committed.text

    branch_response = await owner.post(
        f"/api/projects/{project['project_id']}/branches",
        json={
            "name": "a05-copy",
            "source_branch_public_id": project["branch"],
        },
    )
    assert branch_response.status_code == 201, branch_response.text
    copied_branch = branch_response.json()

    async with env.factory() as session:
        origin = await session.get(ActorModel, actor_id)
        copied = await session.scalar(
            select(ActorModel)
            .join(
                BranchWorkspaceModel,
                BranchWorkspaceModel.id == ActorModel.workspace_id,
            )
            .join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
            )
            .where(
                RequirementBranchModel.public_id == copied_branch["public_id"],
                ActorModel.logical_uuid == origin.logical_uuid,
            )
        )
        assert copied is not None
        assert copied.id != origin.id
        copied_id = copied.id
        origin_workspace_id = origin.workspace_id

    decided = await _decide(
        reviewer, env, project, task["id"], {"decision": "approve"}
    )
    assert decided.status_code == 200, decided.text

    async with env.factory() as session:
        origin = await session.get(ActorModel, actor_id)
        copied = await session.get(ActorModel, copied_id)
        assert origin.confirmation_status == "confirmed"
        assert copied.confirmation_status == "needs_confirmation"
        origin_binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == origin_workspace_id,
                ConfirmationBindingModel.kind == "actor",
                ConfirmationBindingModel.logical_uuid == origin.logical_uuid,
            )
        )
        assert origin_binding is not None
        assert (
            await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.workspace_id == copied.workspace_id,
                    ConfirmationBindingModel.kind == "actor",
                    ConfirmationBindingModel.logical_uuid == copied.logical_uuid,
                )
            )
            is None
        )


@pytest.mark.asyncio
async def test_batch_approval_is_atomic_and_content_change_invalidates(env):
    owner, _, project = await _owner_and_project(env, "A05 batch")
    actor_a, revision_a = await _create_actor(env, owner, project, "批量 A")
    actor_b, _ = await _create_actor(env, owner, project, "批量 B")
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "batch-reviewer@a05.test", "reviewer"
    )
    created = await owner.post(
        f"/api/projects/{project['project_id']}/tasks/confirm-nodes",
        json={
            "targets": [
                {"node_kind": "actor", "node_id": actor_a},
                {"node_kind": "actor", "node_id": actor_b},
            ],
            "assigned_to_user_id": reviewer_id,
        },
    )
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]

    decided = await _decide(
        reviewer, env, project, task_id, {"decision": "approve"}
    )
    assert decided.status_code == 200, decided.text
    async with env.factory() as session:
        for actor_id in (actor_a, actor_b):
            actor = await session.get(ActorModel, actor_id)
            assert actor.confirmation_status == "confirmed"
            binding = await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.kind == "actor",
                    ConfirmationBindingModel.logical_uuid == actor.logical_uuid,
                )
            )
            assert binding is not None

    # 另一个批量任务：任一目标变化则整批 409，任务失效且两个目标都不确认。
    actor_c, _ = await _create_actor(env, owner, project, "批量 C")
    actor_d, _ = await _create_actor(env, owner, project, "批量 D")
    revision_for_task_two = await _revision(
        env, project["project_id"], project["branch"]
    )
    task_two = await owner.post(
        f"/api/projects/{project['project_id']}/tasks/confirm-nodes",
        json={
            "targets": [
                {"node_kind": "actor", "node_id": actor_c},
                {"node_kind": "actor", "node_id": actor_d},
            ],
            "assigned_to_user_id": reviewer_id,
        },
        headers={"X-Model-Revision": str(revision_for_task_two)},
    )
    assert task_two.status_code == 200, task_two.text
    task_two_revision = await _revision(
        env, project["project_id"], project["branch"]
    )

    changed = await owner.put(
        f"/api/projects/{project['project_id']}/actors/{actor_c}",
        params={"branch": project["branch"]},
        json={"name": "批量 C 已变化", "description": ""},
        headers={"X-Model-Revision": str(task_two_revision)},
    )
    assert changed.status_code == 200, changed.text

    # 内容修改立即冲销相关开放任务；决策不得再产生部分确认。
    failed = await _decide(
        reviewer,
        env,
        project,
        task_two.json()["id"],
        {"decision": "approve"},
    )
    assert failed.status_code == 400, failed.text
    assert "superseded" in failed.text
    async with env.factory() as session:
        row = await session.get(CollaborationTaskModel, task_two.json()["id"])
        assert row.status == "superseded"
        actor_d_row = await session.get(ActorModel, actor_d)
        assert actor_d_row.confirmation_status == "needs_confirmation"
        assert (
            await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.kind == "actor",
                    ConfirmationBindingModel.logical_uuid == actor_d_row.logical_uuid,
                )
            )
            is None
        )


@pytest.mark.asyncio
async def test_direct_and_assigned_confirmation_share_fingerprint_and_history(env):
    owner, _, project = await _owner_and_project(env, "A05 same content")
    actor_id, revision = await _create_actor(env, owner, project)
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "same@a05.test", "reviewer"
    )
    direct = await owner.patch(
        f"/api/projects/{project['project_id']}/node-status",
        params={"branch": project["branch"]},
        json={
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert direct.status_code == 200, direct.text
    direct_id = direct.json()["decision_task_id"]

    task = await _create_task(
        owner,
        project["project_id"],
        actor_id,
        reviewer_id,
        revision=await _revision(env, project["project_id"], project["branch"]),
    )
    decided = await _decide(
        reviewer, env, project, task["id"], {"decision": "approve"}
    )
    assert decided.status_code == 200, decided.text
    assigned_id = decided.json()["id"]

    async with env.factory() as session:
        direct_row = await session.get(CollaborationTaskModel, direct_id)
        assigned_row = await session.get(CollaborationTaskModel, assigned_id)
        assert direct_row.content_hash == assigned_row.content_hash
        assert direct_row.content_hash
        assert direct_row.status == assigned_row.status == "done"
        assert direct_row.decision_source == "direct"
        assert assigned_row.decision_source == "assignee"
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == direct_row.workspace_id,
                ConfirmationBindingModel.kind == "actor",
                ConfirmationBindingModel.task_id == assigned_id,
            )
        )
        assert binding is not None
        assert binding.content_hash == direct_row.content_hash

    history = await owner.get(
        f"/api/projects/{project['project_id']}/tasks",
        params={"status": "done"},
    )
    assert history.status_code == 200, history.text
    rows = {row["id"]: row for row in history.json()}
    assert rows[direct_id]["publicRef"]
    assert rows[direct_id]["decisionSource"] == "direct"
    assert rows[direct_id]["completedByUserId"] is not None
    assert rows[direct_id]["targetLogicalUuid"]
    assert rows[assigned_id]["decisionSource"] == "assignee"


@pytest.mark.asyncio
async def test_reviewer_cannot_decide_another_reviewers_task(env):
    owner, _, project = await _owner_and_project(env, "A05 other reviewer")
    actor_id, _ = await _create_actor(env, owner, project)
    reviewer_a, _ = await _member(
        owner, project["project_id"], env, "reviewer-a@a05.test", "reviewer"
    )
    _, reviewer_b_id = await _member(
        owner, project["project_id"], env, "reviewer-b@a05.test", "reviewer"
    )
    task = await _create_task(
        owner,
        project["project_id"],
        actor_id,
        reviewer_b_id,
        revision=await _revision(env, project["project_id"], project["branch"]),
    )
    denied = await _decide(
        reviewer_a, env, project, task["id"], {"decision": "approve"}
    )
    assert denied.status_code == 403, denied.text


@pytest.mark.asyncio
async def test_two_concurrent_decisions_do_not_partially_confirm(env):
    owner, _, project = await _owner_and_project(env, "A05 concurrent")
    actor_a, _ = await _create_actor(env, owner, project, "并发 A")
    actor_b, _ = await _create_actor(env, owner, project, "并发 B")
    reviewer, reviewer_id = await _member(
        owner, project["project_id"], env, "concurrent@a05.test", "reviewer"
    )
    revision = await _revision(env, project["project_id"], project["branch"])
    created = await owner.post(
        f"/api/projects/{project['project_id']}/tasks/confirm-nodes",
        json={
            "targets": [
                {"node_kind": "actor", "node_id": actor_a},
                {"node_kind": "actor", "node_id": actor_b},
            ],
            "assigned_to_user_id": reviewer_id,
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    revision = await _revision(env, project["project_id"], project["branch"])

    second = env.make_client()
    await login(second, "concurrent@a05.test")
    results = await asyncio.gather(
        reviewer.patch(
            f"/api/projects/{project['project_id']}/tasks/{task_id}/decision",
            json={"decision": "approve"},
            headers={"X-Model-Revision": str(revision)},
        ),
        second.patch(
            f"/api/projects/{project['project_id']}/tasks/{task_id}/decision",
            json={"decision": "approve"},
            headers={"X-Model-Revision": str(revision)},
        ),
    )
    statuses = sorted(response.status_code for response in results)
    assert statuses[0] == 200, [response.text for response in results]
    assert statuses[1] in (400, 409), [response.text for response in results]

    async with env.factory() as session:
        row = await session.get(CollaborationTaskModel, task_id)
        assert row.status == "done"
        rows = (
            await session.execute(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.task_id == task_id
                )
            )
        ).scalars().all()
        assert len(rows) == 2
        for actor_id in (actor_a, actor_b):
            assert (
                await session.get(ActorModel, actor_id)
            ).confirmation_status == "confirmed"


@pytest.mark.asyncio
async def test_scenario_binding_tracks_acceptance_criterion_content(env):
    owner, _, project = await _owner_and_project(env, "A05 dependency")
    actor_id, revision = await _create_actor(env, owner, project, "依赖角色")
    feature = await owner.post(
        f"/api/projects/{project['project_id']}/features",
        params={"branch": project["branch"]},
        json={"name": "依赖功能", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert feature.status_code in (200, 201), feature.text
    feature_id = feature.json()["feature_id"]
    revision = int(feature.headers["x-model-revision"])
    scenario = await owner.post(
        f"/api/projects/{project['project_id']}/scenarios",
        params={"branch": project["branch"]},
        json={
            "feature_id": feature_id,
            "actor_id": actor_id,
            "name": "依赖场景",
            "content": "场景正文",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert scenario.status_code in (200, 201), scenario.text
    scenario_id = scenario.json()["scenario_id"]
    revision = int(scenario.headers["x-model-revision"])
    criterion = await owner.post(
        f"/api/projects/{project['project_id']}/scenarios/{scenario_id}/acceptance_criteria",
        params={"branch": project["branch"]},
        json={"content": "初始验收内容"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert criterion.status_code in (200, 201), criterion.text
    criterion_id = criterion.json()["criterion_id"]
    revision = int(criterion.headers["x-model-revision"])

    confirmed = await owner.patch(
        f"/api/projects/{project['project_id']}/node-status",
        params={"branch": project["branch"]},
        json={
            "node_kind": "scenario",
            "node_id": scenario_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text
    revision = int(confirmed.headers["x-model-revision"])

    changed = await owner.put(
        f"/api/projects/{project['project_id']}/scenarios/{scenario_id}/acceptance_criteria/{criterion_id}",
        params={"branch": project["branch"]},
        json={"content": "验收内容已变化"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert changed.status_code == 200, changed.text

    async with env.factory() as session:
        scenario_row = await session.get(ScenarioModel, scenario_id)
        assert scenario_row.confirmation_status == "needs_confirmation"
        assert (
            await session.scalar(
                select(ConfirmationBindingModel).where(
                    ConfirmationBindingModel.kind == "scenario",
                    ConfirmationBindingModel.logical_uuid == scenario_row.logical_uuid,
                )
            )
            is None
        )
