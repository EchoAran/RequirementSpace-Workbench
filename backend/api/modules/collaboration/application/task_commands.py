"""Shared confirmation-task creation commands with complete HTTP responses."""

from __future__ import annotations

from datetime import datetime

from backend.api.modules.collaboration.application.task_read_service import (
    build_task_response,
)
from backend.api.modules.collaboration.application.task_service import TaskService
from backend.api.modules.collaboration.schemas.tasks import TaskResponse


async def create_confirmation_task_command(
    session,
    *,
    project_id: int,
    creator_id: int,
    node_kind: str,
    node_id: int,
    assigned_to_user_id: int,
    title: str | None = None,
    description: str | None = None,
    priority: str = "normal",
    due_at: datetime | None = None,
) -> TaskResponse:
    task = await TaskService().create_confirm_task(
        session=session,
        project_id=project_id,
        creator_id=creator_id,
        node_kind=node_kind,
        node_id=node_id,
        assigned_to_user_id=assigned_to_user_id,
        title=title,
        description=description,
        priority=priority,
        due_at=due_at,
    )
    await session.flush()
    return await build_task_response(session, task)


async def create_confirmation_tasks_batch_command(
    session,
    *,
    project_id: int,
    creator_id: int,
    targets: list[dict],
    assigned_to_user_id: int,
    title: str | None = None,
    description: str | None = None,
    priority: str = "normal",
    due_at: datetime | None = None,
) -> TaskResponse:
    task = await TaskService().create_batch_confirm_task(
        session=session,
        project_id=project_id,
        creator_id=creator_id,
        targets=targets,
        assigned_to_user_id=assigned_to_user_id,
        title=title,
        description=description,
        priority=priority,
        due_at=due_at,
    )
    await session.flush()
    return await build_task_response(session, task)


__all__ = [
    "create_confirmation_task_command",
    "create_confirmation_tasks_batch_command",
]
