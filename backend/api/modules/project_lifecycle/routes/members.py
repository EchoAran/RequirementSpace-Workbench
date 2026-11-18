from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.actor_context import get_actor_context
from backend.api.dependencies.project_access import require_project_member
from backend.api.modules.project_lifecycle.application.member_commands import (
    AddProjectMemberCommand,
    ProjectMemberCommands,
    RemoveProjectMemberCommand,
    UpdateProjectMemberCommand,
)
from backend.api.modules.project_lifecycle.application.members_service import ProjectMemberService
from backend.api.modules.project_lifecycle.schemas.members import (
    ProjectMemberAddRequest,
    ProjectMemberResponse,
    ProjectMemberUpdateRequest,
)
from backend.application.context import Principal
from backend.application.executor import ApplicationExecutor
from backend.core.actor_context import ActorContext
from backend.database.database import get_session
from backend.database.model import ProjectModel

router = APIRouter(
    prefix="/api/projects/{project_id}/members",
    tags=["project_members"],
)

_service = ProjectMemberService()
_commands = ProjectMemberCommands(_service)


def _response(result) -> ProjectMemberResponse:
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


@router.get("", response_model=list[ProjectMemberResponse])
async def list_members(
    project_id: str,
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """List all members of the project."""
    members = await _service.list_members(project_id=owned_project.id, session=session)
    return [
        ProjectMemberResponse(
            member_id=m.id,
            user_id=m.user_id,
            email=m.user.email,
            role=m.role,
            status=m.status,
            joined_at=m.joined_at,
            created_at=m.created_at,
            updated_at=m.updated_at,
        )
        for m in members
    ]


@router.post("", response_model=ProjectMemberResponse)
async def add_member(
    project_id: str,
    body: ProjectMemberAddRequest,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_session),
):
    """Add a new member to the project."""
    result = await ApplicationExecutor(session).execute(
        lambda: _commands.add_member(
            session,
            Principal(user_id=actor.user_id, request_id=actor.request_id),
            AddProjectMemberCommand(
                project_public_id=project_id,
                email=body.email,
                role=body.role,
            ),
        )
    )
    return _response(result)


@router.patch("/{member_id}", response_model=ProjectMemberResponse)
async def update_member(
    project_id: str,
    member_id: int,
    body: ProjectMemberUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_session),
):
    """Update a project member's role or status."""
    result = await ApplicationExecutor(session).execute(
        lambda: _commands.update_member(
            session,
            Principal(user_id=actor.user_id, request_id=actor.request_id),
            UpdateProjectMemberCommand(
                project_public_id=project_id,
                member_id=member_id,
                role=body.role,
                status=body.status,
            ),
        )
    )
    return _response(result)


@router.delete("/{member_id}")
async def remove_member(
    project_id: str,
    member_id: int,
    actor: ActorContext = Depends(get_actor_context),
    session: AsyncSession = Depends(get_session),
):
    """Remove a project member (mark status as removed)."""
    result = await ApplicationExecutor(session).execute(
        lambda: _commands.remove_member(
            session,
            Principal(user_id=actor.user_id, request_id=actor.request_id),
            RemoveProjectMemberCommand(
                project_public_id=project_id,
                member_id=member_id,
            ),
        )
    )
    return {"message": result.message}
