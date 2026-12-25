"""B01 §18: ordinary commit, branch rename and member writes cross-entry contracts."""

from __future__ import annotations

import uuid

import pytest

from backend.tests.project_lifecycle.helpers import provision
from backend.tests.mcp.test_cross_entry_receipts import (
    _base_project,
    _branch,
    _branch_detail,
    _commit,
    _http,
    _revision,
    _snapshot,
    _validate_http,
)
from backend.tests.mcp.test_operation_protocol import (
    STRATEGY_PAYLOAD,
    _mcp_call,
    _register_user,
    _tokens,
)


async def _context(mcp_env, label: str) -> dict:
    owner, owner_id, _owner_email = await _register_user(
        mcp_env, f"r6-owner-{label}"
    )
    admin, admin_id, admin_email = await _register_user(
        mcp_env, f"r6-admin-{label}"
    )
    api, context = await _tokens(admin, ["projects:manage", "versions:write", "requirements:write", "collaboration:write", "diagnostics:write", "generation:invoke", "project.create"])
    return {
        "owner": owner,
        "owner_id": owner_id,
        "admin": admin,
        "admin_id": admin_id,
        "admin_email": admin_email,
        "admin_api": api,
        "admin_context": context,
    }


async def _commit_setup(mcp_env, ctx, label: str) -> dict:
    base = await _base_project(mcp_env, ctx, f"R6 commit {label}")
    detail = await _branch_detail(ctx["owner"], base["project_id"], base["editable"])
    revision = await _revision(ctx["owner"], base["project_id"], base["editable"])
    return {
        **base,
        "head": detail["head_commit_public_id"],
        "revision": revision,
    }


async def _commit_http(
    mcp_env,
    ctx,
    base: dict,
    *,
    key: str,
    message: str,
    head: str | None = None,
    revision: int | None = None,
    body_revision: bool = True,
    header_revision: bool = True,
    idempotency: bool = True,
):
    revision = base["revision"] if revision is None else revision
    head = base["head"] if head is None else head
    body = {
        "message": message,
        "expected_head_commit_public_id": head,
    }
    if body_revision:
        body["expected_model_revision"] = revision
    headers = {}
    if header_revision:
        headers["X-Model-Revision"] = str(revision)
    if idempotency:
        headers["Idempotency-Key"] = key
    return await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{base['project_id']}/commits?branch={base['editable']}",
        json_body=body,
        headers=headers,
    )


async def _commit_mcp(
    ctx,
    base: dict,
    *,
    key: str,
    message: str,
    head: str | None = None,
    revision: int | None = None,
    expect_error: bool = False,
):
    return await _mcp_call(
        "create_commit",
        {
            "project_ref": base["project_id"],
            "branch_ref": base["editable"],
            "message": message,
            "expected_head_commit_public_id": base["head"] if head is None else head,
            "expected_model_revision": base["revision"] if revision is None else revision,
            "idempotency_key": key,
        },
        ctx["admin_context"],
        expect_error=expect_error,
    )


