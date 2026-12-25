import asyncio
import json

import pytest
from sqlalchemy import func, select

from backend.database.model import (
    PerceptionJobModel,
    PreviewShadowDraftModel,
    PrototypePreviewModel,
)
from backend.tests.confirmation.test_workflows import _member, _owner_and_project, _revision
from backend.tests.confirmation.conftest import env  # noqa: F401


async def _next_event(lines, expected=None, timeout=8):
    while True:
        line = await asyncio.wait_for(anext(lines), timeout)
        if not line.startswith("event:"):
            continue
        name = line.split(":", 1)[1].strip()
        if expected is not None and name != expected:
            continue
        data = await asyncio.wait_for(anext(lines), timeout)
        while not data.startswith("data:"):
            data = await asyncio.wait_for(anext(lines), timeout)
        return name, json.loads(data.split(":", 1)[1].strip())


async def _cursor(client, project):
    response = await client.get(
        f"/api/projects/{project['project_id']}/activity",
        params={"branch": project["branch"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["nextCursor"]


def _stream(client, project, after):
    return client.stream(
        "GET",
        f"/api/projects/{project['project_id']}/events",
        params={"branch": project["branch"], "after": after},
    )


@pytest.mark.skip(reason="SSE requires a real streaming server; covered by a07 live evidence")
@pytest.mark.asyncio
async def test_a07_stream_ready_activity_reconnect_and_expired(env):
    owner, _, project = await _owner_and_project(env, "A07 SSE")
    cursor = await _cursor(owner, project)
    revision = await _revision(env, project["project_id"], project["branch"])
    async with _stream(owner, project, cursor) as stream:
        assert stream.status_code == 200
        lines = stream.aiter_lines()
        _, ready = await _next_event(lines, "ready")
        assert ready["cursor"] == cursor
        assert ready["readRef"]["readKind"] == "workspace"
        first = await owner.post(
            f"/api/projects/{project['project_id']}/actors",
            params={"branch": project["branch"]},
            json={"name": "首条活动"},
            headers={"X-Model-Revision": str(revision)},
        )
        assert first.status_code == 200, first.text
        _, activity = await _next_event(lines, "activity")
        assert activity["eventType"] == "requirement.actor.create"
        first_cursor = activity["cursor"]
    revision = int(first.headers["x-model-revision"])
    second = await owner.post(
        f"/api/projects/{project['project_id']}/actors",
        params={"branch": project["branch"]},
        json={"name": "重连活动"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert second.status_code == 200, second.text
    async with _stream(owner, project, first_cursor) as stream:
        lines = stream.aiter_lines()
        await _next_event(lines, "ready")
        _, activity = await _next_event(lines, "activity")
        assert any(ref.get("table") == "actors" for ref in activity["resourceRefs"])
    async with _stream(owner, project, f"workspace:{project['branch']}:999999") as stream:
        _, notice = await _next_event(stream.aiter_lines(), "cursor_expired")
        assert notice["reloadRequired"] is True


@pytest.mark.skip(reason="SSE requires a real streaming server; covered by a07 live evidence")
@pytest.mark.asyncio
async def test_a07_stream_revoked_after_membership_removal(env):
    owner, _, project = await _owner_and_project(env, "A07 SSE revoke")
    member, _ = await _member(
        owner, project["project_id"], env, "a07-revoked@example.test", "viewer"
    )
    cursor = await _cursor(member, project)
    async with _stream(member, project, cursor) as stream:
        lines = stream.aiter_lines()
        await _next_event(lines, "ready")
        members = await owner.get(f"/api/projects/{project['project_id']}/members")
        member_id = next(
            row["id"] for row in members.json() if row["email"] == "a07-revoked@example.test"
        )
        removed = await owner.delete(
            f"/api/projects/{project['project_id']}/members/{member_id}"
        )
        assert removed.status_code in (200, 204), removed.text
        _, notice = await _next_event(lines, "revoked")
        assert notice["reason"] == "forbidden"


@pytest.mark.asyncio
async def test_a07_failed_write_does_not_advance_activity(env):
    owner, _, project = await _owner_and_project(env, "A07 rollback")
    cursor = await _cursor(owner, project)
    revision = await _revision(env, project["project_id"], project["branch"])
    failed = await owner.post(
        f"/api/projects/{project['project_id']}/actors",
        params={"branch": project["branch"]},
        json={"name": "回滚对象"},
        headers={"X-Model-Revision": str(revision + 100)},
    )
    assert failed.status_code == 409, failed.text
    assert await _cursor(owner, project) == cursor
    detail = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"branch": project["branch"]},
    )
    assert detail.status_code == 200
    assert detail.json()["activityCursor"] == cursor
    projection = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"branch": project["branch"], "scope": "summary"},
    )
    assert projection.status_code == 200, projection.text
    assert projection.json()["schemaVersion"] == "a07.shared-projection.v1"
    assert projection.json()["activityCursor"] == cursor
    assert projection.json()["readRef"]["read_kind"] == "workspace"
    summary = projection.json()
    assert summary["covered"] == ["project", "counts"]
    assert summary["complete"] is True and summary["nextCursor"] is None
    assert set(summary["data"]) == {"projectId", "projectName", "counts"}
    actor_page = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={
            "branch": project["branch"],
            "scope": "actors",
            "limit": 1,
        },
    )
    assert actor_page.status_code == 200, actor_page.text
    assert actor_page.json()["covered"] == ["actors"]
    assert "actors" in actor_page.json()["data"]
    assert actor_page.json()["complete"] is True
    objects_page = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"branch": project["branch"], "scope": "objects"},
    )
    assert objects_page.status_code == 200, objects_page.text
    assert objects_page.json()["complete"] is True
    assert "features" in objects_page.json()["covered"]
    for bad_ref, expected in (
        ("commit:missing", 404),
        ("branch:missing", 404),
        ("workspace:missing", 404),
        ("invalid:missing", 400),
        ("", 400),
    ):
        bad_projection = await owner.get(
            f"/api/projects/{project['project_id']}/projection",
            params={"branch": project["branch"], "ref": bad_ref},
        )
        assert bad_projection.status_code == expected, (
            bad_ref,
            bad_projection.text,
        )


