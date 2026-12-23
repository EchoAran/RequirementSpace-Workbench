"""Shared read queries for account-wide and single-project task views.

Both the HTTP task routes and the MCP adapter use these application functions;
authorization (member/project/branch) remains at the callers' shared A08 entry.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import selectinload

from backend.api.modules.collaboration.application.confirmation_binding import (
    resolve_task_node,
)
from backend.api.modules.collaboration.application.confirmation_fingerprint import (
    build_fingerprint,
    load_node_by_identity,
    load_node_by_physical_id,
)
from backend.api.modules.collaboration.application.task_creation_helpers import (
    resolve_task_workspace,
)
from backend.api.modules.collaboration.schemas.tasks import TaskResponse
from backend.api.modules.optimistic_lock.public import KIND_TO_MODEL
from backend.database.model import (
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ProjectModel,
    RequirementBranchModel,
    UserModel,
)


def build_my_task_conditions(
    *,
    user_id: int,
    role: str | None,
    status: str | None,
    task_type: str | None,
) -> list:
    if role == "creator":
        conditions = [CollaborationTaskModel.created_by_user_id == user_id]
    elif role == "both":
        conditions = [
            sa.or_(
                CollaborationTaskModel.assigned_to_user_id == user_id,
                CollaborationTaskModel.created_by_user_id == user_id,
            )
        ]
    else:
        conditions = [CollaborationTaskModel.assigned_to_user_id == user_id]
    if status:
        conditions.append(CollaborationTaskModel.status.in_(status.split(",")))
    if task_type:
        conditions.append(CollaborationTaskModel.task_type == task_type)
    return conditions


async def resolve_task_project_id(session, project_public_id: str) -> int | None:
    project = await session.scalar(
        sa.select(ProjectModel).where(ProjectModel.public_id == project_public_id)
    )
    return project.id if project else None


def build_my_tasks_query(conditions: list, *, offset: int | None, limit: int | None):
    query = (
        sa.select(CollaborationTaskModel)
        .where(sa.and_(*conditions))
        .options(
            selectinload(CollaborationTaskModel.creator),
            selectinload(CollaborationTaskModel.assignee),
        )
        .order_by(CollaborationTaskModel.created_at.desc())
    )
    if offset is not None:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    return query


async def load_task_projects(session, tasks: list) -> dict:
    project_ids = list({task.project_id for task in tasks})
    if not project_ids:
        return {}
    statement = sa.select(ProjectModel).where(ProjectModel.id.in_(project_ids))
    result = await session.execute(statement)
    return {project.id: project for project in result.scalars().all()}


async def task_workspace_summary(
    session, task: CollaborationTaskModel
) -> tuple[str | None, int | None]:
    workspace_id = task.workspace_id
    if workspace_id is None:
        workspace_id, _ = await resolve_task_workspace(
            session, task, strict=False
        )
    if workspace_id is None:
        return None, None
    workspace = await session.get(BranchWorkspaceModel, workspace_id)
    if workspace is None:
        return None, None
    branch_name = await session.scalar(
        sa.select(RequirementBranchModel.name).where(
            RequirementBranchModel.id == workspace.branch_id
        )
    )
    if branch_name is None:
        return None, None
    return branch_name, workspace.model_revision


async def build_task_response(
    session, task: CollaborationTaskModel
) -> TaskResponse:
    creator_email = await session.scalar(
        sa.select(UserModel.email).where(UserModel.id == task.created_by_user_id)
    )
    assignee_email = await session.scalar(
        sa.select(UserModel.email).where(UserModel.id == task.assigned_to_user_id)
    )
    workspace_branch, model_revision = await task_workspace_summary(session, task)

    node_name = None
    content_changed = False

    if task.status == "open":
        if task.task_type == "confirm_nodes" and task.targets:
            for target in task.targets:
                node = None
                workspace_id = target.get("workspace_id") or task.workspace_id
                if workspace_id is not None and target.get("logical_uuid"):
                    node = await load_node_by_identity(
                        session,
                        project_id=task.project_id,
                        kind=target["node_kind"],
                        workspace_id=workspace_id,
                        logical_uuid=target["logical_uuid"],
                        node_id=target.get("node_id"),
                    )
                if node is None:
                    content_changed = True
                    break
                _projection, current_hash = await build_fingerprint(
                    session, target["node_kind"], node
                )
                if current_hash != target["hash"]:
                    content_changed = True
                    break
        else:
            node = await resolve_task_node(session, task)
            if node is None:
                content_changed = True
            else:
                _projection, current_hash = await build_fingerprint(
                    session, task.target_type, node
                )
                if task.content_hash and current_hash != task.content_hash:
                    content_changed = True

    if task.target_type and task.target_id:
        node = await resolve_task_node(session, task)
        if node is None:
            try:
                node = await load_node_by_physical_id(
                    session,
                    project_id=task.project_id,
                    kind=task.target_type,
                    node_id=int(task.target_id),
                )
            except (TypeError, ValueError):
                node = None
        if node is not None:
            node_name = getattr(node, "name", None)
    elif task.task_type == "confirm_nodes" and task.targets:
        node_names = []
        for target in task.targets[:3]:
            model_cls = KIND_TO_MODEL.get(target["node_kind"].lower())
            workspace_id = target.get("workspace_id") or task.workspace_id
            node = None
            if model_cls and workspace_id is not None:
                node = await load_node_by_identity(
                    session,
                    project_id=task.project_id,
                    kind=target["node_kind"],
                    workspace_id=workspace_id,
                    logical_uuid=target.get("logical_uuid"),
                    node_id=target.get("node_id"),
                )
            if node is None and target.get("node_id"):
                try:
                    node = await load_node_by_physical_id(
                        session,
                        project_id=task.project_id,
                        kind=target["node_kind"],
                        node_id=int(target["node_id"]),
                    )
                except (TypeError, ValueError):
                    node = None
            if node is not None and getattr(node, "name", None):
                node_names.append(node.name)
        if node_names:
            node_name = ", ".join(node_names)
            if len(task.targets) > 3:
                node_name += f" +{len(task.targets) - 3}"

    completed_by_email = None
    if task.completed_by_user_id is not None:
        completed_by_email = await session.scalar(
            sa.select(UserModel.email).where(
                UserModel.id == task.completed_by_user_id
            )
        )

    return TaskResponse(
        id=task.id,
        project_id=task.project_id,
        task_type=task.task_type,
        public_ref=task.stable_public_ref,
        title=task.title,
        description=task.description,
        target_type=task.target_type,
        target_id=task.target_id,
        targets=task.targets,
        status=task.status,
        priority=task.priority,
        created_by_user_id=task.created_by_user_id,
        assigned_to_user_id=task.assigned_to_user_id,
        content_snapshot=task.content_snapshot,
        content_hash=task.content_hash,
        target_logical_uuid=task.target_logical_uuid,
        decision_note=task.decision_note,
        decision_source=task.decision_source,
        completed_by_user_id=task.completed_by_user_id,
        completed_by_email=completed_by_email,
        due_at=task.due_at,
        completed_at=task.completed_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        creator_email=creator_email,
        assignee_email=assignee_email,
        node_name=node_name,
        content_changed=content_changed,
        workspace_branch=workspace_branch,
        model_revision=model_revision,
    )


async def list_account_tasks(
    session,
    *,
    user_id: int,
    role: str | None = None,
    status: str | None = None,
    task_type: str | None = None,
    project_public_id: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> tuple[list, dict]:
    conditions = build_my_task_conditions(
        user_id=user_id,
        role=role,
        status=status,
        task_type=task_type,
    )
    if project_public_id:
        project_id = await resolve_task_project_id(session, project_public_id)
        if project_id is None:
            return [], {}
        conditions.append(CollaborationTaskModel.project_id == project_id)
    query = build_my_tasks_query(conditions, offset=offset, limit=limit)
    tasks = (await session.execute(query)).scalars().all()
    return tasks, await load_task_projects(session, tasks)


async def list_project_tasks(
    session,
    *,
    project_id: int,
    workspace_id: int | None = None,
    status: str | None = None,
    task_type: str | None = None,
    assigned_to_user_id: int | None = None,
    created_by_user_id: int | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
) -> list:
    conditions = [CollaborationTaskModel.project_id == project_id]
    if workspace_id is not None:
        conditions.append(CollaborationTaskModel.workspace_id == workspace_id)
    if status:
        conditions.append(CollaborationTaskModel.status == status)
    if task_type:
        conditions.append(CollaborationTaskModel.task_type == task_type)
    if assigned_to_user_id:
        conditions.append(CollaborationTaskModel.assigned_to_user_id == assigned_to_user_id)
    if created_by_user_id:
        conditions.append(CollaborationTaskModel.created_by_user_id == created_by_user_id)
    if target_type:
        conditions.append(CollaborationTaskModel.target_type == target_type)
    if target_id:
        conditions.append(CollaborationTaskModel.target_id == target_id)
    query = (
        sa.select(CollaborationTaskModel)
        .where(sa.and_(*conditions))
        .options(
            selectinload(CollaborationTaskModel.creator),
            selectinload(CollaborationTaskModel.assignee),
        )
        .order_by(CollaborationTaskModel.created_at.desc())
    )
    return (await session.execute(query)).scalars().all()
