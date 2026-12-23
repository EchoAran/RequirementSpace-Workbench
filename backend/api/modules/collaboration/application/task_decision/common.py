import sqlalchemy as sa

from backend.application.errors import ApplicationError
from backend.database.model import (
    BranchWorkspaceModel,
    CollaborationTaskModel,
    NotificationModel,
    RequirementBranchModel,
)


async def _load_decidable_task(
    session,
    project_id: int,
    task_id: int,
    user_id: int,
    is_admin_or_owner: bool,
    current_role: str | None = None,
) -> tuple[CollaborationTaskModel, bool]:
    task = await session.get(CollaborationTaskModel, task_id)
    if not task or task.project_id != project_id:
        raise ApplicationError(
            "task_not_found",
            404,
            detail="Task not found in this project.",
        )
    if task.status != "open":
        raise ApplicationError(
            "task_not_open",
            400,
            detail=f"Cannot decide on a task in {task.status} status.",
        )
    is_assignee = task.assigned_to_user_id == user_id
    if not is_assignee and not is_admin_or_owner:
        raise ApplicationError(
            "task_permission_denied",
            403,
            detail=(
                "Only the assignee or a project admin/owner can decide "
                "on this task."
            ),
        )
    # reviewer 可处理本人获指派任务；撤权或降为 viewer 后立即失去决定权。
    if (
        current_role is not None
        and is_assignee
        and current_role
        not in {
            "owner",
            "admin",
            "editor",
            "reviewer",
        }
    ):
        raise ApplicationError(
            "task_permission_denied",
            403,
            detail="Current project role cannot decide this task.",
        )
    task_workspace_id = getattr(task, "workspace_id", None)
    branch = None
    if task_workspace_id is not None:
        branch = await session.scalar(
            sa.select(RequirementBranchModel)
            .join(
                BranchWorkspaceModel,
                BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
            )
            .where(BranchWorkspaceModel.id == task_workspace_id)
        )
        if branch is None:
            raise ApplicationError(
                "task_target_not_found",
                409,
                detail="Task target workspace is no longer available.",
            )
        if branch.name == "main" or branch.is_protected:
            raise ApplicationError(
                "confirmation_requires_working_branch",
                409,
                detail={
                    "code": "confirmation_requires_working_branch",
                    "branch": branch.public_id,
                    "branch_name": branch.name,
                },
            )
    return task, is_assignee


async def _record_task_decision(
    audit_service,
    session,
    project_id: int,
    task,
    action_type: str,
    acted_as_admin: bool,
    note: str | None,
) -> None:
    payload = {
        "acted_as_admin": acted_as_admin,
        "decision_note": note,
    }
    if getattr(task, "task_type", None) in {"confirm_node", "confirm_nodes"}:
        payload.update(
            {
                "original_assignee_user_id": task.assigned_to_user_id,
                "decided_by_user_id": getattr(
                    task, "completed_by_user_id", None
                ),
                "decision_source": getattr(task, "decision_source", None),
            }
        )
    await audit_service.record(
        session=session,
        project_id=project_id,
        action_type=action_type,
        summary=action_type,
        target_type="task",
        target_id=task.id,
        task_id=task.id,
        payload=payload,
    )


def _add_decision_notification(
    session,
    task,
    project_id: int,
    notification_kind: str,
    decision: str,
) -> None:
    result_key = "Approved" if decision == "approve" else "Rejected"
    session.add(
        NotificationModel(
            recipient_user_id=task.created_by_user_id,
            project_id=project_id,
            task_id=task.id,
            event_type="task_decided",
            title=(
                f"collaboration.notifications."
                f"{notification_kind}{result_key}.title"
            ),
            body=(
                f"collaboration.notifications."
                f"{notification_kind}{result_key}.body"
            ),
        )
    )
