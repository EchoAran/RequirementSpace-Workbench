"""HTTP 写入协议适配：解析请求头，并把业务动作交给共同合同。

动作身份、业务载荷、资源范围与当前权限解析位于 :mod:`backend.application.actions`；
摘要与回执位于 :mod:`backend.application.operations`。这里只做 HTTP 解析，不定义
业务合同；命中成功回执时在业务执行之前返回原结果。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.actions import (
    action_for_route,
    unsupported_action,
)
from backend.application.errors import ApplicationError
from backend.application.operations import (
    OperationReplay,
    OperationState,
    apply_action_authorization,
    attach_operation,
    compute_request_hash,
    replay_if_recorded,
)

IDEMPOTENCY_HEADER = "Idempotency-Key"
MODEL_REVISION_HEADER = "X-Model-Revision"

__all__ = [
    "IDEMPOTENCY_HEADER",
    "MODEL_REVISION_HEADER",
    "OperationReplay",
    "prepare_operation",
]


async def _json_body(request: Request) -> Any:
    content_type = request.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip()
    if media_type and media_type != "application/json":
        return None
    raw = await request.body()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return hashlib.sha256(raw).hexdigest()


def _query_inputs(request: Request) -> dict[str, Any]:
    return {key: value for key, value in request.query_params.multi_items()}


def _branch_ref(request: Request) -> str | None:
    value = request.query_params.get("branch") or request.query_params.get("branch_ref")
    if value is None:
        return None
    value = value.strip()
    return value or None


def _parse_revision(request: Request) -> int | None:
    raw_revision = request.headers.get(MODEL_REVISION_HEADER)
    if raw_revision is None:
        return None
    try:
        parsed = int(raw_revision)
    except ValueError as error:
        raise ApplicationError(
            "invalid_model_revision",
            400,
            detail="X-Model-Revision must be an integer",
        ) from error
    if parsed < 0:
        raise ApplicationError(
            "invalid_model_revision",
            400,
            detail="X-Model-Revision must not be negative",
        )
    return parsed


def _parse_idempotency_key(request: Request) -> str | None:
    raw_key = request.headers.get(IDEMPOTENCY_HEADER)
    if raw_key is None:
        return None
    key = raw_key.strip()
    if not key:
        raise ApplicationError("invalid_idempotency_key", 400)
    if len(key) > 200:
        raise ApplicationError("invalid_idempotency_key", 400)
    return key


async def prepare_operation(
    request: Request,
    session: AsyncSession,
    user_id: int | None,
) -> OperationState:
    operation: OperationState | None = getattr(request.state, "operation", None)
    if operation is None:
        operation = OperationState(method=request.method, path=request.url.path)
        request.state.operation = operation
    if operation._prepared:
        return operation

    route = request.scope.get("route")
    route_name = getattr(route, "name", None) or request.url.path
    operation.actor_user_id = user_id
    operation.expected_model_revision = _parse_revision(request)
    operation.idempotency_key = _parse_idempotency_key(request)
    operation.branch_ref = _branch_ref(request)
    project_id = request.path_params.get("project_id")
    operation.scope_project_id = str(project_id) if project_id is not None else None

    action = action_for_route(route_name) if user_id is not None else None
    if action is not None:
        body = await _json_body(request)
        inputs: dict[str, Any] = {
            "path": {key: value for key, value in request.path_params.items()},
            "query": _query_inputs(request),
            "body": body,
            "actor_user_id": user_id,
            "idempotency_key": operation.idempotency_key,
        }
        inputs["payload"] = action.business_payload(inputs)
        if action.expected_revision_from_body:
            raw_body = inputs.get("body")
            raw_revision = (
                raw_body.get("expected_model_revision")
                if isinstance(raw_body, dict)
                else None
            )
            if raw_revision is not None:
                if isinstance(raw_revision, bool):
                    raise ApplicationError(
                        "invalid_model_revision",
                        400,
                        detail="expected_model_revision must be an integer",
                    )
                try:
                    body_revision = int(raw_revision)
                except (TypeError, ValueError) as error:
                    raise ApplicationError(
                        "invalid_model_revision",
                        400,
                        detail="expected_model_revision must be an integer",
                    ) from error
                if body_revision < 1:
                    raise ApplicationError(
                        "invalid_model_revision",
                        400,
                        detail="expected_model_revision must be positive",
                    )
                if (
                    operation.expected_model_revision is not None
                    and operation.expected_model_revision != body_revision
                ):
                    raise ApplicationError(
                        "expected_model_revision_conflict",
                        400,
                        detail={
                            "code": "expected_model_revision_conflict",
                            "header": operation.expected_model_revision,
                            "body": body_revision,
                        },
                    )
                operation.expected_model_revision = body_revision
        target = await action.resolve(session, user_id, inputs)
        operation.operation_id = action.operation_id
        operation.write_basis = action.write_basis
        operation.response_model = action.response_model
        operation.payload = inputs["payload"]
        operation.resource_scope = target.resource_scope
        operation.scope_resolved = True
        operation.target_workspace_id = target.workspace_id
        operation.scope_project_id = target.project_public_id
        operation.branch_ref = target.branch_ref or operation.branch_ref
        operation.request_hash = compute_request_hash(
            action.operation_id,
            target.resource_scope,
            operation.payload,
            operation.expected_model_revision,
        )
        # 与 prepare_application_operation 调用同一份当前授权，且在回放之前。
        operation.resource_alias = target.identity_alias
        operation.resource_owner_user_id = target.owner_user_id
        await apply_action_authorization(
            session, action.operation_id, target, user_id, operation
        )
    else:
        operation.operation_id = f"{request.method.lower()}.{route_name}"
        if operation.idempotency_key is not None:
            # 未登记动作无法在执行业务前复查权限，不能提供弱化版幂等。
            raise unsupported_action(operation.operation_id)
        operation.payload = {"body": await _json_body(request)}
        scope_parts: list[tuple[str, str]] = []
        if project_id is not None:
            scope_parts.append(("project", str(project_id)))
        else:
            scope_parts.append(("account", ""))
        for key in sorted(request.path_params):
            if key == "project_id":
                continue
            scope_parts.append((key, str(request.path_params[key])))
        if operation.branch_ref is not None:
            scope_parts.append(("branch", operation.branch_ref))
        operation.scope_parts = scope_parts

    # 只有需要保存完整响应体的幂等请求才由响应适配层完成最终提交。
    operation.defer_commit = bool(
        operation.mutable
        and operation.idempotency_key is not None
        and user_id is not None
    )
    operation._prepared = True
    attach_operation(session, operation)

    if action is not None and operation.idempotency_key is not None:
        # 回执判定早于业务重执行：不会重复执行生命周期写入或外部模型调用。
        await replay_if_recorded(session, operation)

    return operation
