import pytest
from sqlalchemy import select

from backend.database.model import (
    CollaborationTaskModel,
    ConfirmationBindingModel,
    FlowModel,
    FlowStepModel,
)
from backend.tests.confirmation.test_workflows import (
    _decide,
    _member,
    _owner_and_project,
    _revision,
)


async def _call(env, client, work, method, path, payload=None, headers=None):
    revision = await _revision(env, work["project_id"], work["branch"])
    return await client.request(
        method,
        f"/api/projects/{work['project_id']}{path}",
        params={"branch": work["branch"]},
        json=payload,
        headers={"X-Model-Revision": str(revision), **(headers or {})},
    )


async def _business_matrix(env, owner, work):
    bo = await _call(
        env, owner, work, "POST", "/business_objects", {"name": "订单", "description": ""}
    )
    assert bo.is_success, bo.text
    bo_id = bo.json()["business_object_id"]
    attribute = await _call(
        env,
        owner,
        work,
        "POST",
        f"/business_objects/{bo_id}/attributes",
        {
            "name": "金额",
            "description": "订单金额",
            "data_type": "number",
            "example": "1",
        },
    )
    assert attribute.is_success, attribute.text
    unrelated_bo = await _call(
        env, owner, work, "POST", "/business_objects", {"name": "无关对象", "description": ""}
    )
    assert unrelated_bo.is_success
    unrelated_attr = await _call(
        env,
        owner,
        work,
        "POST",
        f"/business_objects/{unrelated_bo.json()['business_object_id']}/attributes",
        {
            "name": "无关属性",
            "description": "",
            "data_type": "number",
            "example": "",
        },
    )
    assert unrelated_attr.is_success

    flow = await _call(env, owner, work, "POST", "/flows", {"name": "流程", "description": ""})
    assert flow.is_success, flow.text
    flow_id = flow.json()["flow_id"]
    steps = []
    for name in ("步骤一", "步骤二"):
        step = await _call(
            env,
            owner,
            work,
            "POST",
            f"/flows/{flow_id}/steps",
            {
                "name": name,
                "description": "",
                "step_type": "systemAction",
                "input_business_object_ids": [bo_id] if name == "步骤一" else [],
                "output_business_object_ids": [],
            },
        )
        assert step.is_success, step.text
        steps.append(step.json()["stepId"])
    transition = await _call(
        env,
        owner,
        work,
        "POST",
        f"/flows/{flow_id}/transitions",
        {
            "sourceStepId": steps[0],
            "targetStepId": steps[1],
            "label": "默认",
        },
    )
    assert transition.is_success, transition.text
    async with env.factory() as session:
        step_one = await session.get(FlowStepModel, steps[0])
        flow_row = await session.get(FlowModel, flow_id)
        assert step_one is not None and flow_row is not None
        return {
            "bo_id": bo_id,
            "attribute_id": attribute.json()["attribute_id"],
            "unrelated_bo_id": unrelated_bo.json()["business_object_id"],
            "unrelated_attribute_id": unrelated_attr.json()["attribute_id"],
            "flow_id": flow_id,
            "flow_uuid": flow_row.logical_uuid,
            "step_id": steps[0],
            "step_uuid": step_one.logical_uuid,
            "transition_id": transition.json()["id"],
            "workspace_id": step_one.workspace_id,
        }


async def _rule(env, owner, work, title, statement):
    response = await _call(
        env,
        owner,
        work,
        "POST",
        "/rules",
        {"title": title, "statement": statement},
    )
    assert response.is_success, response.text
    return response.json()["id"]


async def _link(env, owner, work, rule_id, kind, logical_uuid):
    response = await _call(
        env,
        owner,
        work,
        "POST",
        f"/rules/{rule_id}/links",
        {
            "target_kind": kind,
            "target_logical_uuid": logical_uuid,
            "link_purpose": "applies_to",
            "context_text": "直接关联",
        },
    )
    assert response.status_code == 201, response.text


async def _confirm(env, owner, work, kind, node_id):
    response = await _call(
        env,
        owner,
        work,
        "PATCH",
        "/node-status",
        {"node_kind": kind, "node_id": node_id, "confirmation_status": "confirmed"},
    )
    assert response.status_code == 200, response.text


async def _binding(env, workspace_id, kind, logical_uuid):
    async with env.factory() as session:
        return await session.scalar(
            select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.workspace_id == workspace_id,
                ConfirmationBindingModel.kind == kind,
                ConfirmationBindingModel.logical_uuid == logical_uuid,
            )
        )


async def _status(env, model, row_id):
    async with env.factory() as session:
        return (await session.get(model, row_id)).confirmation_status


