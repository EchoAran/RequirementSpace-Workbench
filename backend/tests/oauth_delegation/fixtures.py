"""A08 匿名测试夹具：覆盖业务角色、审核策略、分支、任务、候选与失效连接。

夹具只通过正式 HTTP 入口创建数据，不复制私有 ORM 写入；返回的标识与邮箱均为
``*.a08.test`` 下的匿名值。令牌只在运行时返回给调用方，不写入文档或插件包。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select, update

from backend.database.model import (
    OAuthConnectionModel,
    OAuthTokenModel,
    UserModel,
    beijing_now,
)
from backend.tests.project_lifecycle.helpers import add_member, register
from backend.tests.generation_and_candidates.helpers import provision_workspace
from backend.tests.confirmation.test_workflows import _revision
from backend.tests.oauth_delegation.helpers import REDIRECT_URI, issue_token, register_oauth_client

PASSWORD = "password123"
BROWSE_SCOPES = ["projects:read", "requirements:read", "versions:read"]


@dataclass
class AnonymousFixtures:
    zero_project_user: str
    project_owner_managed: str
    project_independent_review: str
    owner: str
    editor: str
    reviewer: str
    viewer: str
    editor_branch: str
    reviewer_branch: str
    confirmed_actor_id: int
    unconfirmed_actor_id: int
    confirmation_task_id: int
    candidate_choice_id: int
    expired_access_token: str
    revoked_access_token: str
    connection_ids: dict[str, str] = field(default_factory=dict)


async def _client_for(env, email: str):
    client = env.make_client()
    await register(client, email)
    return client


async def seed_anonymous_fixtures(env) -> AnonymousFixtures:
    owner = await _client_for(env, "owner.a08.test")
    editor = await _client_for(env, "editor.a08.test")
    await _client_for(env, "reviewer.a08.test")
    viewer = await _client_for(env, "viewer.a08.test")
    zero = await _client_for(env, "zero.a08.test")

    owner_managed = await provision_workspace(owner, name="A08 owner managed")
    project_id = owner_managed["project_id"]
    branch = owner_managed["branch"]
    await add_member(owner, project_id, "editor.a08.test", "editor")
    await add_member(owner, project_id, "reviewer.a08.test", "reviewer")
    await add_member(owner, project_id, "viewer.a08.test", "viewer")

    editor_id = None
    async with env.factory() as session:
        owner_id = await session.scalar(
            select(UserModel.id).where(UserModel.email == "owner.a08.test")
        )
        editor_id = await session.scalar(
            select(UserModel.id).where(UserModel.email == "editor.a08.test")
        )
        reviewer_id = await session.scalar(
            select(UserModel.id).where(UserModel.email == "reviewer.a08.test")
        )
    transferred = await owner.patch(
        f"/api/projects/{project_id}/branches/{branch}/responsible",
        json={"responsible_user_id": editor_id},
    )
    assert transferred.status_code == 200, transferred.text

    owner_branches = await owner.get(f"/api/projects/{project_id}/branches")
    main_branch = next(
        item["public_id"] for item in owner_branches.json() if item["name"] == "main"
    )
    reviewer_branch = await owner.post(
        f"/api/projects/{project_id}/branches",
        json={"name": "a08-reviewer-branch", "source_branch_public_id": main_branch},
    )
    assert reviewer_branch.status_code == 201, reviewer_branch.text
    reviewer_branch_id = reviewer_branch.json()["public_id"]
    assigned = await owner.patch(
        f"/api/projects/{project_id}/branches/{reviewer_branch_id}/responsible",
        json={"responsible_user_id": owner_id},
    )
    assert assigned.status_code == 200, assigned.text

    revision = await _revision(env, project_id, branch)
    confirmed_actor = await owner.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "已确认参与者", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed_actor.status_code == 200, confirmed_actor.text
    confirmed_actor_id = confirmed_actor.json()["actor_id"]

    revision = await _revision(env, project_id, branch)
    unconfirmed_actor = await owner.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch},
        json={"name": "待确认参与者", "description": ""},
        headers={"X-Model-Revision": str(revision)},
    )
    assert unconfirmed_actor.status_code == 200, unconfirmed_actor.text
    unconfirmed_actor_id = unconfirmed_actor.json()["actor_id"]

    revision = await _revision(env, project_id, branch)
    confirmed = await owner.patch(
        f"/api/projects/{project_id}/node-status",
        params={"branch": branch},
        json={
            "node_kind": "actor",
            "node_id": confirmed_actor_id,
            "confirmation_status": "confirmed",
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert confirmed.status_code == 200, confirmed.text

    task = await owner.post(
        f"/api/projects/{project_id}/tasks/confirm-node",
        json={
            "node_kind": "actor",
            "node_id": unconfirmed_actor_id,
            "assigned_to_user_id": reviewer_id,
        },
    )
    assert task.status_code == 200, task.text
    confirmation_task_id = task.json()["id"]

    revision = await _revision(env, project_id, branch)
    candidate = await owner.post(
        f"/api/projects/{project_id}/choice_groups/operations",
        params={"branch": branch},
        json={
            "title": "A08 候选",
            "rationale": "匿名夹具",
            "baseRevision": revision,
            "operations": [
                {
                    "op": "create",
                    "kind": "actor",
                    "fields": {"name": "候选参与者", "description": ""},
                }
            ],
        },
        headers={"X-Model-Revision": str(revision)},
    )
    assert candidate.status_code == 200, candidate.text
    candidate_choice_id = candidate.json()["choices"][0]["id"]

    independent = await provision_workspace(owner, name="A08 independent review")
    independent_policy = await owner.put(
        f"/api/projects/{independent['project_id']}/merge-policy",
        json={"policy": "independent_review", "expected_policy_revision": 1},
    )
    assert independent_policy.status_code == 200, independent_policy.text
    assert independent_policy.json()["policy"] == "independent_review"

    editor_client = await register_oauth_client(
        owner, name="A08 editor connection", redirect_uri=REDIRECT_URI
    )
    editor_token = await issue_token(
        editor,
        scopes=BROWSE_SCOPES,
        project_access_mode="selected",
        project_ids=[project_id],
        client=editor_client,
    )

    expired_client = await register_oauth_client(
        owner, name="A08 expired connection", redirect_uri=REDIRECT_URI
    )
    expired_token = await issue_token(
        viewer, scopes=["projects:read"], client=expired_client
    )
    past = beijing_now() - timedelta(hours=1)
    # 用数据库主键一次性把该连接的访问/刷新令牌置为过期。
    async with env.factory() as session:
        connection = await session.scalar(
            select(OAuthConnectionModel).where(
                OAuthConnectionModel.public_id == expired_token["connectionId"]
            )
        )
        assert connection is not None
        await session.execute(
            update(OAuthTokenModel)
            .where(OAuthTokenModel.connection_id == connection.id)
            .values(access_expires_at=past, refresh_expires_at=past)
        )
        await session.commit()

    revoked_client = await register_oauth_client(
        owner, name="A08 revoked connection", redirect_uri=REDIRECT_URI
    )
    revoked_token = await issue_token(
        viewer, scopes=["projects:read"], client=revoked_client
    )
    revoked = await viewer.delete(
        f"/api/oauth/connections/{revoked_token['connectionId']}"
    )
    assert revoked.status_code == 200, revoked.text

    zero_projects = await zero.get("/api/projects")
    assert zero_projects.status_code == 200
    assert zero_projects.json() == []

    return AnonymousFixtures(
        zero_project_user="zero.a08.test",
        project_owner_managed=project_id,
        project_independent_review=independent["project_id"],
        owner="owner.a08.test",
        editor="editor.a08.test",
        reviewer="reviewer.a08.test",
        viewer="viewer.a08.test",
        editor_branch=branch,
        reviewer_branch=reviewer_branch_id,
        confirmed_actor_id=confirmed_actor_id,
        unconfirmed_actor_id=unconfirmed_actor_id,
        confirmation_task_id=confirmation_task_id,
        candidate_choice_id=candidate_choice_id,
        expired_access_token=expired_token["access_token"],
        revoked_access_token=revoked_token["access_token"],
        connection_ids={
            "editor": editor_token["connectionId"],
            "expired": expired_token["connectionId"],
            "revoked": revoked_token["connectionId"],
        },
    )