@pytest.mark.asyncio
async def test_a07_job_ref_projection_and_restart_terminal(env):
    owner, _, project = await _owner_and_project(env, "A07 jobs")
    from backend.application.job_recovery import recover_interrupted_jobs

    async with env.factory() as session:
        prototype = PrototypePreviewModel(
            project_id=1,
            status="generating",
            source="test",
            html="",
            javascript="",
            css="",
            pages=[],
            input_snapshot={
                "_branch_ref": project["branch"],
                "_model_revision": 5,
                "_knowledge_refs": [
                    {
                        "documentId": "doc-1",
                        "fileName": "spec.md",
                        "sha256": "c" * 64,
                        "status": "ready",
                    }
                ],
            },
        )
        perception = PerceptionJobModel(
            project_id=1,
            stage="what",
            perception_kind="ACTOR",
            target_type="project",
            target_id="",
            context_hash="a" * 64,
            input_basis_json={
                "_read_ref": {
                    "kind": "workspace",
                    "read_kind": "workspace",
                    "branch_ref": project["branch"],
                    "model_revision": 4,
                },
                "_model_revision": 4,
                "_knowledge_refs": [
                    {
                        "documentId": "perception-doc",
                        "fileName": "p.md",
                        "sha256": "d" * 64,
                        "status": "ready",
                    }
                ],
                "inputHash": "a" * 64,
            },
            status="running",
            error_message="",
        )
        shadow = PreviewShadowDraftModel(
            project_id=1,
            draft_id="a07-shadow",
            status="generating",
            source="test",
            base_snapshot_hash="b" * 64,
            shadow_snapshot_hash=None,
            base_snapshot_json={},
            shadow_snapshot_json={},
            patch_json={},
            prototype_preview_json={},
        )
        session.add_all([prototype, perception, shadow])
        await session.commit()
        prototype_id = prototype.id
    listed = await owner.get(f"/api/projects/{project['project_id']}/jobs")
    assert listed.status_code == 200, listed.text
    assert {job["kind"] for job in listed.json()["jobs"]} >= {
        "prototype", "perception", "shadow"
    }
    job = await owner.get(
        f"/api/projects/{project['project_id']}/jobs/prototype:{prototype_id}"
    )
    assert job.status_code == 200, job.text
    body = job.json()
    assert body["jobRef"] == f"prototype:{prototype_id}"
    assert body["status"] == "running"
    assert body["inputBasis"]["readRef"]["read_kind"] == "workspace"
    assert body["inputBasis"]["modelRevision"] == 5
    assert body["inputBasis"]["knowledgeRefs"][0]["documentId"] == "doc-1"
    assert body["inputBasis"]["knowledgeRefs"][0]["sha256"] == "c" * 64
    assert body["inputBasis"]["inputHash"]
    assert body["currentValidity"]["capturedModelRevision"] == 5
    assert body["currentValidity"]["knowledgeValid"] is False
    perception_job = await owner.get(
        f"/api/projects/{project['project_id']}/jobs/perception:{perception.id}"
    )
    assert perception_job.status_code == 200, perception_job.text
    perception_basis = perception_job.json()["inputBasis"]
    assert perception_basis["modelRevision"] == 4
    assert perception_basis["knowledgeRefs"][0]["documentId"] == "perception-doc"
    assert perception_basis["readRef"]["read_kind"] == "workspace"
    assert (await owner.get(
        f"/api/projects/{project['project_id']}/jobs/prototype:999999"
    )).status_code == 404
    assert (await owner.get(
        f"/api/projects/{project['project_id']}/jobs/unknown:1"
    )).status_code == 400
    recovered = await recover_interrupted_jobs(env.factory)
    assert recovered["prototype"] >= 1
    after = await owner.get(
        f"/api/projects/{project['project_id']}/jobs/prototype:{prototype_id}"
    )
    assert after.json()["status"] == "failed"
    assert after.json()["error"] == "interrupted_after_restart"
    latest = await owner.get(
        f"/api/projects/{project['project_id']}/prototype-preview/latest",
        params={"branch": project["branch"]},
    )
    assert latest.status_code == 200, latest.text
    assert latest.json()["status"] == "failed"
    assert latest.json()["jobRef"] == f"prototype:{prototype_id}"


