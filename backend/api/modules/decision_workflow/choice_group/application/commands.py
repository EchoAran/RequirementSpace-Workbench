"""候选确认/拒绝/丢弃的共用应用入口。

HTTP 与非 HTTP 调用都必须经过这里：成员角色、分支写权限在入口内完成，对象归属由服务校验。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import (
    load_principal,
    require_project_role,
    resolve_branch_access,
)
from backend.application.context import Principal
from backend.application.operations import require_operation_context

from .choice_service import ChoiceService
from .contracts import (
    AcceptChoiceCommand,
    AcceptChoiceRequest,
    ChoiceActionResult,
    ChoiceGroupResult,
    DiscardChoiceGroupCommand,
    DiscardChoiceGroupRequest,
    RejectChoiceCommand,
    RejectChoiceRequest,
)

READ_ONLY_DETAIL = "Branch is read-only or protected for current user"


class ChoiceCommands:
    def __init__(self, service: ChoiceService | None = None) -> None:
        self._service = service or ChoiceService()

    async def resolve_accept_target(
        self,
        session: AsyncSession,
        principal: Principal,
        request: AcceptChoiceRequest,
    ):
        """在解析模型配置等外部资源之前，拒绝不存在或跨 workspace 的候选。"""
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            request.project_public_id,
            request.branch_ref,
        )
        return await self._service.resolve_choice_target(
            project_id,
            request.choice_id,
            session,
            workspace_id,
        )

    async def accept_choice(
        self,
        session: AsyncSession,
        principal: Principal,
        request: AcceptChoiceRequest,
    ) -> ChoiceActionResult:
        require_operation_context(session)
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            request.project_public_id,
            request.branch_ref,
        )
        return await self._service.accept_choice(
            AcceptChoiceCommand(
                project_id=project_id,
                choice_id=request.choice_id,
                workspace_id=workspace_id,
                force=request.force,
                expected_workspace_version=request.expected_workspace_version,
                accepted_by_user_id=principal.user_id,
            ),
            session,
        )

    async def reject_choice(
        self,
        session: AsyncSession,
        principal: Principal,
        request: RejectChoiceRequest,
    ) -> ChoiceActionResult:
        require_operation_context(session)
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            request.project_public_id,
            request.branch_ref,
        )
        return await self._service.reject_choice(
            RejectChoiceCommand(
                project_id=project_id,
                choice_id=request.choice_id,
                workspace_id=workspace_id,
            ),
            session,
        )

    async def discard_choice_group(
        self,
        session: AsyncSession,
        principal: Principal,
        request: DiscardChoiceGroupRequest,
    ) -> ChoiceGroupResult:
        require_operation_context(session)
        project_id, workspace_id = await self._authorize(
            session,
            principal,
            request.project_public_id,
            request.branch_ref,
        )
        return await self._service.discard_choice_group(
            DiscardChoiceGroupCommand(
                project_id=project_id,
                group_id=request.group_id,
                workspace_id=workspace_id,
            ),
            session,
        )

    @staticmethod
    async def _authorize(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        branch_ref: str | None,
    ) -> tuple[int, int]:
        await load_principal(session, principal.user_id)
        access = await require_project_role(
            session, project_public_id, principal.user_id, ["editor"]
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
