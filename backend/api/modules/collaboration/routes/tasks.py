import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.project_access import require_project_editor, require_project_member
from backend.api.modules.collaboration.application.confirmation_binding import (
    resolve_task_node,
)
from backend.api.modules.collaboration.application.confirmation_fingerprint import (
    build_fingerprint,
    load_node_by_identity,
    load_node_by_physical_id,
)
from backend.api.modules.collaboration.application.confirmation_summary_query import (
    load_confirmation_summary,
)
from backend.api.modules.collaboration.application.task_creation_helpers import (
    resolve_task_workspace,
)
from backend.api.modules.collaboration.application.task_read_service import (
    list_account_tasks,
    list_project_tasks as read_project_tasks,
)
from backend.api.modules.collaboration.application.task_service import TaskService
from backend.api.modules.collaboration.application.task_commands import (
    create_confirmation_task_command,
    create_confirmation_tasks_batch_command,
)
from backend.api.modules.collaboration.schemas.tasks import (
    BatchTaskCreateRequest,
    ConfirmationSummaryResponse,
    TaskCreateRequest,
    TaskDecisionRequest,
    TaskResponse,
    UserTaskResponse,
)
from backend.api.modules.optimistic_lock.public import KIND_TO_MODEL, NodeSnapshotService
from backend.application.access import resolve_branch_access
from backend.database.database import get_session
from backend.database.model import (
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    ProjectMemberModel,
    ProjectModel,
    RequirementBranchModel,
    UserModel,
)

# 1. Project-scoped Tasks Router
router = APIRouter(
    prefix="/api/projects/{project_id}/tasks",
    tags=["project_tasks"],
)
snapshot_service = NodeSnapshotService()

# Project-scoped Summary Router
summary_router = APIRouter(
    prefix="/api/projects/{project_id}",
    tags=["project_confirmation"],
)

# 2. Me Tasks Router (global/user-scoped)
me_router = APIRouter(
    prefix="/api/me/tasks",
    tags=["user_tasks"],
)

task_service = TaskService()


async def _resolve_task_ref(
    session,
    project_id: int,
    task_ref: str,
) -> CollaborationTaskModel:
    task = None
    if task_ref.isdigit():
        task = await session.get(CollaborationTaskModel, int(task_ref))
    if task is None:
        task = await session.scalar(
            sa.select(CollaborationTaskModel).where(
                CollaborationTaskModel.project_id == project_id,
                CollaborationTaskModel.public_ref == task_ref,
            )
        )
    if task is None or task.project_id != project_id:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


async def _task_workspace(session, task: CollaborationTaskModel) -> tuple[str | None, int | None]:
    """任务实际写入的分支与读取时修订；跨工作区任务不归一到任何一支。"""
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


async def _map_task(session, task: CollaborationTaskModel) -> TaskResponse:
    creator_email = task.creator.email if task.creator else None
    assignee_email = task.assignee.email if task.assignee else None
    workspace_branch, model_revision = await _task_workspace(session, task)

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


@router.post("/confirm-node", response_model=TaskResponse)
async def create_confirm_node_task(
    project_id: str,
    req: TaskCreateRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_editor),
):
    return await create_confirmation_task_command(
        session=session,
        project_id=owned_project.id,
        creator_id=current_user.id,
        node_kind=req.node_kind,
        node_id=req.node_id,
        assigned_to_user_id=req.assigned_to_user_id,
        title=req.title,
        description=req.description,
        priority=req.priority,
        due_at=req.due_at,
    )


