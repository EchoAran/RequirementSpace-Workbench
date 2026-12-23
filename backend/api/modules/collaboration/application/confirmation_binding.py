"""A05 确认绑定与已完成决定记录。

绑定唯一标识一个工作区中某个逻辑对象当前生效的确认决定；历史 CollaborationTask
不被覆盖。内容指纹由 confirmation_fingerprint 计算，物理 ID 变化不影响逻辑身份。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa

from backend.core.actor_context import ActorContext
from backend.database.model import (
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    ConfirmationStatus,
    RequirementBranchModel,
)
from backend.services.audit_service import AuditService

from .confirmation_fingerprint import (
    CONFIRMATION_KINDS,
    build_fingerprint,
    load_node_by_identity,
    load_node_by_physical_id,
)

audit_service = AuditService()


def _audit_actor(actor_id: int | None) -> ActorContext | None:
    if actor_id is None:
        return None
    return ActorContext.user(actor_id)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def new_public_ref() -> str:
    return f"task_{uuid.uuid4().hex}"


async def current_revision(session, workspace_id: int) -> int | None:
    return await session.scalar(
        sa.select(BranchWorkspaceModel.model_revision).where(
            BranchWorkspaceModel.id == workspace_id
        )
    )


async def workspace_branch(
    session, workspace_id: int
) -> tuple[int, str | None] | None:
    row = (
        await session.execute(
            sa.select(
                BranchWorkspaceModel.id,
                RequirementBranchModel.public_id,
            )
            .join(
                RequirementBranchModel,
                RequirementBranchModel.id == BranchWorkspaceModel.branch_id,
            )
            .where(BranchWorkspaceModel.id == workspace_id)
        )
    ).one_or_none()
    if row is None:
        return None
    return int(row[0]), row[1]


async def get_binding(
    session,
    *,
    workspace_id: int,
    kind: str,
    logical_uuid: str,
) -> ConfirmationBindingModel | None:
    return await session.scalar(
        sa.select(ConfirmationBindingModel).where(
            ConfirmationBindingModel.workspace_id == workspace_id,
            ConfirmationBindingModel.kind == kind,
            ConfirmationBindingModel.logical_uuid == logical_uuid,
        )
    )


async def resolve_task_node(session, task: CollaborationTaskModel):
    """按任务记录的逻辑身份定位对象；物理 ID 仅作为旧任务回退。"""
    if task.workspace_id is not None and task.target_logical_uuid:
        node = await load_node_by_identity(
            session,
            project_id=task.project_id,
            kind=task.target_type,
            workspace_id=task.workspace_id,
            logical_uuid=task.target_logical_uuid,
        )
        if node is not None:
            return node
    if task.target_type and task.target_id:
        try:
            node_id = int(task.target_id)
        except (TypeError, ValueError):
            return None
        node = await load_node_by_physical_id(
            session,
            project_id=task.project_id,
            kind=task.target_type,
            node_id=node_id,
        )
        if node is not None:
            return node
    return None


async def clear_binding(
    session,
    *,
    project_id: int,
    workspace_id: int,
    kind: str,
    logical_uuid: str,
    reason: str,
    actor_id: int | None = None,
) -> ConfirmationBindingModel | None:
    binding = await get_binding(
        session,
        workspace_id=workspace_id,
        kind=kind,
        logical_uuid=logical_uuid,
    )
    if binding is None:
        return None
    await session.delete(binding)
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="confirmation_binding_invalidated",
        summary="confirmation_binding_invalidated",
        target_type=kind,
        target_id=logical_uuid,
        actor=_audit_actor(actor_id),
        payload={
            "logical_uuid": logical_uuid,
            "workspace_id": workspace_id,
            "previous_task_id": binding.task_id,
            "reason": reason,
        },
    )
    return binding


async def _bind_decision(
    session,
    *,
    project_id: int,
    workspace_id: int,
    kind: str,
    logical_uuid: str,
    content_hash: str,
    task_id: int,
) -> ConfirmationBindingModel:
    binding = await get_binding(
        session,
        workspace_id=workspace_id,
        kind=kind,
        logical_uuid=logical_uuid,
    )
    if binding is None:
        binding = ConfirmationBindingModel(
            project_id=project_id,
            workspace_id=workspace_id,
            kind=kind,
            logical_uuid=logical_uuid,
            content_hash=content_hash,
            task_id=task_id,
        )
        session.add(binding)
    else:
        binding.project_id = project_id
        binding.content_hash = content_hash
        binding.task_id = task_id
    await session.flush()
    return binding


def _task_matches_target(
    task: CollaborationTaskModel,
    *,
    workspace_id: int | None,
    kind: str,
    logical_uuid: str | None,
    node_id: int | None,
) -> bool:
    """单项、批量和直接确认共用同一目标匹配规则。"""
    if task.task_type == "confirm_node" and task.target_type:
        if task.target_type != kind:
            return False
        if task.workspace_id is not None and workspace_id is not None:
            if task.workspace_id != workspace_id:
                return False
        if logical_uuid and task.target_logical_uuid == logical_uuid:
            return True
        return node_id is not None and task.target_id == str(node_id)
    if task.task_type == "confirm_nodes" and isinstance(task.targets, list):
        for target in task.targets:
            if not isinstance(target, dict):
                continue
            if target.get("node_kind") != kind:
                continue
            target_workspace = target.get("workspace_id") or task.workspace_id
            if (
                target_workspace is not None
                and workspace_id is not None
                and target_workspace != workspace_id
            ):
                continue
            if logical_uuid and target.get("logical_uuid") == logical_uuid:
                return True
            if node_id is not None and target.get("node_id") == node_id:
                return True
    return False


async def supersede_open_tasks(
    session,
    *,
    project_id: int,
    workspace_id: int | None,
    kind: str,
    logical_uuid: str | None,
    node_id: int | None,
    reason: str,
    actor_id: int | None = None,
    excluding_task_id: int | None = None,
) -> list[int]:
    tasks = (
        await session.execute(
            sa.select(CollaborationTaskModel).where(
                CollaborationTaskModel.project_id == project_id,
                CollaborationTaskModel.status == "open",
                CollaborationTaskModel.task_type.in_(
                    ["confirm_node", "confirm_nodes"]
                ),
            )
        )
    ).scalars().all()
    superseded = []
    for task in tasks:
        if excluding_task_id is not None and task.id == excluding_task_id:
            continue
        if not _task_matches_target(
            task,
            workspace_id=workspace_id,
            kind=kind,
            logical_uuid=logical_uuid,
            node_id=node_id,
        ):
            continue
        task.status = "superseded"
        task.completed_at = utc_now()
        task.decision_note = task.decision_note or "任务已被新的确认或指派替代"
        task.decision_source = (
            getattr(task, "decision_source", None) or "superseded"
        )
        superseded.append(task.id)
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="task_superseded",
            summary="task_superseded",
            target_type="task",
            target_id=task.id,
            task_id=task.id,
            actor=_audit_actor(actor_id),
            payload={
                "reason": reason,
                "kind": kind,
                "logical_uuid": logical_uuid,
                "node_id": node_id,
            },
        )
    return superseded


async def record_direct_confirmation(
    session,
    *,
    project_id: int,
    workspace_id: int,
    kind: str,
    node,
    actor_id: int,
) -> CollaborationTaskModel:
    """直接确认：生成一条已完成决定记录，并建立当前绑定；不要求开放待办。"""
    projection, content_hash = await build_fingerprint(session, kind, node)
    branch = await workspace_branch(session, workspace_id)
    branch_public_id = branch[1] if branch else None
    revision = await current_revision(session, workspace_id)
    task = CollaborationTaskModel(
        project_id=project_id,
        task_type="confirm_node",
        public_ref=new_public_ref(),
        workspace_id=workspace_id,
        branch_public_id=branch_public_id,
        target_type=kind,
        target_id=str(node.id),
        target_logical_uuid=node.logical_uuid,
        model_revision=revision,
        title="collaboration.taskTitles.directConfirmation",
        status="done",
        priority="normal",
        created_by_user_id=actor_id,
        assigned_to_user_id=actor_id,
        completed_by_user_id=actor_id,
        decision_source="direct",
        content_snapshot=projection,
        content_hash=content_hash,
        completed_at=utc_now(),
    )
    session.add(task)
    await session.flush()

    await supersede_open_tasks(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        kind=kind,
        logical_uuid=node.logical_uuid,
        node_id=node.id,
        reason="direct_confirmation",
        actor_id=actor_id,
        excluding_task_id=task.id,
    )
    if workspace_id is not None:
        await _bind_decision(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            kind=kind,
            logical_uuid=node.logical_uuid,
            content_hash=content_hash,
            task_id=task.id,
        )
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="confirmation_decision_recorded",
        summary="direct_confirmation",
        target_type=kind,
        target_id=node.id,
        task_id=task.id,
        actor=_audit_actor(actor_id),
        payload={
            "source": "direct",
            "logical_uuid": node.logical_uuid,
            "workspace_id": workspace_id,
            "content_hash": content_hash,
        },
    )
    return task


async def complete_task_decision(
    session,
    *,
    task: CollaborationTaskModel,
    project_id: int,
    workspace_id: int,
    kind: str,
    node,
    user_id: int,
    decision: str,
    note: str | None,
    acted_as_admin: bool,
) -> None:
    projection, content_hash = await build_fingerprint(session, kind, node)
    task.completed_at = utc_now()
    task.decision_note = note
    task.completed_by_user_id = user_id
    task.workspace_id = workspace_id
    task.target_logical_uuid = getattr(node, "logical_uuid", None)
    task.model_revision = (
        await current_revision(session, workspace_id)
        if workspace_id is not None
        else None
    )
    task.decision_source = (
        "admin_proxy"
        if acted_as_admin
        else getattr(task, "decision_source", None) or "assignee"
    )
    if decision == "approve":
        task.status = "done"
        task.content_snapshot = projection
        task.content_hash = content_hash
        if workspace_id is not None:
            await _bind_decision(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=kind,
                logical_uuid=node.logical_uuid,
                content_hash=content_hash,
                task_id=task.id,
            )
    else:
        task.status = "rejected"
        if workspace_id is not None:
            await clear_binding(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=kind,
                logical_uuid=node.logical_uuid,
                reason="task_rejected",
                actor_id=user_id,
            )
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="confirmation_decision_recorded",
        summary=task.decision_source,
        target_type=kind,
        target_id=node.id,
        task_id=task.id,
        actor=_audit_actor(user_id),
        payload={
            "source": task.decision_source,
            "decision": decision,
            "original_assignee_user_id": task.assigned_to_user_id,
            "decided_by_user_id": user_id,
            "logical_uuid": node.logical_uuid,
            "workspace_id": workspace_id,
            "content_hash": task.content_hash,
        },
    )


async def complete_batch_task_decision(
    session,
    *,
    task: CollaborationTaskModel,
    project_id: int,
    workspace_id: int,
    targets: list[dict],
    user_id: int,
    decision: str,
    note: str | None,
    acted_as_admin: bool,
) -> None:
    """批量任务一次完成；每项按自己的逻辑身份与指纹建立绑定。"""
    task.completed_at = utc_now()
    task.decision_note = note
    task.completed_by_user_id = user_id
    task.workspace_id = workspace_id
    task.model_revision = (
        await current_revision(session, workspace_id)
        if workspace_id is not None
        else None
    )
    task.decision_source = (
        "admin_proxy"
        if acted_as_admin
        else getattr(task, "decision_source", None) or "assignee"
    )
    task.status = "done" if decision == "approve" else "rejected"
    for target in targets:
        if workspace_id is None:
            continue
        if decision == "approve":
            await _bind_decision(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=target["kind"],
                logical_uuid=target["logical_uuid"],
                content_hash=target["content_hash"],
                task_id=task.id,
            )
        else:
            await clear_binding(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=target["kind"],
                logical_uuid=target["logical_uuid"],
                reason="task_rejected",
                actor_id=user_id,
            )
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="confirmation_decision_recorded",
        summary=task.decision_source,
        target_type="task",
        target_id=task.id,
        task_id=task.id,
        actor=_audit_actor(user_id),
        payload={
            "source": task.decision_source,
            "decision": decision,
            "original_assignee_user_id": task.assigned_to_user_id,
            "decided_by_user_id": user_id,
            "workspace_id": workspace_id,
            "targets": [
                {
                    "kind": target["kind"],
                    "logical_uuid": target["logical_uuid"],
                    "content_hash": target["content_hash"],
                }
                for target in targets
            ],
        },
    )


async def _stale_open_task_reason(session, task: CollaborationTaskModel) -> str | None:
    if task.task_type == "confirm_nodes" and isinstance(task.targets, list):
        for target in task.targets:
            if not isinstance(target, dict):
                continue
            kind = target.get("node_kind")
            if kind not in CONFIRMATION_KINDS:
                continue
            workspace_id = target.get("workspace_id") or task.workspace_id
            node = None
            if workspace_id is not None and target.get("logical_uuid"):
                node = await load_node_by_identity(
                    session,
                    project_id=task.project_id,
                    kind=kind,
                    workspace_id=workspace_id,
                    logical_uuid=target.get("logical_uuid"),
                    node_id=target.get("node_id"),
                )
            if node is None and target.get("node_id"):
                node = await load_node_by_physical_id(
                    session,
                    project_id=task.project_id,
                    kind=kind,
                    node_id=int(target["node_id"]),
                )
            if node is None:
                return "target_deleted"
            _projection, current_hash = await build_fingerprint(
                session, kind, node
            )
            if current_hash != target.get("hash"):
                return "content_changed"
        return None
    if task.task_type != "confirm_node" or not task.target_type:
        return None
    if task.target_type not in CONFIRMATION_KINDS:
        return None
    node = await resolve_task_node(session, task)
    if node is None:
        return "target_deleted"
    _projection, current_hash = await build_fingerprint(
        session, task.target_type, node
    )
    if task.content_hash and current_hash != task.content_hash:
        return "content_changed"
    return None


async def invalidate_stale_open_tasks(
    session,
    *,
    project_id: int,
    workspace_id: int,
    actor_id: int | None = None,
) -> list[dict]:
    """同一修改事务内检查开放任务；即使对象还没有 binding 也必须失效。"""
    tasks = (
        await session.execute(
            sa.select(CollaborationTaskModel).where(
                CollaborationTaskModel.project_id == project_id,
                CollaborationTaskModel.status == "open",
                CollaborationTaskModel.task_type.in_(
                    ["confirm_node", "confirm_nodes"]
                ),
                sa.or_(
                    CollaborationTaskModel.workspace_id == workspace_id,
                    CollaborationTaskModel.workspace_id.is_(None),
                ),
            )
        )
    ).scalars().all()
    invalidated = []
    for task in tasks:
        reason = await _stale_open_task_reason(session, task)
        if reason is None:
            continue
        task.status = "superseded"
        task.completed_at = utc_now()
        task.decision_note = task.decision_note or "内容已变更，任务自动失效"
        task.decision_source = (
            getattr(task, "decision_source", None) or "superseded"
        )
        invalidated.append({"task_id": task.id, "reason": reason})
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="task_superseded",
            summary="task_superseded",
            target_type="task",
            target_id=task.id,
            task_id=task.id,
            actor=_audit_actor(actor_id),
            payload={"reason": reason},
        )
    if invalidated:
        await session.flush()
    return invalidated


async def invalidate_stale_confirmations(
    session,
    *,
    project_id: int,
    workspace_id: int,
    actor_id: int | None = None,
) -> list[dict]:
    """重新计算本工作区所有绑定的指纹，只失效真实变化的对象。"""
    bindings = (
        await session.execute(
            sa.select(ConfirmationBindingModel).where(
                ConfirmationBindingModel.project_id == project_id,
                ConfirmationBindingModel.workspace_id == workspace_id,
            )
        )
    ).scalars().all()
    invalidated = []
    for binding in bindings:
        node = await load_node_by_identity(
            session,
            project_id=project_id,
            kind=binding.kind,
            workspace_id=workspace_id,
            logical_uuid=binding.logical_uuid,
        )
        if node is None:
            await clear_binding(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=binding.kind,
                logical_uuid=binding.logical_uuid,
                reason="target_deleted",
                actor_id=actor_id,
            )
            await supersede_open_tasks(
                session,
                project_id=project_id,
                workspace_id=workspace_id,
                kind=binding.kind,
                logical_uuid=binding.logical_uuid,
                node_id=None,
                reason="target_deleted",
                actor_id=actor_id,
            )
            invalidated.append(
                {"kind": binding.kind, "logical_uuid": binding.logical_uuid, "reason": "target_deleted"}
            )
            continue
        _projection, current_hash = await build_fingerprint(
            session, binding.kind, node
        )
        if current_hash == binding.content_hash:
            continue
        await clear_binding(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            kind=binding.kind,
            logical_uuid=binding.logical_uuid,
            reason="content_changed",
            actor_id=actor_id,
        )
        if node.confirmation_status == ConfirmationStatus.CONFIRMED.value:
            node.confirmation_status = ConfirmationStatus.NEEDS_CONFIRMATION.value
        await supersede_open_tasks(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            kind=binding.kind,
            logical_uuid=binding.logical_uuid,
            node_id=node.id,
            reason="content_changed",
            actor_id=actor_id,
        )
        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="update_confirmation_status",
            summary="confirmation_binding_invalidated",
            target_type=binding.kind,
            target_id=node.id,
            actor=_audit_actor(actor_id),
            diff={
                "confirmation_status": {
                    "before": ConfirmationStatus.CONFIRMED.value,
                    "after": ConfirmationStatus.NEEDS_CONFIRMATION.value,
                }
            },
            payload={"reason": "content_changed"},
        )
        invalidated.append(
            {"kind": binding.kind, "logical_uuid": binding.logical_uuid, "reason": "content_changed"}
        )
    if invalidated:
        await session.flush()
    return invalidated


async def mark_needs_confirmation_and_invalidate(
    session,
    *,
    project_id: int,
    workspace_id: int,
    kind: str,
    node,
    actor_id: int,
    reason: str,
) -> None:
    if node.confirmation_status == ConfirmationStatus.CONFIRMED.value:
        node.confirmation_status = ConfirmationStatus.NEEDS_CONFIRMATION.value
    await clear_binding(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        kind=kind,
        logical_uuid=node.logical_uuid,
        reason=reason,
        actor_id=actor_id,
    )