@pytest.mark.asyncio
async def test_b01_commit_create_revision_forms_replay_and_conflicts(mcp_env):
    ctx = await _context(mcp_env, "commit-forms")
    key = f"r6-commit-body-{uuid.uuid4().hex}"
    base = await _commit_setup(mcp_env, ctx, "body only")
    before = await _snapshot(mcp_env, base["project_id"])
    first = await _commit_http(
        mcp_env, ctx, base, key=key, message="body revision commit",
        body_revision=True, header_revision=False,
    )
    assert first.status_code == 201, first.text
    body = _validate_http("version.commit.create", first)
    after_first = await _snapshot(mcp_env, base["project_id"])
    assert after_first["commits"] == before["commits"] + 1
    assert after_first["audits"] == before["audits"] + 1
    assert after_first["activities"] == before["activities"] + 1
    assert after_first["receipts"] == before["receipts"] + 1

    replay_mcp = await _commit_mcp(
        ctx, base, key=key, message="body revision commit"
    )
    assert replay_mcp.get("replayed") is True
    assert replay_mcp["commit"]["public_id"] == body["public_id"]
    assert replay_mcp["read_ref"]["public_id"] == body["public_id"]
    assert await _snapshot(mcp_env, base["project_id"]) == after_first

    # The exact same business input through the header form restores the receipt.
    replay_header = await _commit_http(
        mcp_env, ctx, base, key=key, message="body revision commit",
        body_revision=False, header_revision=True,
    )
    assert replay_header.status_code == 201, replay_header.text
    assert _validate_http("version.commit.create", replay_header) == body
    assert await _snapshot(mcp_env, base["project_id"]) == after_first

    for label, overrides in (
        ("message", {"message": "changed message"}),
        ("head", {"head": "00000000-0000-0000-0000-000000000000"}),
        ("revision", {"revision": base["revision"] + 1}),
    ):
        kwargs = {"message": "body revision commit", **overrides}
        conflict = await _commit_http(
            mcp_env, ctx, base, key=key, **kwargs
        )
        assert conflict.status_code == 409, (label, conflict.text)
        assert await _snapshot(mcp_env, base["project_id"]) == after_first
    conflict_mcp = await _commit_mcp(
        ctx, base, key=key, message="changed message", expect_error=True
    )
    assert conflict_mcp["ok"] is False
    assert conflict_mcp["error"]["status"] == 409
    assert await _snapshot(mcp_env, base["project_id"]) == after_first

    # A new commit advances HEAD. The original key still replays its old receipt;
    # a new key with the old HEAD or model revision is rejected.
    second_key = f"r6-commit-second-{uuid.uuid4().hex}"
    second = await _commit_http(
        mcp_env, ctx, base, key=second_key, message="second commit",
        head=body["public_id"],
    )
    assert second.status_code == 201, second.text
    after_second = await _snapshot(mcp_env, base["project_id"])
    assert after_second["commits"] == after_first["commits"] + 1
    replay_old_head = await _commit_http(
        mcp_env, ctx, base, key=key, message="body revision commit",
        body_revision=True, header_revision=False,
    )
    assert replay_old_head.status_code == 201, replay_old_head.text
    assert _validate_http("version.commit.create", replay_old_head) == body
    assert await _snapshot(mcp_env, base["project_id"]) == after_second
    stale_key = f"r6-commit-stale-{uuid.uuid4().hex}"
    stale = await _commit_http(
        mcp_env, ctx, base, key=stale_key, message="stale head",
        body_revision=True, header_revision=True,
    )
    assert stale.status_code == 409, stale.text
    after_stale = await _snapshot(mcp_env, base["project_id"])
    # The pre-existing head-conflict failure audit is the only new side effect.
    assert after_stale["commits"] == after_second["commits"]
    assert after_stale["activities"] == after_second["activities"]
    assert after_stale["receipts"] == after_second["receipts"]
    assert after_stale["audits"] == after_second["audits"] + 1

    # Header-only and body+header forms on fresh fixtures.
    for label, body_revision, header_revision in (
        ("header only", False, True),
        ("both same", True, True),
    ):
        fresh = await _commit_setup(mcp_env, ctx, label)
        key2 = f"r6-commit-{label.replace(' ', '-')}-{uuid.uuid4().hex}"
        first2 = await _commit_http(
            mcp_env, ctx, fresh, key=key2, message=f"{label} commit",
            body_revision=body_revision, header_revision=header_revision,
        )
        assert first2.status_code == 201, (label, first2.text)
        body2 = _validate_http("version.commit.create", first2)
        after2 = await _snapshot(mcp_env, fresh["project_id"])
        replay2 = await _commit_mcp(ctx, fresh, key=key2, message=f"{label} commit")
        assert replay2.get("replayed") is True, (label, replay2)
        assert replay2["commit"]["public_id"] == body2["public_id"]
        assert await _snapshot(mcp_env, fresh["project_id"]) == after2

    # Conflicting body/header revision is rejected before any write or receipt.
    fresh = await _commit_setup(mcp_env, ctx, "conflict")
    before_conflict = await _snapshot(mcp_env, fresh["project_id"])
    conflict_key = f"r6-commit-conflict-{uuid.uuid4().hex}"
    # Use a genuinely different header value on the same request.
    conflict = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{fresh['project_id']}/commits?branch={fresh['editable']}",
        json_body={
            "message": "conflicting revisions",
            "expected_head_commit_public_id": fresh["head"],
            "expected_model_revision": fresh["revision"],
        },
        headers={
            "X-Model-Revision": str(fresh["revision"] + 1),
            "Idempotency-Key": conflict_key,
        },
    )
    assert conflict.status_code == 400, conflict.text
    assert conflict.json()["detail"]["code"] == "expected_model_revision_conflict"
    assert await _snapshot(mcp_env, fresh["project_id"]) == before_conflict

    # MCP first then HTTP header-only replay: same revision/head restores 201.
    fresh = await _commit_setup(mcp_env, ctx, "mcp first")
    key3 = f"r6-commit-mcp-first-{uuid.uuid4().hex}"
    mcp_first = await _commit_mcp(ctx, fresh, key=key3, message="mcp first commit")
    assert mcp_first["ok"] is True and not mcp_first.get("replayed")
    after_mcp = await _snapshot(mcp_env, fresh["project_id"])
    http_replay = await _commit_http(
        mcp_env, ctx, fresh, key=key3, message="mcp first commit",
        body_revision=False, header_revision=True,
    )
    assert http_replay.status_code == 201, http_replay.text
    http_body = _validate_http("version.commit.create", http_replay)
    assert mcp_first["commit"]["public_id"] == http_body["public_id"]
    assert await _snapshot(mcp_env, fresh["project_id"]) == after_mcp
    mcp_replay = await _commit_mcp(ctx, fresh, key=key3, message="mcp first commit")
    assert mcp_replay.get("replayed") is True
    assert {k: v for k, v in mcp_replay.items() if k in {"commit", "read_ref"}} == {
        k: v for k, v in mcp_first.items() if k in {"commit", "read_ref"}
    }

    # Downgrade then removal re-check current authorization before old receipt replay.
    fresh = await _commit_setup(mcp_env, ctx, "downgrade")
    key4 = f"r6-commit-downgrade-{uuid.uuid4().hex}"
    owner_first = await _commit_http(
        mcp_env, ctx, fresh, key=key4, message="downgrade commit",
        body_revision=True, header_revision=True,
    )
    assert owner_first.status_code == 201, owner_first.text
    downgraded = await ctx["owner"].patch(
        f"/api/projects/{fresh['project_id']}/members/{fresh['member_id']}",
        json={"role": "viewer", "status": "active"},
    )
    assert downgraded.status_code == 200, downgraded.text
    after_down = await _snapshot(mcp_env, fresh["project_id"])
    denied = await _commit_http(
        mcp_env, ctx, fresh, key=key4, message="downgrade commit",
        body_revision=True, header_revision=True,
    )
    assert denied.status_code == 403, denied.text
    denied_mcp = await _commit_mcp(
        ctx, fresh, key=key4, message="downgrade commit", expect_error=True
    )
    assert denied_mcp["error"]["status"] == 403
    assert await _snapshot(mcp_env, fresh["project_id"]) == after_down
    removed = await ctx["owner"].delete(
        f"/api/projects/{fresh['project_id']}/members/{fresh['member_id']}"
    )
    assert removed.status_code in {200, 204}, removed.text
    after_removed = await _snapshot(mcp_env, fresh["project_id"])
    removed_mcp = await _commit_mcp(
        ctx, fresh, key=key4, message="downgrade commit", expect_error=True
    )
    assert removed_mcp["error"]["status"] in {403, 404}
    assert await _snapshot(mcp_env, fresh["project_id"]) == after_removed


