import os
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.modules.project_configuration.application.content_locale_service import (
    ProjectContentLocaleService,  # noqa: F401
)
from backend.api.modules.project_configuration.application.generation_strategy_config_service import (
    DEFAULT_STRATEGIES,
    GenerationStrategyConfigService,  # noqa: F401
    localize_generation_strategy,
    normalize_generation_strategy,
)
from backend.api.modules.project_configuration.application.management_commands import (
    delete_generation_strategies_command,
    update_generation_strategies_command,
    update_project_configuration_command,
    update_project_knowledge_config_command,
)
from backend.api.modules.project_configuration.application.project_configuration_service import (
    ProjectConfigurationService,  # noqa: F401
)
from backend.api.modules.project_configuration.schemas import (
    GenerationStrategyConfigResponse,
    GenerationStrategyConfigUpdate,
    ProjectConfigurationResponse,
    ProjectConfigurationUpdate,
    ProjectKnowledgeConfigUpdate,
    ProjectKnowledgeSummary,
)
from backend.core.prompt_resolver import get_content_locale
from backend.database.model import ProjectGenerationStrategyConfigModel


@dataclass
class ResolvedGenerationStrategy:
    id: str
    label: str
    description: str | None
    instruction: str | None
    order: int

def _default_strategies_for(generation_type: str) -> list[ResolvedGenerationStrategy]:
    strategies = []
    for s in DEFAULT_STRATEGIES:
        if s.get("enabled", True):
            gen_types = s.get("generation_types") or []
            if not gen_types or generation_type in gen_types:
                localized = localize_generation_strategy(s, get_content_locale())
                strategies.append(
                    ResolvedGenerationStrategy(
                        id=localized["id"],
                        label=localized["label"],
                        description=localized.get("description"),
                        instruction=localized.get("instruction"),
                        order=localized.get("order", 0)
                    )
                )
    return strategies

async def resolve_generation_strategies(
    *,
    project_id: int,
    generation_type: str,
    requested_count: int | None = None,
    session: AsyncSession,
) -> list[ResolvedGenerationStrategy]:
    """
    Resolve generation strategies for a project and generation type.
    1. Reads project-specific configuration from DB.
    2. Filters strategies applicable to the generation_type.
    3. Limits to candidate_count (or requested_count if specified).
    4. Falls back to defaults if no custom strategies exist or if none match.
    """
    if os.getenv("PROJECT_GENERATION_STRATEGIES_ENABLED", "true").lower() != "true":
        defaults = _default_strategies_for(generation_type)
        defaults.sort(key=lambda x: x.order)
        limit = requested_count if requested_count is not None else 2
        return defaults[:limit]

    # 1. Try project-level config
    stmt = select(ProjectGenerationStrategyConfigModel).where(
        ProjectGenerationStrategyConfigModel.project_id == project_id
    )
    res = await session.execute(stmt)
    db_config = res.scalar_one_or_none()

    resolved_strategies = []
    candidate_count = 2

    if db_config and db_config.enabled:
        candidate_count = db_config.candidate_count
        raw_strategies = db_config.strategies
        if isinstance(raw_strategies, list):
            for s in raw_strategies:
                if isinstance(s, dict) and s.get("enabled", True):
                    # Filter by generation_type
                    gen_types = s.get("generation_types") or []
                    if not gen_types or generation_type in gen_types:
                        localized = localize_generation_strategy(
                            normalize_generation_strategy(s),
                            get_content_locale(),
                        )
                        resolved_strategies.append(
                            ResolvedGenerationStrategy(
                                id=localized["id"],
                                label=localized["label"],
                                description=localized.get("description"),
                                instruction=localized.get("instruction"),
                                order=localized.get("order", 0)
                            )
                        )

    # 2. Fallback to default strategies if empty
    if not resolved_strategies:
        candidate_count = 2
        resolved_strategies = _default_strategies_for(generation_type)

    # 3. Sort by order
    resolved_strategies.sort(key=lambda x: x.order)

    # 4. Limit to candidate_count or requested_count
    limit = requested_count if requested_count is not None else candidate_count
    return resolved_strategies[:limit]


__all__ = [
    "DEFAULT_STRATEGIES",
    "ResolvedGenerationStrategy",
    "delete_generation_strategies_command",
    "GenerationStrategyConfigResponse",
    "GenerationStrategyConfigUpdate",
    "ProjectConfigurationResponse",
    "ProjectConfigurationUpdate",
    "ProjectKnowledgeConfigUpdate",
    "ProjectKnowledgeSummary",
    "resolve_generation_strategies",
    "update_generation_strategies_command",
    "update_project_configuration_command",
    "update_project_knowledge_config_command",
]
