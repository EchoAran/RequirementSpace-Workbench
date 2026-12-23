from backend.application.errors import ApplicationError
from backend.database.model import ConfirmationStatus

from ..confirmation_binding import complete_task_decision, resolve_task_node
from ..confirmation_fingerprint import build_fingerprint
from .common import (
    _add_decision_notification,
    _record_task_decision,
)


async def _supersede_changed_single_task(
    session,
    task,
    project_id: int,
    note: str | None,
    audit_service,
    now,
) -> None:
    task.status = "superseded"
    task.completed_at = now()
    task.decision_note = note or "内容已变更，自动失效"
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
        payload={"reason": "content_hash_mismatch"},
    )
    # 任务失效必须在对客户端报冲突前持久化，属于该命令的显式分阶段提交。
    await session.commit()
    raise ApplicationError(
        "task_content_changed",
        409,
    )


async def _record_single_status_change(
    audit_service,
    session,
    project_id: int,
    task,
    old_status: str,
    new_status: str,
    reason: str,
) -> None:
    if old_status == new_status:
        return
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type="update_confirmation_status",
        summary=(
            f"更新 {task.target_type} 状态: {old_status} -> "
            f"{new_status} ({reason})"
        ),
        target_type=task.target_type,
        target_id=int(task.target_id),
        task_id=task.id,
        diff={
            "confirmation_status": {
                "before": old_status,
                "after": new_status,
            }
        },
    )


async def decide_single_task(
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
    node = await resolve_task_node(session, task)
    if node is None:
        await _supersede_changed_single_task(
            session,
            task,
            project_id,
            note,
            audit_service,
            now,
        )
    _projection, current_hash = await build_fingerprint(
        session, task.target_type, node
    )
    if task.content_hash and current_hash != task.content_hash:
        await _supersede_changed_single_task(
            session,
            task,
            project_id,
            note,
            audit_service,
            now,
        )

    acted_as_admin = not is_assignee and is_admin_or_owner
    if decision == "approve":
        new_status = ConfirmationStatus.CONFIRMED.value
        reason = "确认任务通过"
    elif decision == "reject":
        new_status = ConfirmationStatus.NEEDS_CONFIRMATION.value
        reason = "确认任务驳回"
    else:
        raise ApplicationError(
            "invalid_task_decision",
            400,
            detail="Invalid decision. Must be approve or reject.",
        )

    old_status = node.confirmation_status
    node.confirmation_status = new_status
    await complete_task_decision(
        session,
        task=task,
        project_id=project_id,
        workspace_id=getattr(task, "workspace_id", None),
        kind=task.target_type,
        node=node,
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
    await _record_single_status_change(
        audit_service,
        session,
        project_id,
        task,
        old_status,
        new_status,
        reason,
    )

    _add_decision_notification(
        session,
        task,
        project_id,
        "singleTask",
        decision,
    )
    return task