@pytest.mark.asyncio
async def test_a07_inline_semantic_compare_is_pure(env):
    owner = env.make_client()
    from backend.tests.confirmation.test_workflows import register
    from backend.database.model import ProjectModel

    await register(owner, "a07-inline@example.test")
    async with env.factory() as session:
        before = await session.scalar(select(func.count()).select_from(ProjectModel))
    response = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "actors": [
                    {"logical_uuid": "actor-1", "name": "A"}
                ]
            },
            "right": {
                "actors": [
                    {"logical_uuid": "actor-1", "name": "B"}
                ]
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["capability_id"] == "semantic_compare"
    assert body["result"]["changed"] == ["actors"]
    assert body["result"]["equal"] is False
    assert body["result"]["equal"] is False
    empty = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {}, "right": {}},
    )
    assert empty.status_code == 200, empty.text
    assert empty.json()["result"]["equal"] is True
    missing_side = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {}},
    )
    assert missing_side.status_code == 422, missing_side.text
    invalid = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {"actors": "not-a-list"}, "right": {"actors": []}},
    )
    assert invalid.status_code == 422, invalid.text
    missing_uuid = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {"actors": [{"name": "missing uuid"}]},
            "right": {"actors": []},
        },
    )
    assert missing_uuid.status_code == 422, missing_uuid.text
    unknown_shape = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {"unexpected": [1]}, "right": {"actors": []}},
    )
    assert unknown_shape.status_code == 422, unknown_shape.text
    bad_nested = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "flows": [
                    {
                        "logical_uuid": "flow-1",
                        "steps": "not-an-array",
                    }
                ]
            },
            "right": {},
        },
    )
    assert bad_nested.status_code == 422, bad_nested.text
    blank_uuid = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {"actors": [{"logical_uuid": "   "}]},
            "right": {},
        },
    )
    assert blank_uuid.status_code == 422, blank_uuid.text
    bad_top_ac = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "scenarios": [
                    {
                        "logical_uuid": "scenario-top",
                        "acceptance_criteria": "not-an-array",
                    }
                ]
            },
            "right": {},
        },
    )
    assert bad_top_ac.status_code == 422, bad_top_ac.text
    cross_flow = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "flows": [
                    {
                        "logical_uuid": "flow-a",
                        "steps": [{"logical_uuid": "step-a"}],
                        "transitions": [
                            {
                                "logical_uuid": "transition-a",
                                "source_step_logical_uuid": "step-b",
                                "target_step_logical_uuid": "step-a",
                            }
                        ],
                    },
                    {
                        "logical_uuid": "flow-b",
                        "steps": [{"logical_uuid": "step-b"}],
                    },
                ]
            },
            "right": {},
        },
    )
    assert cross_flow.status_code == 422, cross_flow.text
    duplicate_uuid = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "actors": [
                    {"logical_uuid": "actor-dup", "name": "A"},
                    {"logical_uuid": "actor-dup", "name": "B"},
                ]
            },
            "right": {},
        },
    )
    assert duplicate_uuid.status_code == 422, duplicate_uuid.text
    bad_rule_link = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "domain_rules": [{"logical_uuid": "rule-1", "title": "R"}],
                "rule_links": [
                    {
                        "logical_uuid": "link-1",
                        "rule_logical_uuid": "missing-rule",
                        "target_logical_uuid": "missing-target",
                    }
                ],
            },
            "right": {},
        },
    )
    assert bad_rule_link.status_code == 422, bad_rule_link.text
    bad_step_ref = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "flows": [
                    {
                        "logical_uuid": "flow-ref",
                        "steps": [
                            {
                                "logical_uuid": "step-ref",
                                "input_business_object_logical_uuids": ["missing-bo"],
                            }
                        ],
                    }
                ]
            },
            "right": {},
        },
    )
    assert bad_step_ref.status_code == 422, bad_step_ref.text
    bad_reference = await owner.post(
        "/api/capabilities/semantic-compare",
        json={
            "left": {
                "actors": [],
                "scenarios": [
                    {
                        "logical_uuid": "scenario-1",
                        "feature_logical_uuid": "missing-feature",
                        "actor_logical_uuid": "missing-actor",
                    }
                ],
            },
            "right": {},
        },
    )
    assert bad_reference.status_code == 422, bad_reference.text
    empty_export = await owner.post("/api/capabilities/export/json", json={})
    assert empty_export.status_code == 422, empty_export.text
    async with env.factory() as session:
        after = await session.scalar(select(func.count()).select_from(ProjectModel))
    assert after == before


