"""Shared project-configuration management commands for HTTP and MCP."""

from __future__ import annotations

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
    ProjectKnowledgeSummary,
)
from backend.application.access import ensure_project_role, require_project_member
from backend.application.errors import ApplicationError


async def _manager_access(
    session,
    *,
    project_public_id: str,
    user_id: int,
    delegation=None,
):
    if delegation is None:
        access = await require_project_member(
            session, project_public_id, user_id
        )
    else:
        access = await require_project_member(
            session,
            project_public_id,
            user_id,
            delegation=delegation,
        )
    ensure_project_role(access, ["admin"])
    return access


async def update_project_configuration_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    content_locale: str | None,
    update_content_locale: bool,
    delegation=None,
) -> ProjectConfigurationResponse:
    """Update project configuration; owner/admin only, shared by HTTP and MCP."""
    access = await _manager_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    project = access.project
    if update_content_locale:
        await ProjectContentLocaleService().update(
            project=project,
            content_locale=content_locale,
            session=session,
        )
    return await ProjectConfigurationService().get_configuration(
        project_id=project.id,
        project_public_id=project.public_id,
        content_locale=project.content_locale,
        user_id=user_id,
        session=session,
    )


async def update_generation_strategies_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    payload: dict,
    delegation=None,
) -> GenerationStrategyConfigResponse:
    """Replace project generation strategies; owner/admin only."""
    access = await _manager_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    req = GenerationStrategyConfigUpdate.model_validate(payload)
    return await GenerationStrategyConfigService().save_for_project(
        project_id=access.project.id,
        user_id=user_id,
        req=req,
        session=session,
    )


async def delete_generation_strategies_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    delegation=None,
) -> dict:
    """Reset project generation strategies to defaults; owner/admin only."""
    access = await _manager_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    await GenerationStrategyConfigService().delete_for_project(
        access.project.id, session
    )
    return {"message": "generation_strategy_reset_to_default"}


async def update_project_knowledge_config_command(
    session,
    *,
    project_public_id: str,
    user_id: int,
    enabled: bool,
    delegation=None,
) -> ProjectKnowledgeSummary:
    """Update project knowledge toggle; owner/admin only."""
    access = await _manager_access(
        session,
        project_public_id=project_public_id,
        user_id=user_id,
        delegation=delegation,
    )
    return await ProjectConfigurationService().save_knowledge_config(
        project_id=access.project.id,
        user_id=user_id,
        enabled=enabled,
        session=session,
    )


__all__ = [
    "delete_generation_strategies_command",
    "update_generation_strategies_command",
    "update_project_configuration_command",
    "update_project_knowledge_config_command",
]