@router.get("", response_model=list[TaskResponse])
async def list_project_tasks(
    project_id: str,
    branch: str | None = Query(None),
    status: str | None = Query(None),
    task_type: str | None = Query(None),
    assigned_to_user_id: int | None = Query(None),
    created_by_user_id: int | None = Query(None),
    target_type: str | None = Query(None),
    target_id: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    workspace_id = None
    if branch:
        branch_access = await resolve_branch_access(
            session,
            owned_project.id,
            branch,
            current_user.id,
            require_write=False,
        )
        workspace_id = branch_access.workspace.id
    tasks = await read_project_tasks(
        session,
        project_id=owned_project.id,
        workspace_id=workspace_id,
        status=status,
        task_type=task_type,
        assigned_to_user_id=assigned_to_user_id,
        created_by_user_id=created_by_user_id,
        target_type=target_type,
        target_id=target_id,
    )

    mapped_tasks = []
    for t in tasks:
        mapped_tasks.append(await _map_task(session, t))
    return mapped_tasks


@router.get("/{task_id}", response_model=TaskResponse)
async def get_task_details(
    project_id: str,
    task_id: str,
    session: AsyncSession = Depends(get_session),
    owned_project: ProjectModel = Depends(require_project_member),
):
    task = await _resolve_task_ref(session, owned_project.id, task_id)
    query = sa.select(CollaborationTaskModel).where(
        CollaborationTaskModel.id == task.id
    ).options(
        selectinload(CollaborationTaskModel.creator),
        selectinload(CollaborationTaskModel.assignee)
    )
    res = await session.execute(query)
    task = res.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return await _map_task(session, task)


@router.patch("/{task_id}/decision", response_model=TaskResponse)
async def decide_task_endpoint(
    project_id: str,
    task_id: str,
    req: TaskDecisionRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    # Check if current user is admin or owner of the project
    query = sa.select(ProjectMemberModel).where(
        sa.and_(
            ProjectMemberModel.project_id == owned_project.id,
            ProjectMemberModel.user_id == current_user.id,
            ProjectMemberModel.status == "active"
        )
    )
    res = await session.execute(query)
    mem = res.scalar_one_or_none()
    is_admin_or_owner = mem is not None and mem.role in {"owner", "admin"}

    task_row = await _resolve_task_ref(session, owned_project.id, task_id)
    task = await task_service.decide_task(
        session=session,
        project_id=owned_project.id,
        task_id=task_row.id,
        user_id=current_user.id,
        is_admin_or_owner=is_admin_or_owner,
        decision=req.decision,
        note=req.decision_note,
        current_role=mem.role if mem else None,
    )
    await session.commit()

    # Reload task with loaded relations
    query_reload = sa.select(CollaborationTaskModel).where(CollaborationTaskModel.id == task.id).options(
        selectinload(CollaborationTaskModel.creator),
        selectinload(CollaborationTaskModel.assignee)
    )
    res_reload = await session.execute(query_reload)
    task_loaded = res_reload.scalar_one()
    return await _map_task(session, task_loaded)


@router.patch("/{task_id}/cancel", response_model=TaskResponse)
async def cancel_task_endpoint(
    project_id: str,
    task_id: str,
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    query = sa.select(ProjectMemberModel).where(
        sa.and_(
            ProjectMemberModel.project_id == owned_project.id,
            ProjectMemberModel.user_id == current_user.id,
            ProjectMemberModel.status == "active"
        )
    )
    res = await session.execute(query)
    mem = res.scalar_one_or_none()
    is_admin_or_owner = mem is not None and mem.role in {"owner", "admin"}

    task_row = await _resolve_task_ref(session, owned_project.id, task_id)
    task = await task_service.cancel_task(
        session=session,
        project_id=owned_project.id,
        task_id=task_row.id,
        user_id=current_user.id,
        is_admin_or_owner=is_admin_or_owner
    )
    await session.commit()

    # Reload
    query_reload = sa.select(CollaborationTaskModel).where(CollaborationTaskModel.id == task.id).options(
        selectinload(CollaborationTaskModel.creator),
        selectinload(CollaborationTaskModel.assignee)
    )
    res_reload = await session.execute(query_reload)
    task_loaded = res_reload.scalar_one()
    return await _map_task(session, task_loaded)


@summary_router.get("/confirmation-basis")
async def get_confirmation_basis(
    project_id: str,
    branch: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    branch_access = await resolve_branch_access(
        session,
        owned_project.id,
        branch,
        current_user.id,
        require_write=False,
    )
    from backend.api.modules.collaboration.public import load_confirmation_basis

    return await load_confirmation_basis(
        session,
        project_id=owned_project.id,
        workspace_id=branch_access.workspace.id,
    )


@summary_router.get("/confirmation-summary", response_model=ConfirmationSummaryResponse)
async def get_confirmation_summary(
    project_id: str,
    branch: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    branch_access = await resolve_branch_access(
        session,
        owned_project.id,
        branch,
        current_user.id,
        require_write=False,
    )
    summary = await load_confirmation_summary(
        session,
        project_id=owned_project.id,
        user_id=current_user.id,
        workspace_id=branch_access.workspace.id,
    )
    return ConfirmationSummaryResponse(**summary)


@router.post("/confirm-nodes", response_model=TaskResponse)
async def create_confirm_nodes_task(
    project_id: str,
    req: BatchTaskCreateRequest,
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
):
    return await create_confirmation_tasks_batch_command(
        session=session,
        project_id=owned_project.id,
        creator_id=current_user.id,
        targets=[t.model_dump() for t in req.targets],
        assigned_to_user_id=req.assigned_to_user_id,
        title=req.title,
        description=req.description,
        priority=req.priority,
        due_at=req.due_at,
    )


async def _build_user_task_response(
    session,
    task,
    projects_map: dict,
) -> dict:
    mapped_task = await _map_task(session, task)
    project = projects_map.get(task.project_id)
    node_kind = None
    node_id = None
    if task.target_type and task.target_id:
        node_kind = task.target_type
        try:
            node_id = int(task.target_id)
        except ValueError:
            pass
    elif task.task_type == "confirm_nodes":
        node_kind = "batch"

    return {
        "task": mapped_task,
        "project_summary": {
            "project_id": project.public_id if project else "",
            "project_name": project.name if project else "",
        },
        "target_summary": {
            "node_kind": node_kind,
            "node_id": node_id,
            "node_name": mapped_task.node_name,
        },
        "creator_summary": {
            "user_id": task.created_by_user_id,
            "email": task.creator.email if task.creator else "",
        },
        "assignee_summary": {
            "user_id": task.assigned_to_user_id,
            "email": task.assignee.email if task.assignee else "",
        },
        "content_changed": mapped_task.content_changed,
    }


@me_router.get("", response_model=list[UserTaskResponse])
async def list_my_tasks(
    role: str | None = Query(None, description="Filter by role: assignee, creator, or both. Default is assignee."),
    status: str | None = Query(None, description="Comma-separated statuses"),
    task_type: str | None = Query(None),
    project_id: str | None = Query(None),
    limit: int | None = Query(None),
    offset: int | None = Query(None),
    session: AsyncSession = Depends(get_session),
    current_user: UserModel = Depends(get_current_user),
):
    tasks, projects_map = await list_account_tasks(
        session,
        user_id=current_user.id,
        role=role,
        status=status,
        task_type=task_type,
        project_public_id=project_id,
        limit=limit,
        offset=offset,
    )
    return [
        await _build_user_task_response(session, task, projects_map)
        for task in tasks
    ]
