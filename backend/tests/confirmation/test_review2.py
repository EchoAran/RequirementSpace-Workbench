import pytest
from sqlalchemy import func, select

from backend.database.model import (
    ActorModel,
    ActivityEventModel,
    AuditLogModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    OperationReceiptModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
)
from backend.tests.confirmation.test_workflows import (
    _create_actor,
    _create_task,
    _decide,
    _member,
    _owner_and_project,
    _revision,
)
from backend.tests.project_lifecycle.helpers import register


async def _call(env, client, work, method, path, payload=None, headers=None):
    revision = await _revision(env, work["project_id"], work["branch"])
    return await client.request(
        method,
        f"/api/projects/{work['project_id']}{path}",
        params={"branch": work["branch"]},
        json=payload,
        headers={"X-Model-Revision": str(revision), **(headers or {})},
    )


async def _counts(env):
    models = (
        CollaborationTaskModel,
        ConfirmationBindingModel,
        AuditLogModel,
        ActivityEventModel,
        OperationReceiptModel,
    )
    async with env.factory() as session:
        return [
            int(await session.scalar(select(func.count()).select_from(model)))
            for model in models
        ]


async def _main_branch(env, work):
    from backend.tests.confirmation.test_workflows import _revision

    async with env.factory() as session:
        from backend.database.model import ProjectModel, RequirementBranchModel

        project_db_id = await session.scalar(
            select(ProjectModel.id).where(
                ProjectModel.public_id == work["project_id"]
            )
        )
        branch = await session.scalar(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == project_db_id,
                RequirementBranchModel.name == "main",
            )
        )
        return branch.public_id


@pytest.mark.asyncio
async def test_batch_direct_confirmation_validates_all_targets_atomically(env):
    owner, _, work = await _owner_and_project(env, "A05 review halfbatch")
    actor_id, _ = await _create_actor(env, owner, work, "Batch valid")
    before = await _counts(env)
    revision_before = await _revision(env, work["project_id"], work["branch"])

    response = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status/batch",
        {
            "nodes": [
                {
                    "node_kind": "actor",
                    "node_id": actor_id,
                    "confirmation_status": "confirmed",
                },
                {
                    "node_kind": "actor",
                    "node_id": 999999,
                    "confirmation_status": "confirmed",
                },
            ],
            "confirmation_status": "confirmed",
        },
        headers={"Idempotency-Key": "a05-review-batch-invalid"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["reason"] == "not_found"
    after = await _counts(env)
    print(
        "batch atomic", response.status_code, response.json(),
        "counts before/after", before, after,
        "revision", revision_before,
        await _revision(env, work["project_id"], work["branch"]),
    )
    assert after == before
    assert await _revision(env, work["project_id"], work["branch"]) == revision_before
    async with env.factory() as session:
        actor = await session.get(ActorModel, actor_id)
        assert actor.confirmation_status == "needs_confirmation"


@pytest.mark.asyncio
async def test_new_single_assignment_replaces_overlapping_batch_task(env):
    owner, _, work = await _owner_and_project(env, "A05 review replace")
    actor_a, _ = await _create_actor(env, owner, work, "Replace A")
    actor_b, _ = await _create_actor(env, owner, work, "Replace B")
    reviewer_1, user_1 = await _member(
        owner, work["project_id"], env, "replace-r1@a05.test", "reviewer"
    )
    reviewer_2, user_2 = await _member(
        owner, work["project_id"], env, "replace-r2@a05.test", "reviewer"
    )
    bulk = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-nodes",
        {
            "targets": [
                {"node_kind": "actor", "node_id": actor_a},
                {"node_kind": "actor", "node_id": actor_b},
            ],
            "assigned_to_user_id": user_1,
        },
    )
    assert bulk.is_success, bulk.text
    single = await _create_task(
        owner,
        work["project_id"],
        actor_a,
        user_2,
        await _revision(env, work["project_id"], work["branch"]),
    )
    async with env.factory() as session:
        old = await session.get(CollaborationTaskModel, bulk.json()["id"])
        new = await session.get(CollaborationTaskModel, single["id"])
        assert old.status == "superseded"
        assert old.public_ref
        assert old.decision_note
        assert new.status == "open"
        audits = (
            await session.execute(
                select(AuditLogModel).where(
                    AuditLogModel.action_type == "task_superseded",
                    AuditLogModel.task_id == old.id,
                )
            )
        ).scalars().all()
        assert audits

    old_decision = await _decide(
        reviewer_1, env, work, bulk.json()["id"], {"decision": "approve"}
    )
    print(
        "replacement old/new", old.status, new.status,
        "old reviewer", old_decision.status_code, old_decision.text,
    )
    assert old_decision.status_code == 400, old_decision.text
    new_decision = await _decide(
        reviewer_2, env, work, single["id"], {"decision": "approve"}
    )
    assert new_decision.status_code == 200, new_decision.text
    print("replacement new reviewer", new_decision.status_code)
    async with env.factory() as session:
        actor = await session.get(ActorModel, actor_a)
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "actor",
                ConfirmationBindingModel.logical_uuid == actor.logical_uuid,
            )
        )
        assert binding is not None and binding.task_id == single["id"]


