"""共同业务动作合同。

每个可幂等调用的业务动作在这里单处定义：动作码、业务载荷字段、真实资源范围与当前
权限解析。HTTP 适配层只负责从请求里取出这些字段，非 HTTP 调用方直接传入业务载荷与
资源标识；两者得到相同的资源范围、载荷和摘要，不会因为传输包装不同而分裂命名空间。

资源身份使用不变标识：项目 `public_id`、分支 `public_id`、成员/候选等主键。分支名只是
输入别名，改名不会改变动作的资源范围。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import (
    load_principal,
    require_project_role,
    resolve_branch_access,
)
from backend.application.capabilities import (
    CHOICE_ACCEPT,
    CHOICE_DISCARD,
    CHOICE_GROUP_GENERATE,
    CHOICE_REJECT,
    NODE_STATUS_BATCH_UPDATE,
    NODE_STATUS_UPDATE,
    PROJECT_MEMBER_ADD,
    PROJECT_MEMBER_REMOVE,
    PROJECT_MEMBER_UPDATE,
)
from backend.application.errors import ApplicationError
from backend.application.operations import WRITE_BASIS_INITIALIZATION, WRITE_BASIS_USER

READ_ONLY_DETAIL = "Branch is read-only or protected for current user"

# 需求模型 CRUD、版本与项目生命周期动作码。稳定动作码是幂等命名空间的一部分，
# 改名或复用会让既有回执失效，因此与入口路由名解耦。
BRANCH_CREATE = "branch.create"
BRANCH_RENAME = "branch.rename"
BRANCH_DELETE = "branch.delete"
PROJECT_UPDATE = "project.update"
PROJECT_DELETE = "project.delete"
COMMIT_CREATE = "version.commit.create"
COMMIT_REVERT = "version.commit.revert"
MERGE_REQUEST_CREATE = "version.merge_request.create"


@dataclass(frozen=True)
class ActionTarget:
    """一次业务动作的真实目标：不变资源身份 + 规范化业务载荷。"""

    project_public_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    branch_public_id: str | None = None
    branch_ref: str | None = None
    workspace_id: int | None = None
    project_db_id: int | None = None
    resources: tuple[tuple[str, str], ...] = ()

    @property
    def resource_scope(self) -> str:
        parts = [f"project={self.project_public_id}"]
        if self.branch_public_id is not None:
            parts.append(f"branch={self.branch_public_id}")
        for key, value in self.resources:
            parts.append(f"{key}={value}")
        return ";".join(parts)


Resolver = Callable[
    [AsyncSession, int, Mapping[str, Any]],
    Awaitable[ActionTarget],
]


@dataclass(frozen=True)
class BusinessAction:
    operation_id: str
    payload_body_keys: tuple[str, ...]
    payload_query_keys: tuple[str, ...]
    resource_keys: tuple[str, ...]
    resolve: Resolver
    # 用户写入必须携带前置修订；初始化/系统写入由动作本身显式声明依据。
    write_basis: str = WRITE_BASIS_USER

    def business_payload(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        body = inputs.get("body") or {}
        query = inputs.get("query") or {}
        payload: dict[str, Any] = {}
        if isinstance(body, Mapping):
            if self.payload_body_keys == ("*",):
                payload.update(body)
            else:
                for key in self.payload_body_keys:
                    if key in body:
                        payload[key] = body[key]
        for key in self.payload_query_keys:
            if key in query:
                payload[key] = query[key]
        return payload


def _normalize(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _target(
    project,
    branch=None,
    *,
    payload: Mapping[str, Any] | None = None,
    resources: Mapping[str, Any] | None = None,
    identity: str | None = None,
) -> ActionTarget:
    return ActionTarget(
        project_public_id=project.public_id,
        project_db_id=project.id,
        payload=dict(payload or {}),
        branch_public_id=(
            branch.branch.public_id if branch is not None else identity
        ),
        branch_ref=branch.branch.name if branch is not None else None,
        workspace_id=branch.workspace.id if branch is not None and branch.workspace else None,
        resources=tuple(
            sorted((key, _normalize(value)) for key, value in (resources or {}).items())
        ),
    )


def _branch_ref(inputs: Mapping[str, Any], *, body_supported: bool = False) -> str | None:
    """按动作声明的输入来源解析真实目标。

    只有明确把 ``branch_ref`` 纳入命令合同的动作用正文取值；被 DTO 忽略的额外字段
    不得改变授权、版本目标或资源定位。其余动作只认 query 的 ``branch``/``branch_ref``。
    """
    value = None
    if body_supported:
        body = inputs.get("body")
        if isinstance(body, Mapping):
            value = body.get("branch_ref")
    if value is None:
        query = inputs.get("query") or {}
        value = query.get("branch") or query.get("branch_ref")
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _project_ref(inputs: Mapping[str, Any], body_key: str = "project_id") -> str:
    path = inputs.get("path") or {}
    project = path.get("project_id")
    if project is None:
        body = inputs.get("body") or {}
        project = body.get(body_key) if isinstance(body, Mapping) else None
    if project is None:
        raise ApplicationError("project_required", 400, detail="project_required")
    return str(project)


async def _resolve_branch_action(
    session: AsyncSession,
    actor_user_id: int,
    inputs: Mapping[str, Any],
    *,
    payload: Mapping[str, Any],
    resources: Mapping[str, Any] | None,
    roles: list[str],
    require_write: bool,
    body_branch_ref: bool = False,
) -> ActionTarget:
    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, roles)
    branch = await resolve_branch_access(
        session,
        access.project.id,
        _branch_ref(inputs, body_supported=body_branch_ref),
        actor_user_id,
        require_write=require_write,
        read_only_detail=READ_ONLY_DETAIL,
    )
    return _target(access.project, branch, payload=payload, resources=resources)


async def _resolve_project_action(
    session: AsyncSession,
    actor_user_id: int,
    inputs: Mapping[str, Any],
    *,
    payload: Mapping[str, Any],
    resources: Mapping[str, Any] | None,
    roles: list[str],
) -> ActionTarget:
    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, roles)
    return _target(access.project, payload=payload, resources=resources)


def _resource(inputs: Mapping[str, Any], key: str) -> dict[str, Any]:
    path = inputs.get("path") or {}
    if key not in path:
        raise ApplicationError("invalid_operation_target", 400, detail=f"missing {key}")
    return {key: path[key]}


def _payload(inputs: Mapping[str, Any]) -> dict[str, Any]:
    payload = inputs.get("payload")
    return dict(payload) if isinstance(payload, Mapping) else {}


async def _resolve_node_status(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


async def _resolve_node_status_batch(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


async def _resolve_member_add(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload=payload, resources=None, roles=["admin"]
    )


async def _resolve_member_update(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_project_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=_resource(inputs, "member_id"),
        roles=["admin"],
    )


async def _resolve_member_remove(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "member_id"),
        roles=["admin"],
    )


async def _resolve_choice_accept(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=_resource(inputs, "choice_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_reject(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "choice_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_discard(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload={},
        resources=_resource(inputs, "group_id"),
        roles=["editor"],
        require_write=True,
    )


async def _resolve_choice_group_generate(session, actor_user_id, inputs) -> ActionTarget:
    payload = _payload(inputs)
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=payload,
        resources=None,
        roles=["editor"],
        require_write=True,
    )


def _crud_resolver(resource_key: str | None):
    """需求模型 CRUD：项目 + 请求分支的 editor 写权限，实体主键进入资源范围。"""

    async def resolve(session, actor_user_id, inputs):
        return await _resolve_branch_action(
            session,
            actor_user_id,
            inputs,
            payload=_payload(inputs),
            resources=_resource(inputs, resource_key) if resource_key else None,
            roles=["editor"],
            require_write=True,
        )

    return resolve


async def _resolve_branch_create(session, actor_user_id, inputs) -> ActionTarget:
    """新分支工作区是初始化写入：从源分支/提交恢复事实，没有可比较的前置修订。"""
    project_public_id = _project_ref(inputs)
    payload = _payload(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin", "editor"]
    )
    return _target(
        access.project,
        payload=payload,
        resources={"branch_name": payload.get("name") or ""},
    )


def _public_id(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def _resolve_named_branch(session, actor_user_id, inputs) -> ActionTarget:
    """分支改名/删除：现存对象归一到 public_id，消失后仅接受 public_id 稳定身份。

    同名新分支因此不会命中旧回执；当前分支动作权限由共同协议在回放之前复查。
    """
    from sqlalchemy import or_, select

    from backend.database.model import RequirementBranchModel

    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(
        session, project_public_id, actor_user_id, ["owner", "admin", "editor"]
    )
    branch_ref = (inputs.get("path") or {}).get("branch_ref")
    ref = "" if branch_ref is None else str(branch_ref)
    normalized = _public_id(ref)
    candidates = {ref}
    if normalized is not None:
        candidates.add(normalized)
    branch = (
        await session.execute(
            select(RequirementBranchModel).where(
                RequirementBranchModel.project_id == access.project.id,
                or_(
                    RequirementBranchModel.name.in_(candidates),
                    RequirementBranchModel.public_id.in_(candidates),
                ),
            )
        )
    ).scalars().first()
    # 授权与回放共用同一规范身份；对象已消失时仅 public_id 形态可作为稳定身份。
    identity = branch.public_id if branch is not None else normalized
    return _target(access.project, payload=_payload(inputs), identity=identity)


async def _resolve_commit_revert(session, actor_user_id, inputs) -> ActionTarget:
    # revert 的命令合同确以正文 branch_ref 优先，其次 query。
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=_resource(inputs, "commit_ref"),
        roles=["editor"],
        require_write=True,
        body_branch_ref=True,
    )


async def _resolve_project_update(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload=_payload(inputs), resources=None, roles=["editor"]
    )


async def _resolve_project_delete(session, actor_user_id, inputs) -> ActionTarget:
    return await _resolve_project_action(
        session, actor_user_id, inputs, payload={}, resources=None, roles=["owner"]
    )


async def _resolve_version_write(session, actor_user_id, inputs) -> ActionTarget:
    """提交与合并请求不构成需求模型事实：只校验项目编辑权限，不推进模型修订。

    分支可写性由版本模块自身的入口校验（含 main 只读与合并请求路径），这里不重复
    以“只读分支”抢先拒绝，否则会掩盖提交入口自身的输入校验。
    """
    return await _resolve_branch_action(
        session,
        actor_user_id,
        inputs,
        payload=_payload(inputs),
        resources=None,
        roles=["editor"],
        require_write=False,
    )


# (路由名, 动作码, 路径资源键)
_REQUIREMENT_CRUD_ACTIONS: tuple[tuple[str, str, str | None], ...] = (
    ("create_actor", "requirement.actor.create", None),
    ("update_actor", "requirement.actor.update", "actor_id"),
    ("delete_actor", "requirement.actor.delete", "actor_id"),
    ("create_feature", "requirement.feature.create", None),
    ("update_feature", "requirement.feature.update", "feature_id"),
    ("delete_feature", "requirement.feature.delete", "feature_id"),
    ("update_feature_scope", "requirement.feature.scope.update", "feature_id"),
    ("create_scenario", "requirement.scenario.create", None),
    ("update_scenario", "requirement.scenario.update", "scenario_id"),
    ("delete_scenario", "requirement.scenario.delete", "scenario_id"),
    (
        "create_acceptance_criterion",
        "requirement.acceptance_criterion.create",
        "scenario_id",
    ),
    (
        "update_acceptance_criterion",
        "requirement.acceptance_criterion.update",
        "ac_id",
    ),
    (
        "delete_acceptance_criterion",
        "requirement.acceptance_criterion.delete",
        "ac_id",
    ),
    ("create_domain_rule", "requirement.rule.create", None),
    ("update_domain_rule", "requirement.rule.update", "rule_id"),
    ("delete_domain_rule", "requirement.rule.delete", "rule_id"),
    ("create_rule_link", "requirement.rule_link.create", "rule_id"),
    ("update_rule_link", "requirement.rule_link.update", "link_id"),
    ("delete_rule_link", "requirement.rule_link.delete", "link_id"),
    ("replace_target_rule_links", "requirement.rule_link.replace", None),
    ("create_business_object", "requirement.business_object.create", None),
    ("update_business_object", "requirement.business_object.update", "bo_id"),
    ("delete_business_object", "requirement.business_object.delete", "bo_id"),
    (
        "create_business_object_attribute",
        "requirement.business_object_attribute.create",
        "bo_id",
    ),
    (
        "update_business_object_attribute",
        "requirement.business_object_attribute.update",
        "attr_id",
    ),
    (
        "delete_business_object_attribute",
        "requirement.business_object_attribute.delete",
        "attr_id",
    ),
    ("create_flow", "requirement.flow.create", None),
    ("update_flow", "requirement.flow.update", "flow_id"),
    ("delete_flow", "requirement.flow.delete", "flow_id"),
    ("create_flow_step", "requirement.flow_step.create", "flow_id"),
    ("update_flow_step", "requirement.flow_step.update", "step_id"),
    ("delete_flow_step", "requirement.flow_step.delete", "step_id"),
    ("reorder_flow_steps", "requirement.flow_step.reorder", "flow_id"),
    ("create_flow_transition", "requirement.flow_transition.create", "flow_id"),
    ("update_flow_transition", "requirement.flow_transition.update", "transition_id"),
    ("delete_flow_transition", "requirement.flow_transition.delete", "transition_id"),
    ("update_user_requirements", "requirement.document.update", None),
)


def _build_action_table() -> dict[str, BusinessAction]:
    actions: dict[str, BusinessAction] = {}
    for _route_name, operation_id, resource_key in _REQUIREMENT_CRUD_ACTIONS:
        actions[operation_id] = BusinessAction(
            operation_id=operation_id,
            payload_body_keys=("*",),
            payload_query_keys=(),
            resource_keys=(resource_key,) if resource_key else (),
            resolve=_crud_resolver(resource_key),
        )
    actions.update(
        {
            BRANCH_CREATE: BusinessAction(
                operation_id=BRANCH_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("branch_name",),
                resolve=_resolve_branch_create,
                write_basis=WRITE_BASIS_INITIALIZATION,
            ),
            BRANCH_RENAME: BusinessAction(
                operation_id=BRANCH_RENAME,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("branch_ref",),
                resolve=_resolve_named_branch,
            ),
            BRANCH_DELETE: BusinessAction(
                operation_id=BRANCH_DELETE,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=("branch_ref",),
                resolve=_resolve_named_branch,
            ),
            PROJECT_UPDATE: BusinessAction(
                operation_id=PROJECT_UPDATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_project_update,
            ),
            PROJECT_DELETE: BusinessAction(
                operation_id=PROJECT_DELETE,
                payload_body_keys=(),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_project_delete,
            ),
            COMMIT_CREATE: BusinessAction(
                operation_id=COMMIT_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_version_write,
            ),
            COMMIT_REVERT: BusinessAction(
                operation_id=COMMIT_REVERT,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=("commit_ref",),
                resolve=_resolve_commit_revert,
            ),
            MERGE_REQUEST_CREATE: BusinessAction(
                operation_id=MERGE_REQUEST_CREATE,
                payload_body_keys=("*",),
                payload_query_keys=(),
                resource_keys=(),
                resolve=_resolve_version_write,
            ),
        }
    )
    return actions


ACTIONS: dict[str, BusinessAction] = {
    NODE_STATUS_UPDATE: BusinessAction(
        operation_id=NODE_STATUS_UPDATE,
        payload_body_keys=("node_kind", "node_id", "confirmation_status"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_node_status,
    ),
    NODE_STATUS_BATCH_UPDATE: BusinessAction(
        operation_id=NODE_STATUS_BATCH_UPDATE,
        payload_body_keys=("nodes", "confirmation_status"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_node_status_batch,
    ),
    PROJECT_MEMBER_ADD: BusinessAction(
        operation_id=PROJECT_MEMBER_ADD,
        payload_body_keys=("email", "role"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_member_add,
    ),
    PROJECT_MEMBER_UPDATE: BusinessAction(
        operation_id=PROJECT_MEMBER_UPDATE,
        payload_body_keys=("role", "status"),
        payload_query_keys=(),
        resource_keys=("member_id",),
        resolve=_resolve_member_update,
    ),
    PROJECT_MEMBER_REMOVE: BusinessAction(
        operation_id=PROJECT_MEMBER_REMOVE,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("member_id",),
        resolve=_resolve_member_remove,
    ),
    CHOICE_ACCEPT: BusinessAction(
        operation_id=CHOICE_ACCEPT,
        payload_body_keys=("force", "expected_workspace_version"),
        payload_query_keys=(),
        resource_keys=("choice_id",),
        resolve=_resolve_choice_accept,
    ),
    CHOICE_REJECT: BusinessAction(
        operation_id=CHOICE_REJECT,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("choice_id",),
        resolve=_resolve_choice_reject,
    ),
    CHOICE_DISCARD: BusinessAction(
        operation_id=CHOICE_DISCARD,
        payload_body_keys=(),
        payload_query_keys=(),
        resource_keys=("group_id",),
        resolve=_resolve_choice_discard,
    ),
    CHOICE_GROUP_GENERATE: BusinessAction(
        operation_id=CHOICE_GROUP_GENERATE,
        payload_body_keys=("generation_type", "target", "candidate_count", "user_feedback"),
        payload_query_keys=(),
        resource_keys=(),
        resolve=_resolve_choice_group_generate,
    ),
}
ACTIONS.update(_build_action_table())

ROUTE_ACTIONS: dict[str, BusinessAction] = {
    "update_node_status": ACTIONS[NODE_STATUS_UPDATE],
    "batch_update_node_status": ACTIONS[NODE_STATUS_BATCH_UPDATE],
    "add_member": ACTIONS[PROJECT_MEMBER_ADD],
    "update_member": ACTIONS[PROJECT_MEMBER_UPDATE],
    "remove_member": ACTIONS[PROJECT_MEMBER_REMOVE],
    "accept_choice": ACTIONS[CHOICE_ACCEPT],
    "reject_choice": ACTIONS[CHOICE_REJECT],
    "discard_choice_group": ACTIONS[CHOICE_DISCARD],
    "create_generation_choice_group": ACTIONS[CHOICE_GROUP_GENERATE],
}
ROUTE_ACTIONS.update(
    {
        route_name: ACTIONS[operation_id]
        for route_name, operation_id, _resource_key in _REQUIREMENT_CRUD_ACTIONS
    }
)
ROUTE_ACTIONS.update(
    {
        "create_branch": ACTIONS[BRANCH_CREATE],
        "rename_branch": ACTIONS[BRANCH_RENAME],
        "delete_branch": ACTIONS[BRANCH_DELETE],
        "update_project": ACTIONS[PROJECT_UPDATE],
        "delete_project": ACTIONS[PROJECT_DELETE],
        "create_commit": ACTIONS[COMMIT_CREATE],
        "revert_commit": ACTIONS[COMMIT_REVERT],
        "create_merge_request": ACTIONS[MERGE_REQUEST_CREATE],
    }
)


def action_for_route(route_name: str | None) -> BusinessAction | None:
    if not route_name:
        return None
    return ROUTE_ACTIONS.get(route_name)


def unsupported_action(operation_id: str) -> ApplicationError:
    return ApplicationError(
        "idempotency_unsupported_action",
        400,
        detail={
            "code": "idempotency_unsupported_action",
            "operation_id": operation_id,
        },
    )
