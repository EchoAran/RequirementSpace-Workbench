from dataclasses import dataclass
from datetime import UTC, datetime

import sqlalchemy as sa

from backend.api.modules.optimistic_lock.public import (
    snapshot_service,
)
from backend.application.access import resolve_branch_access
from backend.application.errors import ApplicationError
from backend.database.model import (
    CollaborationTaskModel,
    ProjectMemberModel,
)
from backend.services.audit_service import AuditService

from .confirmation_binding import (
    clear_binding,
    new_public_ref,
    supersede_open_tasks,
)
from .task_creation_helpers import (
    add_assignment_notification,
    build_batch_confirmation_task,
    build_single_confirmation_task,
    confirmation_identity,
    load_validated_target,
    mark_needs_confirmation,
    process_batch_targets,
    record_batch_task_audits,
    record_single_task_audits,
    validate_task_assignee,
    validate_task_creator,
)

audit_service = AuditService()
# snapshot_service 由 optimistic_lock 模块提供并在此保持为模块级名称，兼容 collaboration 内部既有导入。
SINGLE_TASK_TITLE_KEY = "collaboration.taskTitles.singleConfirmation"
BATCH_TASK_TITLE_KEY = "collaboration.taskTitles.batchConfirmation"


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class TaskReference:
    id: int
    stable_ref: str