@pytest.mark.asyncio
async def test_a07_paused_model_job_survives_requestor_revocation(env):
    import asyncio
    from backend.api.modules.preview_convergence.application.prototype_generation import (
        PrototypeGenerationService,
    )
    from backend.tests.collaboration.test_acceptance import _call_branch
    from backend.database.model import ProjectModel

    owner, _, project = await _owner_and_project(env, "A07 paused model")
    branch = project["branch"]
    actor = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "生成角色"}
    )
    assert actor.status_code == 200, actor.text
    actor_id = actor.json()["actor_id"]
    feature = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/features",
        {"name": "生成功能", "description": "", "parent_id": None},
    )
    assert feature.status_code == 200, feature.text
    feature_id = feature.json()["feature_id"]
    scenario = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/scenarios",
        {
            "feature_id": feature_id,
            "actor_id": actor_id,
            "name": "生成场景",
            "content": "Given 输入 When 生成 Then 完成",
        },
    )
    assert scenario.status_code == 200, scenario.text
    scenario_id = scenario.json()["scenario_id"]
    criterion = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        f"/scenarios/{scenario_id}/acceptance_criteria",
        {"content": "生成完成"},
    )
    assert criterion.status_code == 200, criterion.text
    async with env.factory() as session:
        db_project_id = await session.scalar(
            select(ProjectModel.id).where(
                ProjectModel.public_id == project["project_id"]
            )
        )
    started = asyncio.Event()
    release = asyncio.Event()

    class PausedGenerator:
        async def generate_pages(self, targets):
            started.set()
            await release.wait()
            return [
                {
                    "page_id": "paused-page",
                    "role_id": actor_id,
                    "role_name": "生成角色",
                    "feature_id": feature_id,
                    "feature_name": "生成功能",
                    "html": "<html></html>",
                    "javascript": "",
                    "css": "",
                    "source": "paused-test",
                    "status": "ready",
                }
            ]

        def preview_source(self):
            return "paused-test"

    service = PrototypeGenerationService(session_factory=env.factory)
    service._page_generator = PausedGenerator()
    editor, editor_id = await _member(
        owner,
        project["project_id"],
        env,
        "a07-paused-editor@example.test",
        "editor",
    )
    response = await service.start_generation(
        project_id=db_project_id,
        branch_ref=branch,
        force_regenerate=True,
        requested_by_user_id=editor_id,
    )
    await asyncio.wait_for(started.wait(), 5)
    members = await owner.get(f"/api/projects/{project['project_id']}/members")
    member_id = next(
        row["memberId"]
        for row in members.json()
        if row["email"] == "a07-paused-editor@example.test"
    )
    removed = await owner.delete(
        f"/api/projects/{project['project_id']}/members/{member_id}"
    )
    assert removed.status_code in (200, 204), removed.text
    release.set()
    for _ in range(50):
        job = await owner.get(
            f"/api/projects/{project['project_id']}/jobs/{response.job_ref}"
        )
        if job.json()["status"] in {"succeeded", "failed"}:
            break
        await asyncio.sleep(0.1)
    assert job.status_code == 200, job.text
    print("paused model terminal", job.json()["status"], flush=True)
    assert job.json()["status"] == "failed"
    assert job.json()["error"] == "requestor_revoked"
    latest = await owner.get(
        f"/api/projects/{project['project_id']}/prototype-preview/latest",
        params={"branch": branch},
    )
    assert latest.status_code == 200, latest.text
    assert latest.json()["status"] == "failed"
    assert latest.json()["errorMessage"] == "requestor_revoked"


