"""B01-05: 独立审核以真实用户身份判断，reviewer 不获得普通编辑权。"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

from backend.mcp.server import server
from backend.tests.project_lifecycle.helpers import login, provision, register
from backend.tests.mcp.conftest import build_context
from backend.tests.mcp.test_capability_surface import (
    ALL_SCOPES,
    _call,
    _call_error,
    _new_project,
)


@pytest.mark.asyncio
async def test_b01_independent_review_identity_and_task_permission(mcp_env):
    client, owner_id, project_id, editable_branch, main_branch, _revision = (
        await _new_project(mcp_env)
    )
    reviewer_client = mcp_env.make_client()
    reviewer_email = f"b01-reviewer-{uuid.uuid4().hex}@test.local"
    reviewer_id = await register(reviewer_client, reviewer_email)
    added = await client.post(
        f"/api/projects/{project_id}/members",
        json={"email": reviewer_email, "role": "reviewer"},
    )
    assert added.status_code == 200, added.text

    owner_a = build_context(
        owner_id, scopes=ALL_SCOPES, connection_public_id="conn-owner-a"
    )
    owner_b = build_context(
        owner_id, scopes=ALL_SCOPES, connection_public_id="conn-owner-b"
    )
    reviewer = build_context(
        reviewer_id, scopes=ALL_SCOPES, connection_public_id="conn-reviewer"
    )

    policy = await _call(
        "update_merge_policy",
        {
            "project_ref": project_id,
            "policy": "independent_review",
            "expected_policy_revision": 1,
        },
        owner_a,
    )
    assert policy["policy"] == "independent_review"

    branch = await _call(
        "create_branch",
        {
            "project_ref": project_id,
            "name": "independent-review-branch",
            "source_branch_public_id": editable_branch,
            "idempotency_key": "b01-ind-review-branch",
        },
        owner_a,
    )
    source_branch = branch["branch_ref"]
    committed = await _call(
        "apply_and_commit",
        {
            "project_ref": project_id,
            "branch_ref": source_branch,
            "operations": [
                {
                    "op": "create",
                    "kind": "feature",
                    "client_ref": "review-feature",
                    "fields": {"name": "Review Feature"},
                }
            ],
            "message": "review branch commit",
            "expected_model_revision": 1,
            "idempotency_key": "b01-ind-review-commit",
        },
        owner_a,
    )
    assert committed["commit"]["public_id"]
    mr = await _call(
        "create_merge_request",
        {
            "project_ref": project_id,
            "title": "Independent review MR",
            "source_branch_public_id": source_branch,
            "target_branch_public_id": main_branch,
            "idempotency_key": "b01-ind-review-mr",
        },
        owner_a,
    )
    mr_ref = mr["mr_ref"]

    # 作者的两个不同连接都不能充当独立审核人。
    for connection_context in (owner_a, owner_b):
        error = await _call_error(
            "review_merge_request",
            {
                "project_ref": project_id,
                "mr_ref": mr_ref,
                "decision": "approved",
            },
            connection_context,
        )
        assert error["ok"] is False
        assert "reviewer_must_be_independent" in error["error"]["message"]

    # 独立 reviewer 才能完成审核。
    approved = await _call(
        "review_merge_request",
        {"project_ref": project_id, "mr_ref": mr_ref, "decision": "approved"},
        reviewer,
    )
    assert approved["merge_request"]["decision"] == "approved"
    assert approved["merge_request"]["status"] == "active"
    assert approved["merge_request"]["reviewer_user_id"] == reviewer_id

    # Reviewer 可处理分配给自己的任务，但没有普通编辑权。
    project_detail = await _call(
        "get_project",
        {"project_ref": project_id, "branch_ref": source_branch},
        owner_a,
    )
    revision = project_detail["project"]["model_revision"]
    created = await _call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": source_branch,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "task-actor",
                    "fields": {"name": "Task Actor", "description": ""},
                }
            ],
            "expected_model_revision": revision,
            "idempotency_key": "b01-review-task-actor",
        },
        owner_a,
    )
    actor_id = created["refs"]["task-actor"]["id"]
    task = await _call(
        "create_confirmation_task",
        {
            "project_ref": project_id,
            "branch_ref": source_branch,
            "node_kind": "actor",
            "node_id": actor_id,
            "assigned_to_user_id": reviewer_id,
            "title": "Reviewer task",
            "idempotency_key": "b01-review-task",
        },
        owner_a,
    )
    project_detail = await _call(
        "get_project",
        {"project_ref": project_id, "branch_ref": source_branch},
        owner_a,
    )
    revised = project_detail["project"]["model_revision"]
    decided = await _call(
        "decide_task",
        {
            "project_ref": project_id,
            "task_ref": task["task_ref"],
            "decision": "approve",
            "expected_model_revision": revised,
            "idempotency_key": "b01-review-task-decide",
        },
        reviewer,
    )
    assert decided["task"]["status"] in {"approved", "completed", "decided", "done"}

    denied = await _call_error(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": source_branch,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "client_ref": "reviewer-edit",
                    "fields": {"name": "Forbidden Edit", "description": ""},
                }
            ],
            "expected_model_revision": revised,
            "idempotency_key": "b01-reviewer-edit-denied",
        },
        reviewer,
    )
    assert denied["ok"] is False
    assert denied["error"]["status"] == 403

    # 审核通过后，按合并预览的真实依据完成合入。
    preview = await _call(
        "get_merge_request",
        {"project_ref": project_id, "mr_ref": mr_ref, "view": "preview"},
        owner_a,
    )
    merged = await _call(
        "merge_merge_request",
        {
            "project_ref": project_id,
            "mr_ref": mr_ref,
            "payload": {
                "resolutions": [],
                "merge_base_public_id": preview["result"]["merge_base_public_id"],
                "source_head_public_id": preview["result"]["source_head_public_id"],
                "target_head_public_id": preview["result"]["target_head_public_id"],
                "target_model_revision": preview["result"]["target_model_revision"],
                "policy_revision": preview["result"]["policy_revision"],
            },
            "idempotency_key": "b01-ind-review-merge",
        },
        owner_a,
    )
    assert merged["merge"]["status"] == "merged"
