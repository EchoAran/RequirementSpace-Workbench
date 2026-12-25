import pytest
from datetime import UTC, datetime, timedelta
from sqlalchemy import func, select

from backend.database.model import (
    ActivityEventModel,
    AuditLogModel,
    BranchWorkspaceModel,
    FlowTransitionModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementBranchModel,
)
from backend.tests.confirmation.test_workflows import _owner_and_project, _revision


async def _call(env, client, work, method, path, payload=None):
    revision = await _revision(env, work["project_id"], work["branch"])
    return await client.request(
        method,
        f"/api/projects/{work['project_id']}{path}",
        params={"branch": work["branch"]},
        json=payload,
        headers={"X-Model-Revision": str(revision)},
    )


async def _state(env, workspace_id):
    async with env.factory() as session:
        counts = [
            int(await session.scalar(select(func.count()).select_from(model)))
            for model in (
                FlowTransitionModel,
                AuditLogModel,
                ActivityEventModel,
                OperationReceiptModel,
            )
        ]
        revision = int(
            await session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
        )
        transition = await session.scalar(
            select(FlowTransitionModel).where(
                FlowTransitionModel.workspace_id == workspace_id
            )
        )
        return {
            "counts": counts,
            "revision": revision,
            "label": transition.label,
            "updated_at": transition.updated_at,
        }


@pytest.mark.asyncio
async def test_transition_last_seen_compares_instants_and_rejects_stale_without_writes(env):
    owner, _, work = await _owner_and_project(env, "A06 transition time")
    flow = await _call(env, owner, work, "POST", "/flows", {"name": "时区流程", "description": ""})
    assert flow.status_code == 200, flow.text
    flow_id = flow.json()["flow_id"]
    steps = []
    for index in (1, 2):
        step = await _call(
            env,
            owner,
            work,
            "POST",
            f"/flows/{flow_id}/steps",
            {"name": f"步骤{index}", "step_type": "systemAction"},
        )
        assert step.status_code == 200, step.text
        steps.append(step.json()["stepId"])
    transition = await _call(
        env,
        owner,
        work,
        "POST",
        f"/flows/{flow_id}/transitions",
        {"source_step_id": steps[0], "target_step_id": steps[1], "label": "初始"},
    )
    assert transition.status_code == 200, transition.text
    transition_id = transition.json()["id"]
    detail = await owner.get(
        f"/api/projects/{work['project_id']}/flows/{flow_id}/transitions/{transition_id}",
        params={"branch": work["branch"]},
    )
    assert detail.status_code == 200, detail.text
    updated_at = detail.json()["updatedAt"]
    print("transition detail time", updated_at, flush=True)
    parsed = datetime.fromisoformat(updated_at)
    assert parsed.tzinfo is not None
    project_detail = await owner.get(
        f"/api/projects/{work['project_id']}",
        params={"branch": work["branch"]},
    )
    assert project_detail.status_code == 200
    detail_transition = project_detail.json()["flows"][0]["transitions"][0]
    assert detail_transition["updatedAt"] == updated_at
    exported = await owner.get(
        f"/api/projects/{work['project_id']}/export/json",
        params={"ref": f"workspace:{work['branch']}"},
    )
    assert exported.status_code == 200, exported.text
    exported_transition = exported.json()["flows"][0]["transitions"][0]
    assert exported_transition["updatedAt"] == updated_at
    first = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/flows/{flow_id}/transitions/{transition_id}",
        {"label": "第一次保存", "lastSeenUpdatedAt": updated_at},
    )
    assert first.status_code == 200, first.text
    first_updated = first.json()["updatedAt"]
    first_instant = datetime.fromisoformat(first_updated)
    assert first_instant.tzinfo is not None
    current_detail = await owner.get(
        f"/api/projects/{work['project_id']}/flows/{flow_id}/transitions/{transition_id}",
        params={"branch": work["branch"]},
    )
    assert current_detail.json()["updatedAt"] == first_updated
    first_project_detail = await owner.get(
        f"/api/projects/{work['project_id']}",
        params={"branch": work["branch"]},
    )
    assert first_project_detail.json()["flows"][0]["transitions"][0]["updatedAt"] == first_updated
    first_export = await owner.get(
        f"/api/projects/{work['project_id']}/export/json",
        params={"ref": f"workspace:{work['branch']}"},
    )
    assert first_export.json()["flows"][0]["transitions"][0]["updatedAt"] == first_updated
    async with env.factory() as session:
        workspace = await session.scalar(
            select(BranchWorkspaceModel)
            .join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
            )
            .where(RequirementBranchModel.public_id == work["branch"])
        )
    first_state = await _state(env, workspace.id)
    db_instant = first_state["updated_at"]
    if db_instant.tzinfo is None:
        db_instant = db_instant.replace(tzinfo=datetime.fromisoformat(first_updated).tzinfo)
    assert db_instant == first_instant
    second = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/flows/{flow_id}/transitions/{transition_id}",
        {"label": "用 PUT 响应再次保存", "lastSeenUpdatedAt": first_updated},
    )
    assert second.status_code == 200, second.text
    second_updated = second.json()["updatedAt"]
    utc_value = datetime.fromisoformat(second_updated).astimezone(UTC).isoformat()
    utc_saved = await _call(
        env,
        owner,
        work,
        "PUT",
        f"/flows/{flow_id}/transitions/{transition_id}",
        {"label": "UTC 等价保存", "lastSeenUpdatedAt": utc_value},
    )
    assert utc_saved.status_code == 200, utc_saved.text
    third_updated = utc_saved.json()["updatedAt"]
    before = await _state(env, workspace.id)
    early = (
        datetime.fromisoformat(third_updated) - timedelta(microseconds=500)
    ).isoformat()
    for label, timestamp in (("early", early), ("old", updated_at)):
        rejected = await _call(
            env,
            owner,
            work,
            "PUT",
            f"/flows/{flow_id}/transitions/{transition_id}",
            {"label": f"不应写入-{label}", "lastSeenUpdatedAt": timestamp},
        )
        assert rejected.status_code == 409, (label, rejected.text)
        assert "modified by another operation" in rejected.text
        after = await _state(env, workspace.id)
        assert after == before, (label, before, after)
        print("transition stale", label, rejected.status_code, rejected.text, before, after)
    final_detail = await owner.get(
        f"/api/projects/{work['project_id']}/flows/{flow_id}/transitions/{transition_id}",
        params={"branch": work["branch"]},
    )
    assert final_detail.json()["updatedAt"] == third_updated
    assert final_detail.json()["label"] == "UTC 等价保存"
