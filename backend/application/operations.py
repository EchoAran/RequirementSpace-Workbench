"""共同写入协议：模型修订、幂等回执与活动事件。

协议核心不依赖 HTTP：修订、事件与回执在调用方的事务提交边界收尾。HTTP 适配层只负责
解析请求头、生成业务载荷摘要，并在成功响应生成后补上传输层结果；非 HTTP 调用方直接
构造 :class:`OperationState`（或调用 :func:`prepare_application_operation`）即可获得
同样的修订、事件和回执保证，不需要伪造 Request 或 HTTP 响应体。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event, insert, inspect as sa_inspect, or_, select, text, update
from sqlalchemy.orm import Session

from backend.application.errors import ApplicationError
from backend.database.model import (
    ActivityEventModel,
    AuditLogModel,
    Base,
    BranchWorkspaceModel,
    OperationReceiptModel,
    ProjectModel,
    RequirementBranchModel,
)

# 只有外键真正指向 branch_workspaces/projects 的列才构成活动 scope；
# 例如知识库的 workspace_id 指向 knowledge_workspaces，不能混用。
WORKSPACE_SCOPED_TABLES = frozenset(
    table.name
    for table in Base.metadata.sorted_tables
    if "workspace_id" in table.c
    and any(
        fk.column.table.name == "branch_workspaces"
        for fk in table.c.workspace_id.foreign_keys
    )
)
PROJECT_SCOPED_TABLES = frozenset(
    table.name
    for table in Base.metadata.sorted_tables
    if "project_id" in table.c
    and any(
        fk.column.table.name == "projects"
        for fk in table.c.project_id.foreign_keys
    )
)

# 只有这些表承载需求模型事实。候选、草稿、任务、提交、审计与过程状态不在其中。
MODEL_FACT_TABLES = frozenset(
    {
        "actors",
        "features",
        "feature_relations",
        "feature_scopes",
        "feature_actor",
        "business_objects",
        "business_object_attributes",
        "domain_rules",
        "rule_links",
        "flows",
        "flow_steps",
        "flow_transitions",
        "flow_feature",
        "flow_step_actor",
        "flow_step_input_business_object",
        "flow_step_output_business_object",
        "scenarios",
        "scenario_acceptance_criteria",
        "gherkin_specs",
    }
)
PROJECT_MODEL_COLUMNS = frozenset({"user_requirements"})
WORKSPACE_MODEL_COLUMNS = frozenset({"user_requirements"})
EXCLUDED_TABLES = frozenset({"operation_receipts", "activity_events"})

# 写入依据：user 表示由用户动作驱动的模型写入，必须携带 expected_model_revision；
# initialization/system 只用于初始化与后台任务，必须由创建方显式声明。
WRITE_BASIS_USER = "user"
WRITE_BASIS_INITIALIZATION = "initialization"
WRITE_BASIS_SYSTEM = "system"


def compute_request_hash(
    operation_id: str,
    resource_scope: str,
    payload: Any,
    expected_model_revision: int | None,
) -> str:
    """按业务载荷与必要前置条件计算摘要；不含传输方式、trace、locale 等包装信息。"""
    canonical = json.dumps(
        {
            "operation_id": operation_id,
            "resource_scope": resource_scope,
            "expected_model_revision": expected_model_revision,
            "payload": payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class OperationReplay(Exception):
    """同一幂等键重试时命中已成功回执；调用方应返回原始结果而不是再次写入。"""

    def __init__(
        self,
        status_code: int,
        media_type: str | None,
        body: str,
        model_revision: int | None = None,
        activity_cursor: str | None = None,
    ) -> None:
        super().__init__("operation_replayed")
        self.status_code = status_code
        self.media_type = media_type or "application/json"
        self.body = body
        self.model_revision = model_revision
        self.activity_cursor = activity_cursor


@dataclass
class OperationState:
    method: str
    path: str
    operation_id: str | None = None
    resource_scope: str = ""
    scope_parts: list[tuple[str, str]] | None = None
    scope_resolved: bool = False
    payload: Any = None
    idempotency_key: str | None = None
    request_hash: str | None = None
    expected_model_revision: int | None = None
    actor_user_id: int | None = None
    branch_ref: str | None = None
    scope_project_id: str | None = None
    target_workspace_id: int | None = None
    claimed_workspace_id: int | None = None
    write_basis: str = WRITE_BASIS_USER
    defer_commit: bool = False
    in_stage_commit: bool = False
    session: Any = None
    response_status: int | None = None
    response_body: str | None = None
    response_media_type: str | None = None
    result: Any = None
    model_revision: int | None = None
    activity_cursor: str | None = None
    receipt_id: int | None = None
    committed: bool = False
    _prepared: bool = False
    _pending: _PendingWrite | None = None
    _event_scopes: set[tuple[str, int]] = field(default_factory=set)
    _event_ids: list[int] = field(default_factory=list)

    @property
    def mutable(self) -> bool:
        return self.method not in {"GET", "HEAD", "OPTIONS"}

    @property
    def namespace_hash(self) -> str | None:
        if not self.idempotency_key or self.actor_user_id is None or not self.operation_id:
            return None
        payload = json.dumps(
            [
                self.actor_user_id,
                self.operation_id,
                self.resource_scope,
                self.idempotency_key,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def record_result(self, result: Any, status_code: int = 200) -> None:
        """登记业务结果；非 HTTP 调用方据此获得与 HTTP 相同的幂等回执。"""
        self.response_status = status_code
        self.response_media_type = "application/json"
        self.result = result
        self.response_body = json.dumps(
            result,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )


@dataclass
class _PendingWrite:
    any_write: bool = False
    fact_changed: bool = False
    workspace_ids: set[int] = field(default_factory=set)
    new_workspace_objects: list[BranchWorkspaceModel] = field(default_factory=list)
    deleted_workspace_ids: set[int] = field(default_factory=set)
    project_ids: set[int] = field(default_factory=set)
    new_project_objects: list[ProjectModel] = field(default_factory=list)
    deleted_project_ids: set[int] = field(default_factory=set)
    refs: list[dict[str, Any]] = field(default_factory=list)
    audit_logs: list[AuditLogModel] = field(default_factory=list)


def _column_changed(obj: Any, columns: frozenset[str]) -> bool:
    state = sa_inspect(obj)
    return any(state.attrs[name].history.has_changes() for name in columns)


def _entity_ref(obj: Any, change: str) -> dict[str, Any] | None:
    table = getattr(obj, "__tablename__", None)
    if not table:
        return None
    ref: dict[str, Any] = {"table": table, "change": change}
    obj_id = getattr(obj, "id", None)
    if obj_id is not None:
        ref["id"] = obj_id
    logical_uuid = getattr(obj, "logical_uuid", None)
    if logical_uuid is not None:
        ref["logical_uuid"] = logical_uuid
    return ref


def _collect_scope_ids(obj: Any, pending: _PendingWrite) -> None:
    table = getattr(obj, "__tablename__", None)
    if table is None:
        return
    if table in WORKSPACE_SCOPED_TABLES:
        workspace_id = getattr(obj, "workspace_id", None)
        if workspace_id is not None:
            pending.workspace_ids.add(workspace_id)
    if table in PROJECT_SCOPED_TABLES:
        project_id = getattr(obj, "project_id", None)
        if project_id is not None:
            pending.project_ids.add(project_id)


def _detect_changes(session: Session) -> _PendingWrite:
    pending = _PendingWrite()
    candidates: list[tuple[Any, str]] = []
    candidates.extend((obj, "create") for obj in session.new)
    candidates.extend((obj, "update") for obj in session.dirty)
    candidates.extend((obj, "delete") for obj in session.deleted)

    for obj, change in candidates:
        table = getattr(obj, "__tablename__", None)
        if not table or table in EXCLUDED_TABLES:
            continue
        if change == "update" and not session.is_modified(obj, include_collections=True):
            continue

        pending.any_write = True
        is_new = change == "create"
        is_delete = change == "delete"
        _collect_scope_ids(obj, pending)

        if isinstance(obj, AuditLogModel):
            pending.audit_logs.append(obj)
        elif isinstance(obj, ProjectModel):
            if is_new:
                pending.new_project_objects.append(obj)
                if obj.id is not None:
                    pending.project_ids.add(obj.id)
                pending.fact_changed = True
            elif is_delete:
                if obj.id is not None:
                    pending.deleted_project_ids.add(obj.id)
                    pending.project_ids.discard(obj.id)
            elif _column_changed(obj, PROJECT_MODEL_COLUMNS):
                pending.fact_changed = True
                pending.project_ids.add(obj.id)
        elif isinstance(obj, BranchWorkspaceModel):
            if is_new:
                pending.new_workspace_objects.append(obj)
                if obj.id is not None:
                    pending.workspace_ids.add(obj.id)
            elif is_delete:
                if obj.id is not None:
                    pending.deleted_workspace_ids.add(obj.id)
                    pending.workspace_ids.discard(obj.id)
            elif _column_changed(obj, WORKSPACE_MODEL_COLUMNS):
                pending.fact_changed = True
                pending.workspace_ids.add(obj.id)
        elif table in MODEL_FACT_TABLES:
            pending.fact_changed = True

        ref = _entity_ref(obj, change)
        if ref is not None and len(pending.refs) < 50:
            pending.refs.append(ref)

    return pending


def _conflict(workspace_id: int, current: int) -> ApplicationError:
    return ApplicationError(
        "revision_conflict",
        409,
        detail={
            "code": "revision_conflict",
            "workspace_id": workspace_id,
            "current_model_revision": current,
        },
    )


def _revision_required(workspace_id: int) -> ApplicationError:
    return ApplicationError(
        "model_revision_required",
        428,
        detail={
            "code": "model_revision_required",
            "workspace_id": workspace_id,
        },
    )


def resolve_operation_workspace(
    session: Session,
    operation: OperationState,
) -> int | None:
    """把请求携带的 branch ref 解析为工作区；不把缺省 branch 静默视为 main。"""
    if not operation.branch_ref or operation.scope_project_id is None:
        return None
    project_ref = operation.scope_project_id
    if project_ref.isdigit():
        project_id = int(project_ref)
    else:
        project_id = session.execute(
            select(ProjectModel.id).where(ProjectModel.public_id == project_ref)
        ).scalar_one_or_none()
        if project_id is None:
            return None
    return session.execute(
        select(BranchWorkspaceModel.id)
        .join(
            RequirementBranchModel,
            RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
        )
        .where(
            BranchWorkspaceModel.project_id == project_id,
            (
                RequirementBranchModel.name == operation.branch_ref
            )
            | (RequirementBranchModel.public_id == operation.branch_ref),
        )
    ).scalar_one_or_none()


def _workspace_cursor_id(session: Session, workspace_id: int) -> str:
    """活动游标使用分支 public_id，与读取端 hydration/feed 的游标形式一致。"""
    return session.execute(
        select(RequirementBranchModel.public_id)
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(BranchWorkspaceModel.id == workspace_id)
    ).scalar_one()


def _next_sequence(session: Session, scope_type: str, scope_id: int) -> int:
    table = "branch_workspaces" if scope_type == "workspace" else "projects"
    column_name = "activity_sequence"
    return session.execute(
        text(
            f"UPDATE {table} SET {column_name} = {column_name} + 1 "
            f"WHERE id = :scope_id RETURNING {column_name}"
        ),
        {"scope_id": scope_id},
    ).scalar_one()


def _insert_event(
    session: Session,
    operation: OperationState,
    pending: _PendingWrite,
) -> None:
    audit_log_id = next(
        (audit.id for audit in pending.audit_logs if audit.id is not None),
        None,
    )
    event_type = operation.operation_id or "write"

    workspace_ids = set(pending.workspace_ids) - pending.deleted_workspace_ids
    for workspace in pending.new_workspace_objects:
        if workspace.id is not None:
            workspace_ids.add(workspace.id)
    project_ids = set(pending.project_ids) - pending.deleted_project_ids
    for project in pending.new_project_objects:
        if project.id is not None:
            project_ids.add(project.id)
    single_project_id = next(iter(project_ids)) if len(project_ids) == 1 else None

    if workspace_ids:
        for workspace_id in sorted(workspace_ids):
            scope_key = ("workspace", workspace_id)
            if scope_key in operation._event_scopes:
                continue
            sequence = _next_sequence(session, "workspace", workspace_id)
            inserted = session.execute(
                insert(ActivityEventModel).values(
                    scope_type="workspace",
                    scope_id=workspace_id,
                    sequence=sequence,
                    event_type=event_type,
                    actor_user_id=operation.actor_user_id,
                    project_id=single_project_id,
                    workspace_id=workspace_id,
                    resource_refs=pending.refs,
                    requires_projection=pending.fact_changed,
                    audit_log_id=audit_log_id,
                )
            )
            operation._event_ids.append(inserted.inserted_primary_key[0])
            operation._event_scopes.add(scope_key)
            operation.activity_cursor = (
                f"workspace:{_workspace_cursor_id(session, workspace_id)}:{sequence}"
            )
    elif project_ids:
        for project_id in sorted(project_ids):
            scope_key = ("project", project_id)
            if scope_key in operation._event_scopes:
                continue
            sequence = _next_sequence(session, "project", project_id)
            inserted = session.execute(
                insert(ActivityEventModel).values(
                    scope_type="project",
                    scope_id=project_id,
                    sequence=sequence,
                    event_type=event_type,
                    actor_user_id=operation.actor_user_id,
                    project_id=project_id,
                    workspace_id=None,
                    resource_refs=pending.refs,
                    requires_projection=pending.fact_changed,
                    audit_log_id=audit_log_id,
                )
            )
            operation._event_ids.append(inserted.inserted_primary_key[0])
            operation._event_scopes.add(scope_key)
            operation.activity_cursor = f"project:{project_id}:{sequence}"


def _before_flush(session: Session, flush_context, instances) -> None:
    operation: OperationState | None = session.info.get("operation")
    if operation is None or not operation.mutable:
        return
    pending = _detect_changes(session)
    registered = operation._pending
    if not pending.any_write and not (registered is not None and registered.fact_changed):
        return
    if registered is None:
        operation._pending = pending
        registered = pending
    else:
        registered.any_write = registered.any_write or pending.any_write
        registered.fact_changed = registered.fact_changed or pending.fact_changed
        registered.workspace_ids.update(pending.workspace_ids)
        registered.project_ids.update(pending.project_ids)
        registered.new_workspace_objects.extend(pending.new_workspace_objects)
        registered.deleted_workspace_ids.update(pending.deleted_workspace_ids)
        registered.new_project_objects.extend(pending.new_project_objects)
        registered.deleted_project_ids.update(pending.deleted_project_ids)
        registered.audit_logs.extend(pending.audit_logs)
        for ref in pending.refs:
            if len(registered.refs) < 50:
                registered.refs.append(ref)
    if registered.fact_changed:
        # 修订所有权必须在模型/审计写入之前取得：并发失败方由此得到明确冲突，
        # 而不是在写入阶段撞上数据库锁。
        claim_model_revision(session, operation, registered)


def _claim_target(
    session: Session,
    operation: OperationState,
    pending: _PendingWrite,
) -> int | None:
    if operation.target_workspace_id is not None:
        return operation.target_workspace_id
    workspace_ids = set(pending.workspace_ids) - pending.deleted_workspace_ids
    new_workspace_ids = {
        workspace.id
        for workspace in pending.new_workspace_objects
        if workspace.id is not None
    }
    resolved_workspace_id = None
    if operation.branch_ref is not None:
        resolved_workspace_id = resolve_operation_workspace(session, operation)
    targets = workspace_ids - new_workspace_ids
    if resolved_workspace_id is not None:
        if targets and resolved_workspace_id not in targets:
            raise ApplicationError(
                "model_revision_scope_mismatch",
                409,
                detail={
                    "code": "model_revision_scope_mismatch",
                    "requested_workspace_id": resolved_workspace_id,
                    "workspace_ids": sorted(targets),
                },
            )
        if targets or not workspace_ids:
            # 有明确写入目标，或纯项目级事实写入：修订归属请求分支对应的工作区。
            return resolved_workspace_id
    if len(targets) > 1:
        raise ApplicationError(
            "model_revision_scope_ambiguous",
            409,
            detail={
                "code": "model_revision_scope_ambiguous",
                "workspace_ids": sorted(targets),
            },
        )
    return next(iter(targets)) if targets else None


def _claim_workspace_revision(
    session: Session,
    workspace_id: int,
    operation: OperationState,
) -> int:
    """在模型写入之前取得修订所有权。

    用户写入必须满足前置修订；初始化/系统写入有明确依据，自行推进。
    条件更新是并发争用的唯一入口，失败方得到明确冲突而不是静默覆盖。
    """
    if operation.write_basis != WRITE_BASIS_USER:
        return session.execute(
            text(
                "UPDATE branch_workspaces "
                "SET model_revision = model_revision + 1 "
                "WHERE id = :workspace_id "
                "RETURNING model_revision"
            ),
            {"workspace_id": workspace_id},
        ).scalar_one()

    if operation.expected_model_revision is None:
        raise _revision_required(workspace_id)
    updated = session.execute(
        text(
            "UPDATE branch_workspaces "
            "SET model_revision = model_revision + 1 "
            "WHERE id = :workspace_id AND model_revision = :expected "
            "RETURNING model_revision"
        ),
        {
            "workspace_id": workspace_id,
            "expected": operation.expected_model_revision,
        },
    ).scalar_one_or_none()
    if updated is None:
        current = session.execute(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        ).scalar_one()
        raise _conflict(workspace_id, current)
    return updated


def claim_model_revision(
    session: Session,
    operation: OperationState,
    pending: _PendingWrite,
) -> None:
    """一次外层操作只取得一次修订，并在任何模型写入之前完成。"""
    if operation.claimed_workspace_id is not None:
        return
    workspace_id = _claim_target(session, operation, pending)
    if workspace_id is None:
        return
    # 先记录争用目标：拿到所有权之前的数据库锁失败也要能映射到具体工作区。
    operation.claimed_workspace_id = workspace_id
    operation.model_revision = _claim_workspace_revision(session, workspace_id, operation)


def _insert_receipt(session: Session, operation: OperationState) -> None:
    if operation.receipt_id is not None:
        return
    if not operation.idempotency_key or operation.actor_user_id is None:
        return
    if not operation.operation_id or operation.request_hash is None:
        return
    body = operation.response_body
    if body is None:
        if operation.defer_commit or operation.in_stage_commit:
            # HTTP 适配层稍后补上响应体；长任务阶段提交尚未产生最终结果。
            return
        raise ApplicationError(
            "idempotency_result_missing",
            500,
            detail={
                "code": "idempotency_result_missing",
                "operation_id": operation.operation_id,
            },
        )
    status = operation.response_status
    if status is None or status >= 400:
        return
    namespace_hash = operation.namespace_hash
    if namespace_hash is None:
        return
    inserted = session.execute(
        insert(OperationReceiptModel).values(
            namespace_hash=namespace_hash,
            actor_user_id=operation.actor_user_id,
            operation_id=operation.operation_id,
            resource_scope=operation.resource_scope,
            idempotency_key=operation.idempotency_key,
            request_hash=operation.request_hash,
            response_status=status,
            response_media_type=operation.response_media_type or "application/json",
            response_body=body,
            model_revision=operation.model_revision,
            activity_cursor=operation.activity_cursor,
        )
    )
    receipt_id = inserted.inserted_primary_key[0]
    operation.receipt_id = receipt_id
    if operation._event_ids:
        session.execute(
            update(ActivityEventModel)
            .where(ActivityEventModel.id.in_(operation._event_ids))
            .values(receipt_id=receipt_id)
        )
        operation._event_ids.clear()


def finalize_operation(session: Session, operation: OperationState) -> None:
    """在提交边界收尾一次业务操作：活动事件与幂等回执同事务写入。

    修订所有权通常已在 flush 之前取得；这里只处理在 flush 中未被检测到、由 Core 写入
    显式登记之外的兜底情况，保证同一次外层操作最多推进一次修订。
    """
    if not operation.mutable:
        return
    pending = operation._pending
    operation._pending = None
    if pending is not None and pending.any_write:
        if pending.fact_changed:
            claim_model_revision(session, operation, pending)
        _insert_event(session, operation, pending)
    _insert_receipt(session, operation)


def reset_operation_transaction_state(operation: OperationState) -> None:
    """回滚后清理协议状态：本次事务内的修订、事件与回执都不存在。"""
    operation._pending = None
    operation._event_scopes.clear()
    operation._event_ids.clear()
    operation.model_revision = None
    operation.activity_cursor = None
    operation.receipt_id = None


def complete_operation_transaction(operation: OperationState) -> None:
    """提交成功后只清理本事务的累积状态，保留本次结果供响应头与调用方使用。"""
    operation._pending = None
    operation._event_scopes.clear()
    operation._event_ids.clear()


def _after_rollback(session: Session) -> None:
    operation: OperationState | None = session.info.get("operation")
    if operation is None:
        return
    reset_operation_transaction_state(operation)


event.listen(Session, "before_flush", _before_flush)
event.listen(Session, "after_rollback", _after_rollback)


def attach_operation(session: Session, operation: OperationState) -> OperationState:
    session.info["operation"] = operation
    operation.session = session
    return operation


def system_operation(
    session: Session,
    *,
    operation_id: str,
    actor_user_id: int | None = None,
    resource_scope: str = "",
    write_basis: str = WRITE_BASIS_SYSTEM,
    expected_model_revision: int | None = None,
) -> OperationState:
    """初始化/系统写入的显式依据。

    只有调用方明确声明系统或初始化依据时才不要求前置修订；这不是缺省回退，
    用户动作仍必须按登记动作携带 expected_model_revision。
    """
    operation = OperationState(
        method="POST",
        path=operation_id,
        operation_id=operation_id,
        resource_scope=resource_scope,
        scope_resolved=True,
        payload={},
        expected_model_revision=expected_model_revision,
        actor_user_id=actor_user_id,
        write_basis=write_basis,
    )
    operation.request_hash = compute_request_hash(
        operation_id, resource_scope, {}, expected_model_revision
    )
    return attach_operation(session, operation)


def require_operation_context(session) -> OperationState:
    """公开模型写入口的统一前置检查。"""
    operation: OperationState | None = session.info.get("operation")
    if operation is None:
        raise ApplicationError(
            "write_operation_required",
            500,
            detail={
                "code": "write_operation_required",
                "reason": "model writes must run inside a registered operation",
            },
        )
    return operation


def mark_model_change(
    session: Session,
    *,
    workspace_id: int | None = None,
    project_id: int | None = None,
    refs: list[dict[str, Any]] | None = None,
    event_type: str | None = None,
) -> None:
    """Core 写入或集合关系变更等无法被 flush 检测到的模型变化显式登记入口。"""
    operation: OperationState | None = session.info.get("operation")
    if operation is None:
        raise ApplicationError(
            "write_operation_required",
            500,
            detail={
                "code": "write_operation_required",
                "reason": "model writes must run inside a registered operation",
            },
        )
    if event_type and not operation.operation_id:
        operation.operation_id = event_type
    pending = operation._pending
    if pending is None:
        pending = _PendingWrite()
        operation._pending = pending
    pending.any_write = True
    pending.fact_changed = True
    if workspace_id is not None:
        pending.workspace_ids.add(workspace_id)
    if project_id is not None:
        pending.project_ids.add(project_id)
    if refs:
        pending.refs.extend(refs[:50])


async def canonicalize_operation_scope(session, operation: OperationState) -> None:
    """把请求携带的项目/分支引用归一为真实业务资源标识。

    同一分支的名称与 public_id 归一为同一命名空间；缺少显式分支时不会补写 main。
    """
    if operation.scope_resolved or operation.scope_parts is None:
        return
    parts = operation.scope_parts
    project_ref = next((value for key, value in parts if key == "project"), None)
    canonical_project = project_ref
    canonical_branch = operation.branch_ref.strip() if operation.branch_ref else None

    if project_ref is not None:
        project_conditions = [ProjectModel.public_id == project_ref]
        if project_ref.isdigit():
            project_conditions.append(ProjectModel.id == int(project_ref))
        project_row = (
            await session.execute(
                select(ProjectModel.id, ProjectModel.public_id).where(
                    or_(*project_conditions)
                )
            )
        ).first()
        if project_row is not None:
            project_db_id, project_public_id = project_row
            canonical_project = project_public_id
            if canonical_branch is not None:
                branch_public_id = (
                    await session.execute(
                        select(RequirementBranchModel.public_id).where(
                            RequirementBranchModel.project_id == project_db_id,
                            (RequirementBranchModel.name == canonical_branch)
                            | (RequirementBranchModel.public_id == canonical_branch),
                        )
                    )
                ).scalar_one_or_none()
                if branch_public_id is not None:
                    # 分支名只是输入别名；命名空间使用不变的 public_id，改名不改变资源身份。
                    canonical_branch = branch_public_id

    rebuilt: list[str] = []
    for key, value in parts:
        if key == "project":
            rebuilt.append(f"project={canonical_project}")
        elif key == "branch":
            rebuilt.append(f"branch={canonical_branch}")
        elif key == "account" and value == "":
            rebuilt.append("account")
        else:
            rebuilt.append(f"{key}={value}")
    operation.resource_scope = ";".join(rebuilt)
    operation.scope_resolved = True
    operation.request_hash = compute_request_hash(
        operation.operation_id or operation.path,
        operation.resource_scope,
        operation.payload,
        operation.expected_model_revision,
    )


async def find_receipt(session, operation: OperationState) -> OperationReceiptModel | None:
    namespace_hash = operation.namespace_hash
    if namespace_hash is None:
        return None
    return (
        await session.execute(
            select(OperationReceiptModel).where(
                OperationReceiptModel.namespace_hash == namespace_hash
            )
        )
    ).scalar_one_or_none()


def conflict_from_replay(operation_id: str | None) -> ApplicationError:
    return ApplicationError(
        "idempotency_conflict",
        409,
        detail={
            "code": "idempotency_conflict",
            "operation_id": operation_id,
        },
    )


async def replay_if_recorded(session, operation: OperationState) -> None:
    """命中成功回执时在业务重执行之前抛出重放；同键不同载荷明确冲突。"""
    receipt = await find_receipt(session, operation)
    if receipt is None:
        return
    if receipt.request_hash != operation.request_hash:
        raise conflict_from_replay(operation.operation_id)
    raise OperationReplay(
        receipt.response_status,
        receipt.response_media_type,
        receipt.response_body,
        receipt.model_revision,
        receipt.activity_cursor,
    )


def is_write_contention(error: Exception) -> bool:
    message = str(getattr(error, "orig", error)).lower()
    return any(
        token in message
        for token in (
            "database is locked",
            "database table is locked",
            "sqlite_busy",
            "deadlock",
            "could not serialize",
            "lock timeout",
            "lock not available",
        )
    )


async def _read_revision(session, workspace_id: int) -> int | None:
    value = await session.scalar(
        select(BranchWorkspaceModel.model_revision).where(
            BranchWorkspaceModel.id == workspace_id
        )
    )
    # 结束本次快照，下一次读取才能看到其他事务已提交的修订。
    await session.rollback()
    return value


async def resolve_write_contention(session, operation: OperationState):
    """把写入竞争映射为明确结果：版本已变则为冲突，否则是可重试的竞争。

    不在这里重试业务动作，也不把任意数据库错误当作冲突。
    """
    workspace_id = operation.claimed_workspace_id or operation.target_workspace_id
    expected = operation.expected_model_revision
    if workspace_id is None or expected is None:
        return ApplicationError(
            "write_contention",
            503,
            detail={"code": "write_contention", "retryable": True},
        )

    deadline = time.monotonic() + 5.0
    current = await _read_revision(session, workspace_id)
    while current == expected and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        current = await _read_revision(session, workspace_id)
    if current != expected:
        return _conflict(workspace_id, current if current is not None else expected)
    return ApplicationError(
        "write_contention",
        503,
        detail={
            "code": "write_contention",
            "workspace_id": workspace_id,
            "current_model_revision": expected,
            "retryable": True,
        },
    )


async def await_keyed_convergence(session, operation: OperationState) -> None:
    """同键并发的失败方在有限窗口内等待已成功方的回执。

    命中且载荷一致则返回原始结果（含首次提交的版本元数据）；载荷不同则明确冲突。
    这里不重试业务动作，只收敛同一次逻辑动作的重复发送。
    """
    if operation.idempotency_key is None:
        return
    deadline = time.monotonic() + 5.0
    while True:
        receipt = await find_receipt(session, operation)
        if receipt is not None:
            snapshot = (
                receipt.request_hash,
                receipt.response_status,
                receipt.response_media_type,
                receipt.response_body,
                receipt.model_revision,
                receipt.activity_cursor,
            )
            await session.rollback()
            if snapshot[0] != operation.request_hash:
                raise conflict_from_replay(operation.operation_id)
            raise OperationReplay(
                snapshot[1],
                snapshot[2],
                snapshot[3],
                snapshot[4],
                snapshot[5],
            )
        await session.rollback()
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(0.05)


_ACTION_AUTHORIZERS: dict[str, object] = {}


def register_action_authorizer(operation_id: str, authorizer) -> None:
    """注册传输无关的动作当前授权实现（HTTP 与非 HTTP 共用同一份）。"""
    _ACTION_AUTHORIZERS[operation_id] = authorizer


_LIFECYCLE_ACTIONS = {"branch.rename", "branch.delete"}


async def apply_action_authorization(session, operation_id, target, actor_user_id) -> None:
    """在回放之前执行已注册的当前授权；未注册的动作保持原授权路径。"""
    authorizer = _ACTION_AUTHORIZERS.get(operation_id)
    if authorizer is None and operation_id in _LIFECYCLE_ACTIONS:
        # 版本模块导入时注册其现行权限规则，确保非 HTTP 入口与 HTTP 使用同一实现。
        from backend.api.modules.version_control import public as _version_public  # noqa: F401

        authorizer = _ACTION_AUTHORIZERS.get(operation_id)
    if authorizer is not None:
        await authorizer(session, target, actor_user_id)


async def prepare_application_operation(
    session,
    *,
    action: str,
    actor_user_id: int | None,
    project_public_id: str | None = None,
    branch_ref: str | None = None,
    payload: Mapping[str, Any] | None = None,
    resources: Mapping[str, Any] | None = None,
    expected_model_revision: int | None = None,
    idempotency_key: str | None = None,
    write_basis: str = WRITE_BASIS_USER,
    resource_scope: str | None = None,
) -> OperationState:
    """非 HTTP 入口登记业务动作。

    用户动作必须使用已登记的动作码：资源范围、业务载荷与当前权限由共同合同解析，
    与 HTTP 入口得到相同摘要；命中成功回执时在执行业务之前返回原结果。
    初始化/系统写入必须显式声明依据，可提供稳定的 ``resource_scope``。
    """
    from backend.application.actions import ACTIONS, unsupported_action

    if write_basis != WRITE_BASIS_USER:
        scope = resource_scope or ""
        operation = OperationState(
            method="POST",
            path=action,
            operation_id=action,
            resource_scope=scope,
            scope_resolved=True,
            payload=dict(payload or {}),
            idempotency_key=idempotency_key,
            expected_model_revision=expected_model_revision,
            actor_user_id=actor_user_id,
            branch_ref=branch_ref,
            scope_project_id=project_public_id,
            write_basis=write_basis,
        )
        operation.request_hash = compute_request_hash(
            action, scope, operation.payload, expected_model_revision
        )
        return attach_operation(session, operation)

    spec = ACTIONS.get(action)
    if spec is None:
        raise unsupported_action(action)
    if actor_user_id is None:
        raise ApplicationError("authentication_required", 401)

    path_params: dict[str, Any] = {}
    if project_public_id is not None:
        path_params["project_id"] = project_public_id
    path_params.update(resources or {})
    inputs: dict[str, Any] = {
        "path": path_params,
        "query": {"branch": branch_ref} if branch_ref else {},
        "body": dict(payload or {}),
    }
    inputs["payload"] = spec.business_payload(inputs)
    target = await spec.resolve(session, actor_user_id, inputs)
    # 回放之前完成当前动作授权，与 HTTP 入口调用同一份实现。
    await apply_action_authorization(session, spec.operation_id, target, actor_user_id)

    operation = OperationState(
        method="POST",
        path=spec.operation_id,
        operation_id=spec.operation_id,
        resource_scope=target.resource_scope,
        scope_resolved=True,
        payload=inputs["payload"],
        idempotency_key=idempotency_key,
        expected_model_revision=expected_model_revision,
        actor_user_id=actor_user_id,
        branch_ref=target.branch_ref or branch_ref,
        scope_project_id=target.project_public_id,
        target_workspace_id=target.workspace_id,
        write_basis=write_basis,
    )
    operation.request_hash = compute_request_hash(
        spec.operation_id,
        target.resource_scope,
        operation.payload,
        expected_model_revision,
    )
    attach_operation(session, operation)
    if idempotency_key is not None:
        await replay_if_recorded(session, operation)
    return operation
