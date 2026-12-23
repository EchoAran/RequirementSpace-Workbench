from backend.application.errors import ApplicationError
from backend.database.model import ConfirmationStatus

from ..confirmation_binding import (
    complete_batch_task_decision,
    load_node_by_identity,
)
from ..confirmation_fingerprint import (
    build_fingerprint,
    load_node_by_physical_id,
)
from .common import (
    _add_decision_notification,
    _record_task_decision,
)


async def _collect_batch_targets(session, task, snapshot_service):
    mismatches = []
    targets_to_update = []
    for target in task.targets:
        node_kind = target["node_kind"]
        workspace_id = target.get("workspace_id") or getattr(
            task, "workspace_id", None
        )
        logical_uuid = target.get("logical_uuid") or getattr(
            task, "target_logical_uuid", None
        )
        if workspace_id is None and not logical_uuid:
            try:
                snapshot = await snapshot_service.get_snapshot_and_hash(
                    session, node_kind, int(target["node_id"])
                )
            except (LookupError, ValueError):
                mismatches.append(
                    {
                        "node_kind": node_kind,
                        "node_id": target.get("node_id"),
                        "reason": "deleted",
                    }
                )
                continue
            if snapshot["hash"] != target["hash"]:
                mismatches.append(
                    {
                        "node_kind": node_kind,
                        "node_id": target.get("node_id"),
                        "reason": "content_changed",
                    }
                )
            else:
                targets_to_update.append(
                    {
                        "node": snapshot["node"],
                        "kind": node_kind,
                        "node_id": target.get("node_id"),
                        "logical_uuid": getattr(
                            snapshot["node"], "logical_uuid", None
                        ),
                        "projection": snapshot.get("snapshot", {}),
                        "content_hash": snapshot["hash"],
                    }
                )
            continue

        node = None
        if workspace_id is not None and logical_uuid:
            node = await load_node_by_identity(
                session,
                project_id=task.project_id,
                kind=node_kind,
                workspace_id=workspace_id,
                logical_uuid=logical_uuid,
                node_id=target.get("node_id"),
            )
        if node is None and workspace_id is not None and target.get("node_id"):
            node = await load_node_by_identity(
                session,
                project_id=task.project_id,
                kind=node_kind,
                workspace_id=workspace_id,
                node_id=int(target["node_id"]),
            )
        if node is None and target.get("node_id"):
            node = await load_node_by_physical_id(
                session,
                project_id=task.project_id,
                kind=node_kind,
                node_id=int(target["node_id"]),
            )
        if node is None:
            mismatches.append(
                {
                    "node_kind": node_kind,
                    "node_id": target.get("node_id"),
                    "reason": "deleted",
                }
            )
            continue
        projection, current_hash = await build_fingerprint(
            session, node_kind, node
        )
        if current_hash != target["hash"]:
            mismatches.append(
                {
                    "node_kind": node_kind,
                    "node_id": target.get("node_id"),
                    "reason": "content_changed",
                }
            )
        else:
            targets_to_update.append(
                {
                    "node": node,
                    "kind": node_kind,
                    "node_id": target.get("node_id"),
                    "logical_uuid": node.logical_uuid,
                    "projection": projection,
                    "content_hash": current_hash,
                }
            )
    return mismatches, targets_to_update


async def _supersede_changed_batch(
    session,
    task,
    project_id: int,
    note: str | None,
    mismatches: list[dict],
    audit_service,
    now,
) -> None:
    task.status = "superseded"
    task.completed_at = now()
    task.decision_note = (
        note or "批量任务中部分节点内容已变更，自动失效"
    )
    task.decision_source = (
        getattr(task, "decision_source", None) or "superseded"
    )
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="task_superseded",
        summary="task_superseded",
        target_type="task",
        target_id=task.id,
        task_id=task.id,
        payload={"mismatches": mismatches},
    )
    # 任务失效必须在对客户端报冲突前持久化，属于该命令的显式分阶段提交。
    await session.commit()
    raise ApplicationError(
        "task_content_changed",
        409,
        detail={
            "message": "task_content_changed",
            "mismatches": mismatches,
        },
    )


async def _record_batch_status_change(
    audit_service,
    session,
    project_id: int,
    task,
    node,
    node_kind: str,
    node_id: int,
    new_status: str,
    reason: str,
    assign_even_if_same: bool,
) -> None:
    old_status = node.confirmation_status
    if assign_even_if_same:
        node.confirmation_status = new_status
    if old_status == new_status:
        return
    if not assign_even_if_same:
        node.confirmation_status = new_status
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="update_confirmation_status",
        summary=(
            f"更新 {node_kind} 状态: {old_status} -> "
            f"{new_status} ({reason})"
        ),
        target_type=node_kind,
        target_id=node_id,
        task_id=task.id,
        diff={
            "confirmation_status": {
                "before": old_status,
                "after": new_status,
            }
        },
    )


async def _apply_batch_node_decision(
    audit_service,
    session,
    project_id: int,
    task,
    targets_to_update: list[dict],
    decision: str,
) -> None:
    if decision == "approve":
        new_status = ConfirmationStatus.CONFIRMED.value
        reason = "批量确认任务通过"
    else:
        new_status = ConfirmationStatus.NEEDS_CONFIRMATION.value
        reason = "批量确认任务驳回"
    for target in targets_to_update:
        await _record_batch_status_change(
            audit_service,
            session,
            project_id,
            task,
            target["node"],
            target["kind"],
            target["node_id"],
            new_status,
            reason,
            decision == "approve",
        )


async def decide_batch_task(
    session,
    task,
    project_id: int,
    is_assignee: bool,
    is_admin_or_owner: bool,
    decision: str,
    note: str | None,
    audit_service,
    snapshot_service,
    now,
    user_id: int,
):
    mismatches, targets_to_update = await _collect_batch_targets(
        session,
        task,
        snapshot_service,
    )
    if mismatches:
        await _supersede_changed_batch(
            session,
            task,
            project_id,
            note,
            mismatches,
            audit_service,
            now,
        )
    task.completed_at = now()
    task.decision_note = note
    if decision not in ("approve", "reject"):
        raise ApplicationError(
            "invalid_task_decision",
            400,
            detail="Invalid decision. Must be approve or reject.",
        )
    acted_as_admin = not is_assignee and is_admin_or_owner

    await _apply_batch_node_decision(
        audit_service,
        session,
        project_id,
        task,
        targets_to_update,
        decision,
    )
    workspace_id = getattr(task, "workspace_id", None) or (
        targets_to_update[0]["node"].workspace_id if targets_to_update else None
    )
    await complete_batch_task_decision(
        session,
        task=task,
        project_id=project_id,
        workspace_id=workspace_id,
        targets=targets_to_update,
        user_id=user_id,
        decision=decision,
        note=note,
        acted_as_admin=acted_as_admin,
    )
    await _record_task_decision(
        audit_service,
        session,
        project_id,
        task,
        "task_approved" if decision == "approve" else "task_rejected",
        acted_as_admin,
        note,
    )
    _add_decision_notification(
        session,
        task,
        project_id,
        "batchTask",
        decision,
    )
    return task