@pytest.mark.asyncio
async def test_b01_branch_rename_and_member_writes_cross_entry(mcp_env):
    ctx = await _context(mcp_env, "rename-members")

    # Branch rename.
    base = await _base_project(mcp_env, ctx, "R6 branch rename")
    branch = await _branch(
        ctx["owner"], base["project_id"], f"r6-rename-{uuid.uuid4().hex[:8]}",
        base["editable"],
    )
    key = f"r6-rename-{uuid.uuid4().hex}"
    before = await _snapshot(mcp_env, base["project_id"])
    rename = await _http(
        mcp_env, ctx, "PATCH", f"/api/projects/{base['project_id']}/branches/{branch}",
        json_body={"name": "r6-renamed", "description": "renamed branch"},
        headers={"Idempotency-Key": key},
    )
    assert rename.status_code == 200, rename.text
    body = _validate_http("branch.rename", rename)
    after_first = await _snapshot(mcp_env, base["project_id"])
    assert after_first["audits"] == before["audits"] + 1
    assert after_first["activities"] == before["activities"] + 1
    assert after_first["receipts"] == before["receipts"] + 1
    replay_mcp = await _mcp_call(
        "rename_branch",
        {
            "project_ref": base["project_id"],
            "branch_ref": branch,
            "name": "r6-renamed",
            "description": "renamed branch",
            "idempotency_key": key,
        },
        ctx["admin_context"],
    )
    assert replay_mcp.get("replayed") is True
    assert replay_mcp["branch_ref"] == body["public_id"]
    assert replay_mcp["branch"]["name"] == body["name"]
    assert await _snapshot(mcp_env, base["project_id"]) == after_first
    conflict_http = await _http(
        mcp_env, ctx, "PATCH", f"/api/projects/{base['project_id']}/branches/{branch}",
        json_body={"name": "r6-other", "description": "renamed branch"},
        headers={"Idempotency-Key": key},
    )
    assert conflict_http.status_code == 409, conflict_http.text
    conflict_mcp = await _mcp_call(
        "rename_branch",
        {
            "project_ref": base["project_id"],
            "branch_ref": branch,
            "name": "r6-other",
            "description": "renamed branch",
            "idempotency_key": key,
        },
        ctx["admin_context"],
        expect_error=True,
    )
    assert conflict_mcp["error"]["status"] == 409
    assert await _snapshot(mcp_env, base["project_id"]) == after_first

    # MCP first rename then HTTP replay uses the same BranchDetailResponse body.
    base2 = await _base_project(mcp_env, ctx, "R6 branch rename mcp first")
    branch2 = await _branch(
        ctx["owner"], base2["project_id"], f"r6-rename2-{uuid.uuid4().hex[:8]}",
        base2["editable"],
    )
    key2 = f"r6-rename2-{uuid.uuid4().hex}"
    mcp_first = await _mcp_call(
        "rename_branch",
        {
            "project_ref": base2["project_id"],
            "branch_ref": branch2,
            "name": "r6-renamed2",
            "description": "renamed branch 2",
            "idempotency_key": key2,
        },
        ctx["admin_context"],
    )
    assert mcp_first["ok"] is True and not mcp_first.get("replayed")
    after_mcp = await _snapshot(mcp_env, base2["project_id"])
    http_replay = await _http(
        mcp_env, ctx, "PATCH", f"/api/projects/{base2['project_id']}/branches/{branch2}",
        json_body={"name": "r6-renamed2", "description": "renamed branch 2"},
        headers={"Idempotency-Key": key2},
    )
    assert http_replay.status_code == 200, http_replay.text
    replay_body = _validate_http("branch.rename", http_replay)
    assert replay_body["public_id"] == mcp_first["branch_ref"]
    assert await _snapshot(mcp_env, base2["project_id"]) == after_mcp

    # Member add: HTTP first then MCP replay.
    target, target_id, target_email = await _register_user(mcp_env, "r6-member-add")
    base3 = await _base_project(mcp_env, ctx, "R6 member add")
    key3 = f"r6-member-add-{uuid.uuid4().hex}"
    before3 = await _snapshot(mcp_env, base3["project_id"])
    added = await _http(
        mcp_env, ctx, "POST", f"/api/projects/{base3['project_id']}/members",
        json_body={"email": target_email, "role": "viewer"},
        headers={"Idempotency-Key": key3},
    )
    assert added.status_code == 200, added.text
    member_body = _validate_http("member.add", added)
    after_add = await _snapshot(mcp_env, base3["project_id"])
    assert after_add["audits"] == before3["audits"] + 1
    assert after_add["activities"] == before3["activities"] + 1
    assert after_add["receipts"] == before3["receipts"] + 1
    add_replay = await _mcp_call(
        "add_project_member",
        {
            "project_ref": base3["project_id"],
            "email": target_email,
            "role": "viewer",
            "idempotency_key": key3,
        },
        ctx["admin_context"],
    )
    assert add_replay.get("replayed") is True
    assert add_replay["member"]["memberId"] == member_body["memberId"]
    assert await _snapshot(mcp_env, base3["project_id"]) == after_add
    add_conflict = await _http(
        mcp_env, ctx, "POST", f"/api/projects/{base3['project_id']}/members",
        json_body={"email": target_email, "role": "editor"},
        headers={"Idempotency-Key": key3},
    )
    assert add_conflict.status_code == 409, add_conflict.text
    assert await _snapshot(mcp_env, base3["project_id"]) == after_add

    # Member update: HTTP first then MCP replay.
    owner2, _owner2_id, _owner2_email = await _register_user(mcp_env, "r6-member-update-owner")
    admin2, admin2_id, admin2_email = await _register_user(mcp_env, "r6-member-update-admin")
    target2, target2_id, target2_email = await _register_user(mcp_env, "r6-member-update-target")
    base4 = await _base_project(
        mcp_env,
        {
            **ctx,
            "owner": owner2,
            "admin": admin2,
            "admin_id": admin2_id,
            "admin_email": admin2_email,
            "admin_api": (await _tokens(admin2, ["projects:manage", "versions:write"]))[0],
            "admin_context": (await _tokens(admin2, ["projects:manage", "versions:write"]))[1],
        },
        "R6 member update",
    )
    # Add a separate admin token context consistent with this project.
    admin2_api, admin2_context = await _tokens(admin2, ["projects:manage", "versions:write"])
    added_target = await owner2.post(
        f"/api/projects/{base4['project_id']}/members",
        json={"email": target2_email, "role": "viewer"},
    )
    assert added_target.status_code == 200, added_target.text
    target_member_id = added_target.json()["memberId"]
    key4 = f"r6-member-update-{uuid.uuid4().hex}"
    before4 = await _snapshot(mcp_env, base4["project_id"])
    updated = await _http(
        mcp_env,
        ctx={"owner": owner2, "admin_api": admin2_api},
        method="PATCH",
        path=f"/api/projects/{base4['project_id']}/members/{target_member_id}",
        json_body={"role": "editor", "status": "active"},
        headers={"Idempotency-Key": key4},
    )
    assert updated.status_code == 200, updated.text
    updated_body = _validate_http("member.update", updated)
    after_update = await _snapshot(mcp_env, base4["project_id"])
    assert after_update["audits"] == before4["audits"] + 1
    assert after_update["activities"] == before4["activities"] + 1
    assert after_update["receipts"] == before4["receipts"] + 1
    update_replay = await _mcp_call(
        "update_project_member",
        {
            "project_ref": base4["project_id"],
            "member_id": target_member_id,
            "role": "editor",
            "status": "active",
            "idempotency_key": key4,
        },
        admin2_context,
    )
    assert update_replay.get("replayed") is True
    assert update_replay["member"]["memberId"] == updated_body["memberId"]
    assert await _snapshot(mcp_env, base4["project_id"]) == after_update
    update_conflict = await _mcp_call(
        "update_project_member",
        {
            "project_ref": base4["project_id"],
            "member_id": target_member_id,
            "role": "viewer",
            "status": "active",
            "idempotency_key": key4,
        },
        admin2_context,
        expect_error=True,
    )
    assert update_conflict["error"]["status"] == 409
    assert await _snapshot(mcp_env, base4["project_id"]) == after_update

    # MCP first member add then HTTP replay.
    base5 = await _base_project(mcp_env, ctx, "R6 member mcp first")
    target3, _target3_id, target3_email = await _register_user(mcp_env, "r6-member-mcp-first")
    key5 = f"r6-member-mcp-first-{uuid.uuid4().hex}"
    mcp_add = await _mcp_call(
        "add_project_member",
        {
            "project_ref": base5["project_id"],
            "email": target3_email,
            "role": "viewer",
            "idempotency_key": key5,
        },
        ctx["admin_context"],
    )
    assert mcp_add["ok"] is True and not mcp_add.get("replayed")
    after_mcp_add = await _snapshot(mcp_env, base5["project_id"])
    http_add_replay = await _http(
        mcp_env, ctx, "POST", f"/api/projects/{base5['project_id']}/members",
        json_body={"email": target3_email, "role": "viewer"},
        headers={"Idempotency-Key": key5},
    )
    assert http_add_replay.status_code == 200, http_add_replay.text
    http_add_body = _validate_http("member.add", http_add_replay)
    assert mcp_add["member"]["memberId"] == http_add_body["memberId"]
    assert await _snapshot(mcp_env, base5["project_id"]) == after_mcp_add