@pytest.mark.asyncio
async def test_direct_confirmation_replaces_open_task(env):
    owner, _, work = await _owner_and_project(env, "A05 review direct replace")
    actor_id, revision = await _create_actor(env, owner, work)
    reviewer, user_id = await _member(
        owner, work["project_id"], env, "direct-replace@a05.test", "reviewer"
    )
    task = await _create_task(
        owner, work["project_id"], actor_id, user_id, revision=revision
    )
    response = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {
            "node_kind": "actor",
            "node_id": actor_id,
            "confirmation_status": "confirmed",
        },
    )
    assert response.status_code == 200, response.text
    async with env.factory() as session:
        old = await session.get(CollaborationTaskModel, task["id"])
        assert old.status == "superseded"
    stale = await _decide(
        reviewer, env, work, task["id"], {"decision": "approve"}
    )
    print("direct replaces open", old.status, "old reviewer", stale.status_code)
    assert stale.status_code == 400, stale.text


@pytest.mark.asyncio
async def test_scenario_depends_on_participant_semantics_and_open_task_invalidation(env):
    owner, _, work = await _owner_and_project(env, "A05 review semantics")
    actor_id, _ = await _create_actor(env, owner, work, "Semantic actor")
    feature = await _call(
        env,
        owner,
        work,
        "POST",
        "/features",
        {"name": "Semantic feature", "description": "Feature meaning"},
    )
    assert feature.is_success, feature.text
    scenario = await _call(
        env,
        owner,
        work,
        "POST",
        "/scenarios",
        {
            "feature_id": feature.json()["feature_id"],
            "actor_id": actor_id,
            "name": "Semantic scenario",
            "content": "If address changes, validate it.",
        },
    )
    assert scenario.is_success, scenario.text
    scenario_id = scenario.json()["scenario_id"]
    criterion = await _call(
        env,
        owner,
        work,
        "POST",
        f"/scenarios/{scenario_id}/acceptance_criteria",
        {"content": "Reject incomplete address."},
    )
    assert criterion.is_success, criterion.text
    criterion_id = criterion.json()["criterion_id"]

    confirmed = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {
            "node_kind": "scenario",
            "node_id": scenario_id,
            "confirmation_status": "confirmed",
        },
    )
    assert confirmed.is_success, confirmed.text
    changed_actor = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/actors/{actor_id}",
        {"description": "Materially different responsibilities"},
    )
    assert changed_actor.is_success, changed_actor.text
    async with env.factory() as session:
        scenario_row = await session.get(ScenarioModel, scenario_id)
        binding = await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.kind == "scenario",
                ConfirmationBindingModel.logical_uuid
                == scenario_row.logical_uuid,
            )
        )
        print(
            "semantic actor change",
            scenario_row.confirmation_status,
            "binding",
            bool(binding),
        )
        assert scenario_row.confirmation_status == "needs_confirmation"
        assert binding is None

    # 只有开放任务、尚无 binding 的对象：修改验收内容必须在同一事务内冲销任务。
    reviewer, user_id = await _member(
        owner, work["project_id"], env, "semantic-reviewer@a05.test", "reviewer"
    )
    task = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-node",
        {
            "node_kind": "scenario",
            "node_id": scenario_id,
            "assigned_to_user_id": user_id,
        },
    )
    assert task.is_success, task.text
    criterion_changed = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/scenarios/{scenario_id}/acceptance_criteria/{criterion_id}",
        {"content": "Accept incomplete address."},
    )
    assert criterion_changed.is_success, criterion_changed.text
    async with env.factory() as session:
        task_row = await session.get(CollaborationTaskModel, task.json()["id"])
        print("open task after criterion change", task_row.status)
        assert task_row.status == "superseded"
    stale = await _decide(
        reviewer, env, work, task.json()["id"], {"decision": "approve"}
    )
    assert stale.status_code == 400, stale.text