@pytest.mark.asyncio
async def test_a07_projection_cursor_is_bound_to_read_snapshot(env):
    from backend.tests.collaboration.test_acceptance import _call_branch, _revision

    owner, _, project = await _owner_and_project(env, "A07 projection page")
    for index in (1, 2):
        created = await _call_branch(
            owner, env, project, project["branch"], "POST", "/actors",
            {"name": f"分页角色{index}"},
        )
        assert created.status_code == 200, created.text
    first = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"branch": project["branch"], "scope": "actors", "limit": 1},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert len(body["data"]["actors"]) == 1
    assert body["complete"] is False and body["nextCursor"]
    second = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={
            "branch": project["branch"],
            "scope": "actors",
            "limit": 1,
            "cursor": body["nextCursor"],
        },
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["data"]["actors"]) == 1
    revision = await _revision(env, project["project_id"], project["branch"])
    changed = await owner.post(
        f"/api/projects/{project['project_id']}/actors",
        params={"branch": project["branch"]},
        json={"name": "分页后新角色"},
        headers={"X-Model-Revision": str(revision)},
    )
    assert changed.status_code == 200, changed.text
    stale = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={
            "branch": project["branch"],
            "scope": "actors",
            "limit": 1,
            "cursor": body["nextCursor"],
        },
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"] == "projection_cursor_stale"
    relations = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"branch": project["branch"], "scope": "relations"},
    )
    assert relations.status_code == 200, relations.text
    assert "relations" in relations.json()["data"]