@pytest.mark.asyncio
async def test_b01_branch_transfer_delete_and_revert_cross_entry(mcp_env):
    ctx = await _context(mcp_env, "version-analog")

    # Branch transfer shares the service audit and the BranchDetailResponse.
    base = await _base_project(mcp_env, ctx, "R6 branch transfer")
    branch = await _branch(
        ctx["owner"], base["project_id"], f"r6-transfer-{uuid.uuid4().hex[:8]}",
        base["editable"],
    )
    key = f"r6-transfer-{uuid.uuid4().hex}"
    before = await _snapshot(mcp_env, base["project_id"])
    transferred = await _http(
        mcp_env, ctx, "PATCH",
        f"/api/projects/{base['project_id']}/branches/{branch}/responsible",
        json_body={"responsible_user_id": ctx["admin_id"]},
        headers={"Idempotency-Key": key},
    )
    assert transferred.status_code == 200, transferred.text
    body = _validate_http("branch.responsible.transfer", transferred)
    after_first = await _snapshot(mcp_env, base["project_id"])
    assert after_first["audits"] == before["audits"] + 1
    assert after_first["activities"] == before["activities"] + 1
    assert after_first["receipts"] == before["receipts"] + 1
    replay_mcp = await _mcp_call(
        "transfer_branch_responsibility",
        {
            "project_ref": base["project_id"],
            "branch_ref": branch,
            "responsible_user_id": ctx["admin_id"],
            "idempotency_key": key,
        },
        ctx["admin_context"],
    )
    assert replay_mcp.get("replayed") is True
    assert replay_mcp["branch_ref"] == body["public_id"]
    assert await _snapshot(mcp_env, base["project_id"]) == after_first
    conflict = await _mcp_call(
        "transfer_branch_responsibility",
        {
            "project_ref": base["project_id"],
            "branch_ref": branch,
            "responsible_user_id": ctx["owner_id"],
            "idempotency_key": key,
        },
        ctx["admin_context"],
        expect_error=True,
    )
    assert conflict["error"]["status"] == 409

    # Branch delete records the same delete_branch audit on both entries.
    base2 = await _base_project(mcp_env, ctx, "R6 branch delete")
    branch2 = await _branch(
        ctx["owner"], base2["project_id"], f"r6-delete-{uuid.uuid4().hex[:8]}",
        base2["editable"],
    )
    key2 = f"r6-delete-{uuid.uuid4().hex}"
    before2 = await _snapshot(mcp_env, base2["project_id"])
    deleted = await _http(
        mcp_env, ctx, "DELETE",
        f"/api/projects/{base2['project_id']}/branches/{branch2}",
        headers={"Idempotency-Key": key2},
    )
    assert deleted.status_code == 200, deleted.text
    after_delete = await _snapshot(mcp_env, base2["project_id"])
    assert after_delete["audits"] == before2["audits"] + 1
    assert after_delete["activities"] == before2["activities"] + 1
    assert after_delete["receipts"] == before2["receipts"] + 1
    replay_delete = await _mcp_call(
        "delete_branch",
        {
            "project_ref": base2["project_id"],
            "branch_ref": branch2,
            "idempotency_key": key2,
        },
        ctx["admin_context"],
    )
    assert replay_delete.get("replayed") is True
    assert await _snapshot(mcp_env, base2["project_id"]) == after_delete

    # Commit revert uses the shared audit and CommitDetailResponse 201.
    base3 = await _base_project(mcp_env, ctx, "R6 commit revert")
    detail = await _branch_detail(ctx["owner"], base3["project_id"], base3["editable"])
    initial_head = detail["head_commit_public_id"]
    revision = await _revision(ctx["owner"], base3["project_id"], base3["editable"])
    created = await _commit_http(
        mcp_env,
        ctx,
        {**base3, "head": initial_head, "revision": revision},
        key=f"r6-revert-setup-{uuid.uuid4().hex}",
        message="revert setup commit",
        body_revision=True,
        header_revision=True,
    )
    assert created.status_code == 201, created.text
    key3 = f"r6-revert-{uuid.uuid4().hex}"
    before3 = await _snapshot(mcp_env, base3["project_id"])
    reverted = await _http(
        mcp_env, ctx, "POST",
        f"/api/projects/{base3['project_id']}/commits/{initial_head}/revert?branch={base3['editable']}",
        json_body={"message": "revert this"},
        headers={
            "Idempotency-Key": key3,
            "X-Model-Revision": str(revision),
        },
    )
    assert reverted.status_code == 201, reverted.text
    revert_body = _validate_http("version.commit.revert", reverted)
    after_revert = await _snapshot(mcp_env, base3["project_id"])
    assert after_revert["commits"] == before3["commits"] + 1
    assert after_revert["audits"] == before3["audits"] + 1
    assert after_revert["activities"] == before3["activities"] + 1
    assert after_revert["receipts"] == before3["receipts"] + 1
    replay_revert = await _mcp_call(
        "revert_commit",
        {
            "project_ref": base3["project_id"],
            "branch_ref": base3["editable"],
            "commit_ref": initial_head,
            "message": "revert this",
            "expected_model_revision": revision,
            "idempotency_key": key3,
        },
        ctx["admin_context"],
    )
    assert replay_revert.get("replayed") is True
    assert replay_revert["commit"]["public_id"] == revert_body["public_id"]
    assert await _snapshot(mcp_env, base3["project_id"]) == after_revert