@pytest.mark.asyncio
async def test_flow_and_step_depend_on_bo_attributes_and_rule_bodies(env):
    owner, _, work = await _owner_and_project(env, "A05 review4 flow")
    matrix = await _business_matrix(env, owner, work)
    await _confirm(env, owner, work, "flow", matrix["flow_id"])
    await _confirm(env, owner, work, "flow_step", matrix["step_id"])

    changed_attr = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/business_objects/{matrix['bo_id']}/attributes/{matrix['attribute_id']}",
        {
            "name": "金额",
            "description": "订单金额",
            "data_type": "string",
            "example": "1",
        },
    )
    assert changed_attr.is_success, changed_attr.text
    print(
        "flow/step after attribute type",
        await _status(env, FlowModel, matrix["flow_id"]),
        await _status(env, FlowStepModel, matrix["step_id"]),
    )
    assert await _status(env, FlowModel, matrix["flow_id"]) == "needs_confirmation"
    assert await _status(env, FlowStepModel, matrix["step_id"]) == "needs_confirmation"
    assert await _binding(env, matrix["workspace_id"], "flow", matrix["flow_uuid"]) is None
    assert await _binding(env, matrix["workspace_id"], "flow_step", matrix["step_uuid"]) is None
    print(
        "attribute change invalidation",
        "flow", await _status(env, FlowModel, matrix["flow_id"]),
        "step", await _status(env, FlowStepModel, matrix["step_id"]),
    )

    # 关联规则正文变更：流程和步骤均失效。
    await _confirm(env, owner, work, "flow", matrix["flow_id"])
    await _confirm(env, owner, work, "flow_step", matrix["step_id"])
    rule_id = await _rule(env, owner, work, "金额规则", "金额低于 1 时拒绝")
    await _link(env, owner, work, rule_id, "flow", matrix["flow_uuid"])
    await _link(env, owner, work, rule_id, "flow_step", matrix["step_uuid"])
    await _link(
        env,
        owner,
        work,
        rule_id,
        "flow_transition",
        # 转移逻辑 UUID 从数据库读取，避免用物理 ID 参与映射。
        (
            await _transition_uuid(env)
        ),
    )
    await _confirm(env, owner, work, "flow", matrix["flow_id"])
    await _confirm(env, owner, work, "flow_step", matrix["step_id"])
    changed_rule = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/rules/{rule_id}",
        {"title": "金额规则", "statement": "金额低于 100 时拒绝"},
    )
    assert changed_rule.is_success, changed_rule.text
    print(
        "flow/step after rule body",
        await _status(env, FlowModel, matrix["flow_id"]),
        await _status(env, FlowStepModel, matrix["step_id"]),
    )
    assert await _status(env, FlowModel, matrix["flow_id"]) == "needs_confirmation"
    assert await _status(env, FlowStepModel, matrix["step_id"]) == "needs_confirmation"
    assert await _binding(env, matrix["workspace_id"], "flow", matrix["flow_uuid"]) is None
    assert await _binding(env, matrix["workspace_id"], "flow_step", matrix["step_uuid"]) is None
    print(
        "attribute change invalidation",
        "flow", await _status(env, FlowModel, matrix["flow_id"]),
        "step", await _status(env, FlowStepModel, matrix["step_id"]),
    )

    # 无关对象属性变更不影响流程/步骤。
    await _confirm(env, owner, work, "flow", matrix["flow_id"])
    await _confirm(env, owner, work, "flow_step", matrix["step_id"])
    unrelated = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/business_objects/{matrix['unrelated_bo_id']}/attributes/{matrix['unrelated_attribute_id']}",
        {
            "name": "无关属性",
            "description": "",
            "data_type": "string",
            "example": "",
        },
    )
    assert unrelated.is_success, unrelated.text
    print(
        "unrelated attribute change",
        await _status(env, FlowModel, matrix["flow_id"]),
        await _status(env, FlowStepModel, matrix["step_id"]),
    )
    assert await _status(env, FlowModel, matrix["flow_id"]) == "confirmed"
    assert await _status(env, FlowStepModel, matrix["step_id"]) == "confirmed"
    assert await _binding(env, matrix["workspace_id"], "flow_step", matrix["step_uuid"]) is not None

    # 只有开放任务的步骤：关联规则正文变化立即 supersede，历史快照保留。
    reviewer, reviewer_id = await _member(
        owner, work["project_id"], env, "flow-reviewer@a05.test", "reviewer"
    )
    rule_two = await _rule(env, owner, work, "第二规则", "金额低于 1 时拒绝")
    await _link(env, owner, work, rule_two, "flow_step", matrix["step_uuid"])
    task_response = await _call(
        env,
        owner,
        work,
        "POST",
        "/tasks/confirm-node",
        {
            "node_kind": "flow_step",
            "node_id": matrix["step_id"],
            "assigned_to_user_id": reviewer_id,
            "title": "流程步骤历史任务",
        },
    )
    assert task_response.is_success, task_response.text
    task_id = task_response.json()["id"]
    task_ref = task_response.json()["publicRef"]
    await _call(
        env,
        owner,
        work,
        "PUT",
        f"/rules/{rule_two}",
        {"title": "第二规则", "statement": "金额低于 100 时拒绝"},
    )
    async with env.factory() as session:
        task_row = await session.get(CollaborationTaskModel, task_id)
        print("open task after rule body", task_row.status)
        assert task_row.status == "superseded"
        assert task_row.content_snapshot is not None
        print(
            "open task after rule body",
            task_row.status,
            task_row.public_ref,
            bool(task_row.content_snapshot),
        )
    old_decision = await _decide(
        reviewer, env, work, task_ref, {"decision": "approve"}
    )
    assert old_decision.status_code == 400, old_decision.text
    history = await owner.get(
        f"/api/projects/{work['project_id']}/tasks/{task_ref}"
    )
    assert history.status_code == 200
    assert history.json()["status"] == "superseded"
    assert history.json()["contentSnapshot"] is not None


async def _transition_uuid(env):
    # DB 中当前仅有一个 transition；测试夹具保证唯一。
    async with env.factory() as session:
        from backend.database.model import FlowTransitionModel

        return await session.scalar(select(FlowTransitionModel.logical_uuid))
