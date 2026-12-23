from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.project_access import (
    require_project_config_read_access,
    require_project_member,
)
from backend.api.modules.project_configuration.application.content_locale_service import (
    ProjectContentLocaleService,
)
from backend.api.modules.project_configuration.application.generation_strategy_config_service import (
    GenerationStrategyConfigService,
)
from backend.api.modules.project_configuration.application.project_configuration_service import (
    ProjectConfigurationService,
)
from backend.api.modules.project_configuration.schemas import (
    GenerationStrategyConfigResponse,
    GenerationStrategyConfigUpdate,
    ProjectConfigurationResponse,
    ProjectConfigurationUpdate,
    ProjectKnowledgeConfigUpdate,
    ProjectKnowledgeSummary,
)
from backend.application.errors import ApplicationError
from backend.database.database import get_session
from backend.database.model import ProjectModel, UserModel

router = APIRouter(
    prefix="/api/projects/{project_id}/configuration",
    tags=["project_configuration"],
)

config_service = ProjectConfigurationService()
strategy_service = GenerationStrategyConfigService()
content_locale_service = ProjectContentLocaleService()


@router.get("", response_model=ProjectConfigurationResponse)
async def get_project_configuration(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    project: ProjectModel = Depends(require_project_config_read_access),
):
    """Retrieve aggregated project configurations summary."""
    try:
        return await config_service.get_configuration(
            project_id=project.id,
            project_public_id=project.public_id,
            content_locale=project.content_locale,
            user_id=user.id,
            session=session
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to retrieve project configuration: {exc!s}",
        )


@router.put("", response_model=ProjectConfigurationResponse)
async def update_project_configuration(
    project_id: str,
    request: ProjectConfigurationUpdate,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Update project configuration (requires owner/admin role)."""
    try:
        from backend.api.modules.project_configuration.public import (
            update_project_configuration_command,
        )

        return await update_project_configuration_command(
            session=session,
            project_public_id=project_id,
            user_id=user.id,
            content_locale=request.content_locale,
            update_content_locale="content_locale" in request.model_fields_set,
        )
    except ApplicationError:
        raise
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update project configuration: {exc!s}",
        )



@router.get("/generation-strategies", response_model=GenerationStrategyConfigResponse)
async def get_generation_strategy_config(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Retrieve generation strategy configuration for the project."""
    project = await require_project_member(project_id, user, session)
    try:
        return await strategy_service.get_for_project(project.id, session)
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to retrieve generation strategy configuration: {exc!s}",
        )


@router.put("/generation-strategies", response_model=GenerationStrategyConfigResponse)
async def update_generation_strategy_config(
    project_id: str,
    request: GenerationStrategyConfigUpdate,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Update generation strategy configuration (requires admin role)."""
    try:
        from backend.api.modules.project_configuration.public import (
            update_generation_strategies_command,
        )

        return await update_generation_strategies_command(
            session=session,
            project_public_id=project_id,
            user_id=user.id,
            payload=request.model_dump(),
        )
    except ApplicationError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update generation strategy configuration: {exc!s}",
        )


@router.delete("/generation-strategies")
async def delete_generation_strategy_config(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Reset generation strategy configuration back to default (requires admin role)."""
    try:
        from backend.api.modules.project_configuration.public import (
            delete_generation_strategies_command,
        )

        return await delete_generation_strategies_command(
            session=session,
            project_public_id=project_id,
            user_id=user.id,
        )
    except ApplicationError:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to reset generation strategy configuration: {exc!s}",
        )


@router.put("/knowledge", response_model=ProjectKnowledgeSummary)
async def update_project_knowledge_config(
    project_id: str,
    request: ProjectKnowledgeConfigUpdate,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Update project-specific knowledge base toggle (requires admin role)."""
    try:
        from backend.api.modules.project_configuration.public import (
            update_project_knowledge_config_command,
        )

        return await update_project_knowledge_config_command(
            session=session,
            project_public_id=project_id,
            user_id=user.id,
            enabled=request.enabled,
        )
    except ApplicationError:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update project knowledge configuration: {exc!s}",
        )
