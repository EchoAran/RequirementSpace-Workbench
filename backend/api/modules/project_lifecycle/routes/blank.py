from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import llm_context_manager
from backend.api.modules.project_lifecycle.application.blank_service import BlankProjectService
from backend.api.modules.project_lifecycle.application.contracts import (
    CreateBlankProjectCommand,
)
from backend.api.modules.project_lifecycle.schemas.blank import (
    BlankProjectCreateRequest,
    BlankProjectCreateResponse,
)
from backend.application.executor import ApplicationExecutor
from backend.database.database import get_session
from backend.database.model import UserModel

router = APIRouter(
    prefix="/api/blank_projects",
    tags=["blank_project"],
)

blank_project_service = BlankProjectService()


@router.post(
    "",
    response_model=BlankProjectCreateResponse,
)
async def create_blank_project(
    request: BlankProjectCreateRequest,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    command = CreateBlankProjectCommand(
        user_requirements=request.user_requirements,
        project_name=request.project_name,
        project_description=request.project_description,
        owner_user_id=user.id,
        knowledge_workspace_id=request.knowledge_workspace_id,
    )
    executor = ApplicationExecutor(session)

    if blank_project_service.requires_generation(command):
        async with llm_context_manager(user, session):
            return await executor.execute(
                lambda: blank_project_service.create_project(command, session)
            )

    return await executor.execute(
        lambda: blank_project_service.create_project(command, session)
    )