@pytest.mark.asyncio
async def test_summary_basis_and_task_refs_are_workspace_scoped(env):
    owner, _, work = await _owner_and_project(env, "A05 review read")
    actor_id, _ = await _create_actor(env, owner, work, "Read actor")
    reviewer, user_id = await _member(
        owner, work["project_id"], env, "read-reviewer@a05.test", "reviewer"
    )
    task = await _create_task(
        owner,
        work["project_id"],
        actor_id,
        user_id,
        revision=await _revision(env, work["project_id"], work["branch"]),
    )
    public_ref = task["publicRef"]
    assert public_ref
    main = await _main_branch(env, work)

    editable_summary = await owner.get(
        f"/api/projects/{work['project_id']}/confirmation-summary",
        params={"branch": work["branch"]},
    )
    main_summary = await owner.get(
        f"/api/projects/{work['project_id']}/confirmation-summary",
        params={"branch": main},
    )
    print(
        "summary branch counts", editable_summary.json()["openTaskCount"],
        main_summary.json()["openTaskCount"],
    )
    assert editable_summary.json()["openTaskCount"] == 1
    assert main_summary.json()["openTaskCount"] == 0

    basis = await owner.get(
        f"/api/projects/{work['project_id']}/confirmation-basis",
        params={"branch": work["branch"]},
    )
    assert basis.status_code == 200, basis.text
    main_basis = await owner.get(
        f"/api/projects/{work['project_id']}/confirmation-basis",
        params={"branch": main},
    )
    assert main_basis.status_code == 200
    assert main_basis.json() == []

    by_ref = await owner.get(
        f"/api/projects/{work['project_id']}/tasks/{public_ref}"
    )
    assert by_ref.status_code == 200, by_ref.text
    assert by_ref.json()["publicRef"] == public_ref
    by_number = await owner.get(
        f"/api/projects/{work['project_id']}/tasks/{task['id']}"
    )
    print("task refs", public_ref, by_ref.status_code, by_number.status_code)
    assert by_number.status_code == 200

    my_tasks = await reviewer.get("/api/me/tasks")
    assert my_tasks.status_code == 200
    mine = next(
        item for item in my_tasks.json() if item["task"]["id"] == task["id"]
    )
    assert mine["task"]["publicRef"] == public_ref
    assert mine["task"]["workspaceBranch"]
    assert mine["task"]["workspaceBranch"] != "main"

    decided = await _decide(
        reviewer, env, work, public_ref, {"decision": "approve"}
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["publicRef"] == public_ref
    basis_after = await owner.get(
        f"/api/projects/{work['project_id']}/confirmation-basis",
        params={"branch": work["branch"]},
    )
    assert basis_after.status_code == 200
    assert len(basis_after.json()) == 1
    print("basis after decision", basis_after.json())
    assert basis_after.json()[0]["taskRef"] == public_ref
