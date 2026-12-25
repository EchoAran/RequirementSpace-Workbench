"""B01 §12: 为仅有工具发现证据的能力补充真实业务调用。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    GenerativeDraftModel,
    PerceptionSlotModel,
)
from backend.tests.generation_and_candidates.helpers import db_ids
from backend.tests.mcp.conftest import build_context
from backend.tests.mcp.test_capability_surface import (
    ALL_SCOPES,
    _call,
    _new_project,
    _revision,
)


@pytest.mark.asyncio
async def test_b01_identity_and_project_read_tools_business_execution(mcp_env):
    client, user_id, project_id, _branch_id, _main_id, _revision_value = (
        await _new_project(mcp_env)
    )
    context = build_context(user_id, scopes=ALL_SCOPES)
    identity = await _call("get_connection_context", {}, context)
    assert identity["ok"] is True
    assert identity["account_ref"] == f"account:{user_id}"
    assert identity["connection_ref"]
    assert identity["scopes"]

    listed = await _call("list_projects", {}, context)
    assert listed["ok"] is True
    assert any(item["project_ref"] == project_id for item in listed["items"])


@pytest.mark.asyncio
async def test_b01_scenario_write_tools_execute_all_operations(mcp_env):
    client, user_id, project_id, branch_id, _main_id, revision = (
        await _new_project(mcp_env)
    )
    context = build_context(user_id, scopes=ALL_SCOPES)
    created = await _call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "buyer",
                    "fields": {"name": "买家", "description": "下单"},
                },
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "order",
                    "fields": {
                        "name": "下单",
                        "description": "提交订单",
                        "actors": [{"kind": "actor", "client_ref": "buyer"}],
                    },
                },
            ],
            "expected_model_revision": revision,
            "idempotency_key": f"b01-scenario-fixture-{uuid.uuid4().hex}",
        },
        context,
    )
    actor_ref = created["refs"]["buyer"]
    feature_ref = created["refs"]["order"]
    revision = await _revision(client, project_id, branch_id)
    scenario = await _call(
        "write_scenario",
        {
            "operation": "create",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "fields": {
                "name": "下单成功",
                "content": "买家提交订单",
                "feature": {
                    "kind": "feature",
                    "logical_uuid": feature_ref["logical_uuid"],
                },
                "actor": {
                    "kind": "actor",
                    "logical_uuid": actor_ref["logical_uuid"],
                },
            },
            "expected_model_revision": revision,
            "idempotency_key": f"b01-scenario-create-{uuid.uuid4().hex}",
        },
        context,
    )
    scenario_ref = scenario["refs"]["input"]
    revision = await _revision(client, project_id, branch_id)
    criterion = await _call(
        "write_acceptance_criterion",
        {
            "operation": "create",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "fields": {
                "content": "订单创建成功",
                "scenario": {
                    "kind": "scenario",
                    "logical_uuid": scenario_ref["logical_uuid"],
                },
            },
            "expected_model_revision": revision,
            "idempotency_key": f"b01-ac-create-{uuid.uuid4().hex}",
        },
        context,
    )
    criterion_ref = criterion["refs"]["input"]
    revision = await _revision(client, project_id, branch_id)
    await _call(
        "write_scenario",
        {
            "operation": "update",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "object_ref": f"scenario:{scenario_ref['logical_uuid']}",
            "fields": {"name": "下单成功（已更新）"},
            "expected_model_revision": revision,
            "idempotency_key": f"b01-scenario-update-{uuid.uuid4().hex}",
        },
        context,
    )
    revision = await _revision(client, project_id, branch_id)
    await _call(
        "write_acceptance_criterion",
        {
            "operation": "update",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "object_ref": f"acceptance_criterion:{criterion_ref['logical_uuid']}",
            "fields": {"content": "订单创建成功（已更新）"},
            "expected_model_revision": revision,
            "idempotency_key": f"b01-ac-update-{uuid.uuid4().hex}",
        },
        context,
    )
    revision = await _revision(client, project_id, branch_id)
    await _call(
        "write_acceptance_criterion",
        {
            "operation": "delete",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "object_ref": f"acceptance_criterion:{criterion_ref['logical_uuid']}",
            "expected_model_revision": revision,
            "idempotency_key": f"b01-ac-delete-{uuid.uuid4().hex}",
        },
        context,
    )
    revision = await _revision(client, project_id, branch_id)
    deleted = await _call(
        "write_scenario",
        {
            "operation": "delete",
            "project_ref": project_id,
            "branch_ref": branch_id,
            "object_ref": f"scenario:{scenario_ref['logical_uuid']}",
            "expected_model_revision": revision,
            "idempotency_key": f"b01-scenario-delete-{uuid.uuid4().hex}",
        },
        context,
    )
    assert deleted["model_revision"] == revision + 1


@pytest.mark.asyncio
async def test_b01_me_tasks_and_perception_slot_business_execution(mcp_env):
    client, user_id, project_id, branch_id, _main_id, revision = (
        await _new_project(mcp_env)
    )
    context = build_context(user_id, scopes=ALL_SCOPES)
    actor = await _call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "task-actor",
                    "fields": {"name": "任务参与者", "description": ""},
                }
            ],
            "expected_model_revision": revision,
            "idempotency_key": f"b01-task-fixture-{uuid.uuid4().hex}",
        },
        context,
    )
    task = await _call(
        "create_confirmation_task",
        {
            "project_ref": project_id,
            "branch_ref": branch_id,
            "node_kind": "actor",
            "node_id": actor["refs"]["task-actor"]["id"],
            "assigned_to_user_id": user_id,
            "title": "My task",
            "idempotency_key": f"b01-my-task-{uuid.uuid4().hex}",
        },
        context,
    )
    tasks = await _call(
        "list_my_tasks",
        {"project_ref": project_id},
        context,
    )
    assert any(item["task_ref"] == task["task_ref"] for item in tasks["items"])

    ids = await db_ids(mcp_env, project_id)
    async with mcp_env.factory() as session:
        session.add(
            PerceptionSlotModel(
                project_id=ids["project_db_id"],
                workspace_id=ids["workspace_id"],
                perception_kind="ACTOR",
                description="slot for delete test",
            )
        )
        await session.commit()
    deleted = await _call(
        "delete_perception_slot",
        {"project_ref": project_id, "branch_ref": branch_id},
        context,
    )
    assert deleted["message"] == "perception_slot_deleted"
    async with mcp_env.factory() as session:
        remaining = int(
            await session.scalar(
                select(func.count())
                .select_from(PerceptionSlotModel)
                .where(
                    PerceptionSlotModel.project_id == ids["project_db_id"]
                )
            )
        )
    assert remaining == 0


@pytest.mark.asyncio
async def test_b01_generation_draft_discard_business_execution(
    mcp_env, monkeypatch
):
    monkeypatch.setattr(
        "backend.api.modules.decision_workflow.draft_store.AsyncSessionLocal",
        mcp_env.factory,
    )
    client, user_id, project_id, _branch_id, _main_id, _revision_value = (
        await _new_project(mcp_env)
    )
    ids = await db_ids(mcp_env, project_id)
    draft_id = f"b01-discard-{uuid.uuid4().hex}"
    async with mcp_env.factory() as session:
        session.add(
            GenerativeDraftModel(
                draft_id=draft_id,
                owner_user_id=user_id,
                project_id=ids["project_db_id"],
                draft_type="actor",
                payload={},
            )
        )
        await session.commit()
    context = build_context(user_id, scopes=ALL_SCOPES)
    discarded = await _call(
        "discard_generation_draft",
        {"kind": "actor", "draft_id": draft_id},
        context,
    )
    message = discarded.get("message") or (discarded.get("result") or {}).get(
        "message"
    )
    assert message == "draft_discarded"
    async with mcp_env.factory() as session:
        remaining = await session.scalar(
            select(GenerativeDraftModel.id).where(
                GenerativeDraftModel.draft_id == draft_id
            )
        )
    assert remaining is None