def _without_replay(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "replayed"}


@pytest.mark.asyncio
async def test_b01_other_shared_actions_keep_stable_mcp_replay_shapes(mcp_env):
    ctx = await _context(mcp_env, "stable-shapes")
    base = await _base_project(mcp_env, ctx, "R6 stable shapes")
    project_id = base["project_id"]
    revision = await _revision(ctx["owner"], project_id, base["editable"])

    config_key = f"r6-config-{uuid.uuid4().hex}"
    config_first = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "en-US",
            "idempotency_key": config_key,
        },
        ctx["admin_context"],
    )
    config_replay = await _mcp_call(
        "update_project_configuration",
        {
            "project_ref": project_id,
            "content_locale": "en-US",
            "idempotency_key": config_key,
        },
        ctx["admin_context"],
    )
    assert config_replay.get("replayed") is True
    assert _without_replay(config_first) == _without_replay(config_replay)

    strategy_key = f"r6-strategy-{uuid.uuid4().hex}"
    strategy_first = await _mcp_call(
        "update_generation_strategies",
        {
            "project_ref": project_id,
            "payload": STRATEGY_PAYLOAD,
            "idempotency_key": strategy_key,
        },
        ctx["admin_context"],
    )
    strategy_replay = await _mcp_call(
        "update_generation_strategies",
        {
            "project_ref": project_id,
            "payload": STRATEGY_PAYLOAD,
            "idempotency_key": strategy_key,
        },
        ctx["admin_context"],
    )
    assert strategy_replay.get("replayed") is True
    assert _without_replay(strategy_first) == _without_replay(strategy_replay)

    knowledge_key = f"r6-knowledge-{uuid.uuid4().hex}"
    knowledge_first = await _mcp_call(
        "update_project_knowledge_config",
        {
            "project_ref": project_id,
            "enabled": False,
            "idempotency_key": knowledge_key,
        },
        ctx["admin_context"],
    )
    knowledge_replay = await _mcp_call(
        "update_project_knowledge_config",
        {
            "project_ref": project_id,
            "enabled": False,
            "idempotency_key": knowledge_key,
        },
        ctx["admin_context"],
    )
    assert knowledge_replay.get("replayed") is True
    assert _without_replay(knowledge_first) == _without_replay(knowledge_replay)

    reset_key = f"r6-reset-{uuid.uuid4().hex}"
    reset_first = await _mcp_call(
        "delete_generation_strategies",
        {"project_ref": project_id, "idempotency_key": reset_key},
        ctx["admin_context"],
    )
    reset_replay = await _mcp_call(
        "delete_generation_strategies",
        {"project_ref": project_id, "idempotency_key": reset_key},
        ctx["admin_context"],
    )
    assert reset_replay.get("replayed") is True
    assert _without_replay(reset_first) == _without_replay(reset_replay)

    apply_key = f"r6-apply-shapes-{uuid.uuid4().hex}"
    operations = [
        {
            "op": "create",
            "kind": "actor",
            "client_ref": "stable-actor",
            "fields": {"name": "Stable Actor", "description": ""},
        }
    ]
    apply_first = await _mcp_call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": base["editable"],
            "operations": operations,
            "expected_model_revision": revision,
            "idempotency_key": apply_key,
        },
        ctx["admin_context"],
    )
    apply_replay = await _mcp_call(
        "apply_changes",
        {
            "project_ref": project_id,
            "branch_ref": base["editable"],
            "operations": operations,
            "expected_model_revision": revision,
            "idempotency_key": apply_key,
        },
        ctx["admin_context"],
    )
    assert apply_replay.get("replayed") is True
    assert _without_replay(apply_first) == _without_replay(apply_replay)


