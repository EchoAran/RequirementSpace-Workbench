"""共同业务动作合同。

每个可幂等调用的业务动作在这里单处定义：动作码、业务载荷字段、真实资源范围与当前
权限解析。HTTP 适配层只负责从请求里取出这些字段，非 HTTP 调用方直接传入业务载荷与
资源标识；两者得到相同的资源范围、载荷和摘要，不会因为传输包装不同而分裂命名空间。

资源身份使用不变标识：项目 `public_id`、分支 `public_id`、成员/候选等主键。分支名只是
输入别名，改名不会改变动作的资源范围。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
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

READ_ONLY_DETAIL = "Branch is read-only or protected for current user"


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

    def business_payload(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        body = inputs.get("body") or {}
        query = inputs.get("query") or {}
        payload: dict[str, Any] = {}
        if isinstance(body, Mapping):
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
) -> ActionTarget:
    return ActionTarget(
        project_public_id=project.public_id,
        project_db_id=project.id,
        payload=dict(payload or {}),
        branch_public_id=branch.branch.public_id if branch is not None else None,
        branch_ref=branch.branch.name if branch is not None else None,
        workspace_id=branch.workspace.id if branch is not None and branch.workspace else None,
        resources=tuple(
            sorted((key, _normalize(value)) for key, value in (resources or {}).items())
        ),
    )


def _branch_ref(inputs: Mapping[str, Any]) -> str | None:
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
) -> ActionTarget:
    project_public_id = _project_ref(inputs)
    await load_principal(session, actor_user_id)
    access = await require_project_role(session, project_public_id, actor_user_id, roles)
    branch = await resolve_branch_access(
        session,
        access.project.id,
        _branch_ref(inputs),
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