@pytest.mark.asyncio
async def test_a07_projection_assembles_nonempty_workspace_and_commit(env):
    from backend.tests.collaboration.test_acceptance import (
        _branch_detail,
        _call_branch,
        _commit,
        _revision,
    )

    owner, _, project = await _owner_and_project(env, "A07 projection domain")
    branch = project["branch"]
    actor = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "投影角色"}
    )
    assert actor.status_code == 200, actor.text
    actor_id = actor.json()["actor_id"]
    feature = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/features",
        {"name": "投影功能", "description": "", "parent_id": None},
    )
    assert feature.status_code == 200, feature.text
    feature_id = feature.json()["feature_id"]
    scenario = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/scenarios",
        {
            "feature_id": feature_id,
            "actor_id": actor_id,
            "name": "投影场景",
            "content": "Given 数据 When 查询 Then 结果",
        },
    )
    assert scenario.status_code == 200, scenario.text
    criterion = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        f"/scenarios/{scenario.json()['scenario_id']}/acceptance_criteria",
        {"content": "结果可读"},
    )
    assert criterion.status_code == 200, criterion.text
    business_object = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/business_objects",
        {"name": "投影对象", "description": ""},
    )
    assert business_object.status_code == 200, business_object.text
    rule = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        "/rules",
        {"title": "投影规则", "statement": "必须可追溯"},
    )
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]
    detail_now = await owner.get(
        f"/api/projects/{project['project_id']}",
        params={"branch": branch},
    )
    feature_uuid = next(
        item["logicalUuid"]
        for item in detail_now.json()["features"]
        if item["featureId"] == feature_id
    )
    assert feature_uuid
    link = await _call_branch(
        owner,
        env,
        project,
        branch,
        "POST",
        f"/rules/{rule_id}/links",
        {
            "target_kind": "feature",
            "target_logical_uuid": feature_uuid,
            "link_purpose": "applies_to",
        },
    )
    assert link.status_code == 201, link.text
    committed = await _commit(owner, env, project, branch, "projection domain")
    assert committed.status_code == 201, committed.text
    commit_ref = f"commit:{committed.json()['public_id']}"

    for ref in (None, commit_ref):
        params = {"branch": branch} if ref is None else {"ref": ref}
        objects = await owner.get(
            f"/api/projects/{project['project_id']}/projection",
            params={**params, "scope": "objects"},
        )
        assert objects.status_code == 200, objects.text
        assert objects.json()["data"]["features"], objects.text
        assert objects.json()["data"]["businessObjects"], objects.text
        scenarios = await owner.get(
            f"/api/projects/{project['project_id']}/projection",
            params={**params, "scope": "scenarios"},
        )
        assert scenarios.status_code == 200, scenarios.text
        assert scenarios.json()["data"]["scenarios"], scenarios.text
        relations = await owner.get(
            f"/api/projects/{project['project_id']}/projection",
            params={**params, "scope": "relations"},
        )
        assert relations.status_code == 200, relations.text
        assert relations.json()["data"]["relations"], relations.text
        assert any(
            relation["kind"] == "rule_link"
            for relation in relations.json()["data"]["relations"]
        )
        rule_links = await owner.get(
            f"/api/projects/{project['project_id']}/projection",
            params={**params, "scope": "rule_links"},
        )
        assert rule_links.status_code == 200, rule_links.text
        assert rule_links.json()["data"]["ruleLinks"], rule_links.text
        print("projection domain", ref or "workspace", flush=True)


@pytest.mark.asyncio
async def test_a07_projection_cursor_binds_workspace_branch_head_and_commit(env):
    from backend.tests.collaboration.test_acceptance import _call_branch, _commit

    owner, _, project = await _owner_and_project(env, "A07 projection refs")
    branch = project["branch"]
    for name in ("引用角色一", "引用角色二"):
        created = await _call_branch(
            owner, env, project, branch, "POST", "/actors", {"name": name}
        )
        assert created.status_code == 200, created.text
    first_commit = await _commit(owner, env, project, branch, "refs one")
    assert first_commit.status_code == 201, first_commit.text
    first_id = first_commit.json()["public_id"]

    branch_page = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"ref": f"branch:{branch}", "scope": "actors", "limit": 1},
    )
    assert branch_page.status_code == 200, branch_page.text
    branch_cursor = branch_page.json()["nextCursor"]
    assert branch_cursor
    second = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"ref": f"branch:{branch}", "scope": "actors", "limit": 1, "cursor": branch_cursor},
    )
    assert second.status_code == 200, second.text

    commit_page = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"ref": f"commit:{first_id}", "scope": "actors", "limit": 1},
    )
    assert commit_page.status_code == 200, commit_page.text
    commit_cursor = commit_page.json()["nextCursor"]
    assert commit_cursor

    later = await _call_branch(
        owner, env, project, branch, "POST", "/actors", {"name": "引用角色三"}
    )
    assert later.status_code == 200, later.text
    second_commit = await _commit(owner, env, project, branch, "refs two")
    assert second_commit.status_code == 201, second_commit.text

    branch_stale = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"ref": f"branch:{branch}", "scope": "actors", "limit": 1, "cursor": branch_cursor},
    )
    assert branch_stale.status_code == 409, branch_stale.text
    commit_stable = await owner.get(
        f"/api/projects/{project['project_id']}/projection",
        params={"ref": f"commit:{first_id}", "scope": "actors", "limit": 1, "cursor": commit_cursor},
    )
    assert commit_stable.status_code == 200, commit_stable.text
    assert len(commit_stable.json()["data"]["actors"]) == 1