@pytest.mark.asyncio
async def test_b01_candidate_submit_and_accept_normalized_cross_entry(mcp_env):
    ctx = await _context(mcp_env, "candidate")
    base = await _base_project(mcp_env, ctx, "R6 candidate normalize")
    project_id = base["project_id"]
    revision = await _revision(ctx["owner"], project_id, base["editable"])
    operations = [
        {
            "op": "create",
            "kind": "feature",
            "client_ref": "r6-candidate-feature",
            "fields": {"name": "Candidate Feature", "description": ""},
        }
    ]
    submit_body = {
        "title": "R6 candidate submit",
        "rationale": "coverage",
        "operations": operations,
        "baseRevision": revision,
    }
    key = f"r6-candidate-submit-{uuid.uuid4().hex}"
    before = await _snapshot(mcp_env, project_id)
    submitted = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{project_id}/choice_groups/operations?branch={base['editable']}",
        json_body=submit_body,
        headers={"Idempotency-Key": key},
    )
    assert submitted.status_code == 200, submitted.text
    group_body = _validate_http("choice.operations.submit", submitted)
    after_first = await _snapshot(mcp_env, project_id)
    replay = await _mcp_call(
        "submit_candidate_operations",
        {
            "project_ref": project_id,
            "branch_ref": base["editable"],
            "title": "R6 candidate submit",
            "rationale": "coverage",
            "operations": operations,
            "base_revision": revision,
            "source": None,
            "assertions": [],
            "generation_type": None,
            "source_type": None,
            "source_id": None,
            "origin_endpoint": None,
            "idempotency_key": key,
        },
        ctx["admin_context"],
    )
    assert replay.get("replayed") is True, replay
    assert replay["id"] == group_body["id"]
    assert await _snapshot(mcp_env, project_id) == after_first

    choice_id = group_body["choices"][0]["id"]
    accept_key = f"r6-candidate-accept-{uuid.uuid4().hex}"
    accepted = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{project_id}/choices/{choice_id}/accept?branch={base['editable']}",
        json_body={},
        headers={
            "Idempotency-Key": accept_key,
            "X-Model-Revision": str(revision),
        },
    )
    assert accepted.status_code == 200, accepted.text
    accepted_body = _validate_http("choice.accept", accepted)
    after_accept = await _snapshot(mcp_env, project_id)
    accept_replay = await _mcp_call(
        "accept_candidate",
        {
            "project_ref": project_id,
            "branch_ref": base["editable"],
            "choice_id": choice_id,
            "expected_model_revision": revision,
            "force": False,
            "idempotency_key": accept_key,
        },
        ctx["admin_context"],
    )
    assert accept_replay.get("replayed") is True, accept_replay
    assert accept_replay["choiceId"] == accepted_body["choiceId"]
    assert await _snapshot(mcp_env, project_id) == after_accept

    # MCP first candidate submission then HTTP camelCase replay.
    base2 = await _base_project(mcp_env, ctx, "R6 candidate mcp first")
    revision2 = await _revision(ctx["owner"], base2["project_id"], base2["editable"])
    key2 = f"r6-candidate-mcp-first-{uuid.uuid4().hex}"
    mcp_first = await _mcp_call(
        "submit_candidate_operations",
        {
            "project_ref": base2["project_id"],
            "branch_ref": base2["editable"],
            "title": "R6 candidate mcp first",
            "rationale": "coverage",
            "operations": operations,
            "base_revision": revision2,
            "idempotency_key": key2,
        },
        ctx["admin_context"],
    )
    assert mcp_first["ok"] is True and not mcp_first.get("replayed")
    after_mcp = await _snapshot(mcp_env, base2["project_id"])
    http_replay = await _http(
        mcp_env,
        ctx,
        "POST",
        f"/api/projects/{base2['project_id']}/choice_groups/operations?branch={base2['editable']}",
        json_body={
            "title": "R6 candidate mcp first",
            "rationale": "coverage",
            "operations": operations,
            "baseRevision": revision2,
        },
        headers={"Idempotency-Key": key2},
    )
    assert http_replay.status_code == 200, http_replay.text
    replay_group = _validate_http("choice.operations.submit", http_replay)
    assert replay_group["id"] == mcp_first["id"]
    assert await _snapshot(mcp_env, base2["project_id"]) == after_mcp
    assert before["receipts"] + 1 <= after_first["receipts"]


