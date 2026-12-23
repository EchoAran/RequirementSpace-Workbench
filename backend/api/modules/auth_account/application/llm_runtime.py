"""Shared model-context resolution for HTTP and Model Context Protocol entry points."""

from __future__ import annotations

from contextlib import asynccontextmanager

from sqlalchemy import select

from backend.api.modules.auth_account.application.account_read_service import (
    get_account_identity,
)
from backend.api.modules.auth_account.application.llm_config_service import (
    LLMConfigService,
)
from backend.application.errors import ApplicationError
from backend.core.llm_context import LLMRequestContext, current_llm_context
from backend.core.locale import resolve_effective_locale
from backend.database.model import ProjectModel


@asynccontextmanager
async def user_llm_context(
    session,
    *,
    user_id: int,
    project_id: int | None = None,
    require_config: bool = True,
    config_service=None,
    account_loaded: bool = False,
    preferred_locale: str | None = None,
):
    """Resolve the effective model credentials and locale for one active account."""
    if account_loaded:
        effective_preferred_locale = preferred_locale
    else:
        account = await get_account_identity(session, user_id)
        effective_preferred_locale = account.preferred_locale
    config_service = config_service or LLMConfigService()
    try:
        config_data = await config_service.resolve_for_user(
            user_id, session, project_id=project_id
        )
    except ValueError as error:
        message = str(error)
        if message in ("llm_config_required", "server_llm_config_not_configured"):
            if not require_config:
                yield None
                return
            raise ApplicationError(message, 409, message) from error
        raise ApplicationError(message, 400, message) from error

    api_url = config_data.get("api_url")
    api_key = config_data.get("api_key")
    model_name = config_data.get("model_name")
    if not api_url or not api_key or not model_name:
        if not require_config:
            yield None
            return
        raise ApplicationError("llm_config_required", 409, "llm_config_required")

    project_content_locale = None
    if project_id:
        result = await session.execute(
            select(ProjectModel.content_locale).where(ProjectModel.id == project_id)
        )
        project_content_locale = result.scalar_one_or_none()
    effective_content_locale, content_locale_source = resolve_effective_locale(
        project_content_locale,
        effective_preferred_locale,
    )
    ctx = LLMRequestContext(
        api_url=api_url,
        api_key=api_key,
        model_name=model_name,
        content_locale=effective_content_locale,
        content_locale_source=content_locale_source,
    )
    token = current_llm_context.set(ctx)
    try:
        yield ctx
    finally:
        current_llm_context.reset(token)