@pytest.mark.asyncio
async def test_a07_inline_validation_table_rejects_typed_refs(env):
    owner, _, _ = await _owner_and_project(env, "A07 inline typed refs")

    valid = {
        "actors": [{"logical_uuid": "actor-1", "name": "A"}],
        "features": [{"logical_uuid": "feature-1", "name": "F"}],
        "domain_rules": [{"logical_uuid": "rule-1", "title": "R"}],
        "rule_links": [
            {
                "logical_uuid": "link-1",
                "rule_logical_uuid": "rule-1",
                "target_kind": "feature",
                "target_logical_uuid": "feature-1",
            }
        ],
        "scopes": [
            {
                "logical_uuid": "scope-1",
                "feature_logical_uuid": "feature-1",
            }
        ],
    }
    valid_response = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {}, "right": valid},
    )
    assert valid_response.status_code == 200, valid_response.text
    empty = await owner.post(
        "/api/capabilities/semantic-compare",
        json={"left": {}, "right": {}},
    )
    assert empty.status_code == 200, empty.text

    cases = [
        (
            "scenario actor object",
            {
                "scenarios": [
                    {
                        "logical_uuid": "scenario-1",
                        "actor_logical_uuid": {},
                    }
                ]
            },
            "scenarios[0].actor_logical_uuid",
        ),
        (
            "rule object",
            {
                "domain_rules": [{"logical_uuid": "rule-1"}],
                "rule_links": [
                    {
                        "logical_uuid": "link-1",
                        "rule_logical_uuid": {},
                        "target_kind": "feature",
                        "target_logical_uuid": "feature-1",
                    }
                ],
            },
            "rule_links[0].rule_logical_uuid",
        ),
        (
            "step input integer",
            {
                "flows": [
                    {
                        "logical_uuid": "flow-1",
                        "steps": [
                            {
                                "logical_uuid": "step-1",
                                "input_business_object_logical_uuids": 7,
                            }
                        ],
                    }
                ]
            },
            "flows[0].steps[0].input_business_object_logical_uuids",
        ),
        (
            "rule target kind mismatch",
            {
                "actors": [{"logical_uuid": "actor-1"}],
                "domain_rules": [{"logical_uuid": "rule-1"}],
                "rule_links": [
                    {
                        "logical_uuid": "link-1",
                        "rule_logical_uuid": "rule-1",
                        "target_kind": "feature",
                        "target_logical_uuid": "actor-1",
                    }
                ],
            },
            "rule_links[0].target_logical_uuid",
        ),
        (
            "rule target_kind object",
            {
                "domain_rules": [{"logical_uuid": "rule-1"}],
                "rule_links": [
                    {
                        "logical_uuid": "link-1",
                        "rule_logical_uuid": "rule-1",
                        "target_kind": {},
                        "target_logical_uuid": "feature-1",
                    }
                ],
            },
            "rule_links[0].target_kind",
        ),
        (
            "rule target_kind array",
            {
                "domain_rules": [{"logical_uuid": "rule-1"}],
                "rule_links": [
                    {
                        "logical_uuid": "link-1",
                        "rule_logical_uuid": "rule-1",
                        "target_kind": [],
                        "target_logical_uuid": "feature-1",
                    }
                ],
            },
            "rule_links[0].target_kind",
        ),
        (
            "duplicate transition identity",
            {
                "flows": [
                    {
                        "logical_uuid": "flow-1",
                        "steps": [
                            {"logical_uuid": "step-1"},
                            {"logical_uuid": "step-2"},
                        ],
                        "transitions": [
                            {
                                "logical_uuid": "transition-1",
                                "source_step_logical_uuid": "step-1",
                                "target_step_logical_uuid": "step-2",
                            },
                            {
                                "logical_uuid": "transition-1",
                                "source_step_logical_uuid": "step-2",
                                "target_step_logical_uuid": "step-1",
                            },
                        ],
                    }
                ]
            },
            "flows[0].transitions[1].logical_uuid",
        ),
        (
            "scope missing feature",
            {
                "features": [],
                "scopes": [
                    {
                        "logical_uuid": "scope-1",
                        "feature_logical_uuid": "missing",
                    }
                ],
            },
            "scopes[0].feature_logical_uuid",
        ),
    ]
    for side in ("left", "right"):
        for label, state, path in cases:
            payload = {"left": {}, "right": {}}
            payload[side] = state
            response = await owner.post(
                "/api/capabilities/semantic-compare",
                json=payload,
            )
            assert response.status_code == 422, (side, label, response.text)
            detail = response.json()["detail"]
            assert isinstance(detail, dict), (side, label, detail)
            assert detail["side"] == side, (side, label, detail)
            assert detail["path"] == path, (side, label, detail)