class TaskService:
    async def resolve_task_reference(
        self,
        session,
        project_id: int,
        task_ref: str,
    ) -> TaskReference:
        value = str(task_ref).strip()
        if value.isdigit():
            raise ApplicationError(
                "invalid_task_reference",
                400,
                detail="task_ref must be a stable task reference",
            )
        task = await session.scalar(
            sa.select(CollaborationTaskModel).where(
                CollaborationTaskModel.project_id == project_id,
                CollaborationTaskModel.public_ref == value,
            )
        )
        if task is None and value.startswith("task_") and value[5:].isdigit():
            candidate = await session.get(
                CollaborationTaskModel, int(value[5:])
            )
            if (
                candidate is not None
                and candidate.project_id == project_id
                and candidate.public_ref is None
            ):
                task = candidate
        if task is None or task.project_id != project_id:
            raise ApplicationError(
                "task_not_found",
                404,
                detail="Task not found in this project.",
            )
        return TaskReference(id=task.id, stable_ref=task.stable_public_ref)

    async def create_confirm_task(
        self,
        session,
        project_id: int,
        creator_id: int,
        node_kind: str,
        node_id: int,
        assigned_to_user_id: int,
        title: str | None = None,
        description: str | None = None,
        priority: str = "normal",
        due_at: datetime | None = None,
    ) -> CollaborationTaskModel:
        # 1. Verify creator is owner/admin/editor
        creator_mem = await self._get_active_member(session, project_id, creator_id)
        validate_task_creator(
            creator_mem,
            "Only owner, admin, or editor can create confirmation tasks.",
        )

        # 2. Verify assignee is active member and role != viewer
        assignee_mem = await self._get_active_member(session, project_id, assigned_to_user_id)
        validate_task_assignee(assignee_mem)

        # 3. 以逻辑身份 + 内容指纹建立任务；任务创建本身推进 needs_confirmation。
        _snap_res, node = await load_validated_target(
            session,
            snapshot_service,
            project_id,
            node_kind,
            node_id,
        )
        identity = await confirmation_identity(session, node)
        if identity["branch_public_id"] is not None:
            await resolve_branch_access(
                session,
                project_id,
                identity["branch_public_id"],
                creator_id,
                require_write=True,
            )

        if identity["workspace_id"] is not None:
            await clear_binding(
                session,
                project_id=project_id,
                workspace_id=identity["workspace_id"],
                kind=node_kind,
                logical_uuid=identity["target_logical_uuid"],
                reason="confirmation_requested",
                actor_id=creator_id,
            )
            await supersede_open_tasks(
                session,
                project_id=project_id,
                workspace_id=identity["workspace_id"],
                kind=node_kind,
                logical_uuid=identity["target_logical_uuid"],
                node_id=node_id,
                reason="reassigned",
                actor_id=creator_id,
            )

        old_status = mark_needs_confirmation(node)

        # 6. Create the task
        task = build_single_confirmation_task(
            project_id=project_id,
            creator_id=creator_id,
            assigned_to_user_id=assigned_to_user_id,
            node_kind=node_kind,
            node_id=node_id,
            title=title or SINGLE_TASK_TITLE_KEY,
            description=description,
            priority=priority,
            due_at=due_at,
            identity=identity,
            public_ref=new_public_ref(),
        )
        session.add(task)
        await session.flush()

        add_assignment_notification(
            session,
            assigned_to_user_id=assigned_to_user_id,
            project_id=project_id,
            task_id=task.id,
            is_batch=False,
        )

        await record_single_task_audits(
            session,
            audit_service,
            task=task,
            project_id=project_id,
            assigned_to_user_id=assigned_to_user_id,
            node_kind=node_kind,
            node_id=node_id,
            old_status=old_status,
        )

        return task

    async def decide_task(
        self,
        session,
        project_id: int,
        task_id: int,
        user_id: int,
        is_admin_or_owner: bool,
        decision: str,
        note: str | None = None,
        current_role: str | None = None,
    ) -> CollaborationTaskModel:
        from .task_decision import decide_task

        return await decide_task(
            session,
            project_id,
            task_id,
            user_id,
            is_admin_or_owner,
            decision,
            note,
            audit_service,
            snapshot_service,
            utc_now,
            current_role=current_role,
        )

    async def cancel_task(
        self,
        session,
        project_id: int,
        task_id: int,
        user_id: int,
        is_admin_or_owner: bool,
    ) -> CollaborationTaskModel:
        task = await session.get(CollaborationTaskModel, task_id)
        if not task or task.project_id != project_id:
            raise ApplicationError(
                "task_not_found",
                404,
                detail="Task not found in this project."
            )

        if task.status != "open":
            raise ApplicationError(
                "task_not_open",
                400,
                detail=f"Cannot cancel a task in {task.status} status."
            )

        # Check permission: creator or admin/owner
        if task.created_by_user_id != user_id and not is_admin_or_owner:
            raise ApplicationError(
                "task_permission_denied",
                403,
                detail="Only the creator or a project admin/owner can cancel this task."
            )

        task.status = "cancelled"
        task.completed_at = utc_now()

        await audit_service.record(
            session=session,
            project_id=project_id,
            action_type="task_cancelled",
            summary="task_cancelled",
            target_type="task",
            target_id=task.id,
            task_id=task.id
        )

        return task

    async def create_batch_confirm_task(
        self,
        session,
        project_id: int,
        creator_id: int,
        targets: list[dict],
        assigned_to_user_id: int,
        title: str | None = None,
        description: str | None = None,
        priority: str = "normal",
        due_at: datetime | None = None,
    ) -> CollaborationTaskModel:
        # 1. Check if creator has permission
        creator_mem = await self._get_active_member(session, project_id, creator_id)
        validate_task_creator(
            creator_mem,
            "Only project owners, admins, or editors can create confirmation tasks.",
        )

        # 2. Verify assignee
        assignee_mem = await self._get_active_member(session, project_id, assigned_to_user_id)
        validate_task_assignee(assignee_mem)

        if not targets:
            raise ApplicationError(
                "invalid_task_targets",
                400,
                detail="At least one target node must be specified."
            )

        processed_targets = await process_batch_targets(
            session,
            snapshot_service,
            project_id,
            targets,
        )
        workspace_ids = {
            target["workspace_id"] for target in processed_targets
        }
        if len(workspace_ids) != 1:
            raise ApplicationError(
                "model_revision_scope_ambiguous",
                409,
                detail={
                    "code": "model_revision_scope_ambiguous",
                    "workspace_ids": sorted(workspace_ids),
                },
            )
        first = processed_targets[0]
        if first["branch_public_id"] is not None:
            await resolve_branch_access(
                session,
                project_id,
                first["branch_public_id"],
                creator_id,
                require_write=True,
            )
        for target in processed_targets:
            if target["workspace_id"] is None:
                continue
            await clear_binding(
                session,
                project_id=project_id,
                workspace_id=target["workspace_id"],
                kind=target["node_kind"],
                logical_uuid=target["logical_uuid"],
                reason="confirmation_requested",
                actor_id=creator_id,
            )
            await supersede_open_tasks(
                session,
                project_id=project_id,
                workspace_id=target["workspace_id"],
                kind=target["node_kind"],
                logical_uuid=target["logical_uuid"],
                node_id=target["node_id"],
                reason="reassigned",
                actor_id=creator_id,
            )

        # 4. Create task
        task = build_batch_confirmation_task(
            project_id=project_id,
            creator_id=creator_id,
            assigned_to_user_id=assigned_to_user_id,
            title=title or BATCH_TASK_TITLE_KEY,
            description=description,
            priority=priority,
            due_at=due_at,
            processed_targets=processed_targets,
            workspace_id=first["workspace_id"],
            branch_public_id=first["branch_public_id"],
            public_ref=new_public_ref(),
        )
        session.add(task)
        await session.flush()  # populated task.id

        add_assignment_notification(
            session,
            assigned_to_user_id=assigned_to_user_id,
            project_id=project_id,
            task_id=task.id,
            is_batch=True,
        )

        await record_batch_task_audits(
            session,
            audit_service,
            task=task,
            project_id=project_id,
            processed_targets=processed_targets,
        )

        return task

    async def _get_active_member(self, session, project_id: int, user_id: int) -> ProjectMemberModel | None:
        query = sa.select(ProjectMemberModel).where(
            sa.and_(
                ProjectMemberModel.project_id == project_id,
                ProjectMemberModel.user_id == user_id,
                ProjectMemberModel.status == "active"
            )
        )
        res = await session.execute(query)
        return res.scalar_one_or_none()