@pytest.mark.asyncio
async def test_b01_commit_replay_rechecks_branch_writability(mcp_env):
    ctx = await _context(mcp_env, "commit-writable")
    base = await _commit_setup(mcp_env, ctx, "branch writable")
    editor, editor_id, editor_email = await _register_user(mcp_env, "r6-branch-editor")
    added = await ctx["owner"].post(
        f"/api/projects/{base['project_id']}/members",
        json={"email": editor_email, "role": "editor"},
    )
    assert added.status_code == 200, added.text
    transferred = await ctx["owner"].patch(
        f"/api/projects/{base['project_id']}/branches/{base['editable']}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert transferred.status_code == 200, transferred.text
    editor_api, editor_context = await _tokens(
        editor, ["versions:write", "projects:read"]
    )
    key = f"r6-commit-writable-{uuid.uuid4().hex}"
    client = mcp_env.make_client()
    body = {
        "message": "editor commit",
        "expected_head_commit_public_id": base["head"],
        "expected_model_revision": base["revision"],
    }
    headers = {
        **editor_api["headers"],
        "Idempotency-Key": key,
        "X-Model-Revision": str(base["revision"]),
    }
    first = await client.post(
        f"/api/projects/{base['project_id']}/commits?branch={base['editable']}",
        json=body,
        headers=headers,
    )
    assert first.status_code == 201, first.text
    after_first = await _snapshot(mcp_env, base["project_id"])

    # Responsibility moves away from the editor; the editor remains an editor
    # but the branch is no longer writable by them.
    moved = await ctx["owner"].patch(
        f"/api/projects/{base['project_id']}/branches/{base['editable']}/responsible",
        json={"responsible_user_id": ctx["owner_id"]},
    )
    assert moved.status_code == 200, moved.text
    after_moved = await _snapshot(mcp_env, base["project_id"])
    assert after_moved["commits"] == after_first["commits"]
    denied = await client.post(
        f"/api/projects/{base['project_id']}/commits?branch={base['editable']}",
        json=body,
        headers=headers,
    )
    assert denied.status_code == 403, denied.text
    denied_mcp = await _mcp_call(
        "create_commit",
        {
            "project_ref": base["project_id"],
            "branch_ref": base["editable"],
            "message": "editor commit",
            "expected_head_commit_public_id": base["head"],
            "expected_model_revision": base["revision"],
            "idempotency_key": key,
        },
        editor_context,
        expect_error=True,
    )
    assert denied_mcp["error"]["status"] == 403
    assert await _snapshot(mcp_env, base["project_id"]) == after_moved
