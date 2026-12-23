from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.access import load_principal, require_project_role
from backend.application.context import Principal
from backend.application.operations import require_operation_context
from backend.core.actor_context import ActorContext
from backend.database.model import UserModel

from .members_service import ProjectMemberService
from ..schemas.members import ProjectMemberResponse


@dataclass(frozen=True)
class AddProjectMemberCommand:
    project_public_id: str
    email: str
    role: str


@dataclass(frozen=True)
class UpdateProjectMemberCommand:
    project_public_id: str
    member_id: int
    role: str
    status: str


@dataclass(frozen=True)
class RemoveProjectMemberCommand:
    project_public_id: str
    member_id: int


@dataclass(frozen=True)
class ProjectMemberResult:
    member_id: int
    user_id: int
    email: str
    role: str
    status: str
    joined_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None


@dataclass(frozen=True)
class ProjectMemberRemovalResult:
    message: str = "member_removed"


def build_project_member_response(result: ProjectMemberResult) -> ProjectMemberResponse:
    """Build the public member result shared by HTTP and MCP callers."""
    return ProjectMemberResponse(
        member_id=result.member_id,
        user_id=result.user_id,
        email=result.email,
        role=result.role,
        status=result.status,
        joined_at=result.joined_at,
        created_at=result.created_at,
        updated_at=result.updated_at,
    )


class ProjectMemberCommands:
    def __init__(self, service: ProjectMemberService | None = None) -> None:
        self._service = service or ProjectMemberService()

    async def add_member(
        self,
        session: AsyncSession,
        principal: Principal,
        command: AddProjectMemberCommand,
    ) -> ProjectMemberResult:
        require_operation_context(session)
        await load_principal(session, principal.user_id)
        access = await require_project_role(
            session, command.project_public_id, principal.user_id, ["admin"]
        )
        member = await self._service.add_member(
            project_id=access.project.id,
            email=command.email,
            role=command.role,
            actor=ActorContext.user(principal.user_id, request_id=principal.request_id),
            session=session,
        )
        return await self._build_result(session, member)

    async def update_member(
        self,
        session: AsyncSession,
        principal: Principal,
        command: UpdateProjectMemberCommand,
    ) -> ProjectMemberResult:
        require_operation_context(session)
        await load_principal(session, principal.user_id)
        access = await require_project_role(
            session, command.project_public_id, principal.user_id, ["admin"]
        )
        member = await self._service.update_member(
            project_id=access.project.id,
            member_id=command.member_id,
            role=command.role,
            status=command.status,
            actor=ActorContext.user(principal.user_id, request_id=principal.request_id),
            session=session,
        )
        return await self._build_result(session, member)

    async def remove_member(
        self,
        session: AsyncSession,
        principal: Principal,
        command: RemoveProjectMemberCommand,
    ) -> ProjectMemberRemovalResult:
        require_operation_context(session)
        await load_principal(session, principal.user_id)
        access = await require_project_role(
            session, command.project_public_id, principal.user_id, ["admin"]
        )
        await self._service.remove_member(
            project_id=access.project.id,
            member_id=command.member_id,
            actor=ActorContext.user(principal.user_id, request_id=principal.request_id),
            session=session,
        )
        return ProjectMemberRemovalResult()

    async def _build_result(self, session: AsyncSession, member) -> ProjectMemberResult:
        user = await session.get(UserModel, member.user_id)
        return ProjectMemberResult(
            member_id=member.id,
            user_id=member.user_id,
            email=user.email,
            role=member.role,
            status=member.status,
            joined_at=member.joined_at,
            created_at=member.created_at,
            updated_at=member.updated_at,
        )
