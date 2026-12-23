"""节点确认状态变更的共用应用入口。

HTTP 与非 HTTP 调用都必须经过这里：身份、成员角色、分支写权限和值域校验在入口内完成。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import (
    load_principal,
    require_project_role,
    resolve_branch_access,
)
from backend.application.context import Principal
from backend.application.errors import ApplicationError
from backend.application.operations import require_operation_context
from backend.core.actor_context import ActorContext
from backend.database.model import CONFIRMATION_STATUS_VALUES

from .confirmation_service import (
    BatchUpdateNodeStatusCommand,
    NodeStatusConfirmationService,
    UpdateNodeStatusCommand,
)

READ_ONLY_DETAIL = (
    "Branch is read-only or protected; main branch can only be evolved via Merge Requests"
)


@dataclass(frozen=True)
class NodeStatusResult:
    confirmation_status: str
    decision_task_id: int | None = None
    decision_task_ref: str | None = None


@dataclass(frozen=True)
class BatchNodeStatusResult:
    updated_count: int
    results: list[dict]
    errors: list[dict]


class NodeStatusCommands:
    def __init__(self, service: NodeStatusConfirmationService | None = None) -> None:
        self._service = service or NodeStatusConfirmationService()

    async def update_status(
        self,
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        branch_ref: str | None,
        command: UpdateNodeStatusCommand,
    ) -> NodeStatusResult:
        require_operation_context(session)
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            project_public_id,
            branch_ref,
            command.confirmation_status,
        )
        result = await self._service.update_node_status(
            project_id=project_id,
            command=command,
            actor=ActorContext.user(principal.user_id, request_id=principal.request_id),
            session=session,
            workspace_id=workspace_id,
        )
        return NodeStatusResult(
            confirmation_status=result["confirmation_status"],
            decision_task_id=result.get("decision_task_id"),
            decision_task_ref=result.get("decision_task_ref"),
        )

    async def batch_update_status(
        self,
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        branch_ref: str | None,
        command: BatchUpdateNodeStatusCommand,
    ) -> BatchNodeStatusResult:
        require_operation_context(session)
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            project_public_id,
            branch_ref,
            command.confirmation_status,
        )
        result = await self._service.batch_update_node_status(
            project_id=project_id,
            command=command,
            actor=ActorContext.user(principal.user_id, request_id=principal.request_id),
            session=session,
            workspace_id=workspace_id,
        )
        return BatchNodeStatusResult(
            updated_count=result["updated_count"],
            results=result["results"],
            errors=result["errors"],
        )

    @staticmethod
    async def _authorize(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        branch_ref: str | None,
        confirmation_status: str,
    ) -> tuple[int, int]:
        await load_principal(session, principal.user_id)
        access = await require_project_role(
            session, project_public_id, principal.user_id, ["editor"]
        )
        if confirmation_status not in CONFIRMATION_STATUS_VALUES:
            raise ApplicationError(
                "invalid_confirmation_status",
                400,
                detail=f"Invalid confirmation_status: {confirmation_status}",
            )
        branch = await resolve_branch_access(
            session,
            access.project.id,
            branch_ref,
            principal.user_id,
            require_write=True,
            read_only_detail=READ_ONLY_DETAIL,
        )
        return access.project.id, branch.workspace.id
