from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.modules.auth_account.public import (
    LLMConfigService,
    user_llm_context,
)
from backend.application.errors import ApplicationError
from backend.core.llm_context import LLMRequestContext, current_llm_context
from backend.core.locale import resolve_effective_locale
from backend.database.database import get_session
from backend.database.model import UserModel

llm_config_service = LLMConfigService()


@asynccontextmanager
async def llm_context_manager(
    user: UserModel,
    session: AsyncSession,
    project_id: int | None = None,
    require_config: bool = True,
) -> AsyncIterator[LLMRequestContext | None]:
    """Context manager to resolve user LLM configuration and set request context."""
    try:
        async with user_llm_context(
            session,
            user_id=user.id,
            project_id=project_id,
            require_config=require_config,
            config_service=llm_config_service,
            account_loaded=True,
            preferred_locale=getattr(user, "preferred_locale", None),
        ) as llm_context:
            yield llm_context
    except ApplicationError as error:
        raise HTTPException(
            status_code=error.status_code,
            detail=str(error.detail),
        ) from error


@asynccontextmanager
async def content_locale_context(
    user: UserModel,
    session: AsyncSession,
    project_id: int | None = None,
) -> AsyncIterator[LLMRequestContext]:
    """只解析内容语言并设置上下文，不要求模型配置。

    纯序列化读取（如 Markdown 导出）不调用模型，不应因缺少模型配置失败；但仍需
    项目/用户的有效内容语言来决定本地化文本。
    """
    project_content_locale = None
    if project_id:
        from sqlalchemy import select

        from backend.database.model import ProjectModel

        result = await session.execute(
            select(ProjectModel.content_locale).where(ProjectModel.id == project_id)
        )
        project_content_locale = result.scalar_one_or_none()
    effective_content_locale, content_locale_source = resolve_effective_locale(
        project_content_locale,
        getattr(user, "preferred_locale", None),
    )
    ctx = LLMRequestContext(
        api_url="",
        api_key="",
        model_name="",
        content_locale=effective_content_locale,
        content_locale_source=content_locale_source,
    )
    token = current_llm_context.set(ctx)
    try:
        yield ctx
    finally:
        current_llm_context.reset(token)


async def get_llm_context(
    request: Request = None,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
) -> AsyncIterator[LLMRequestContext]:
    """FastAPI dependency to resolve the current user's LLM configuration and set request context."""
    project_id_int = None
    if request is not None:
        project_id_str = request.path_params.get("project_id")
        if project_id_str:
            from sqlalchemy import select

            from backend.database.model import ProjectModel
            stmt = select(ProjectModel.id).where(ProjectModel.public_id == project_id_str)
            res = await session.execute(stmt)
            project_id_int = res.scalar_one_or_none()

        if not project_id_int:
            session_id = request.path_params.get("session_id")
            if session_id:
                from sqlalchemy import select

                from backend.database.model import AIAddSessionModel
                stmt = select(AIAddSessionModel.project_id).where(AIAddSessionModel.session_id == session_id)
                res = await session.execute(stmt)
                project_id_int = res.scalar_one_or_none()

        if not project_id_int:
            choice_group_id = request.path_params.get("choice_group_id")
            if choice_group_id:
                try:
                    choice_group_id_int = int(choice_group_id)
                    from sqlalchemy import select

                    from backend.database.model import ChoiceGroupModel
                    stmt = select(ChoiceGroupModel.project_id).where(ChoiceGroupModel.id == choice_group_id_int)
                    res = await session.execute(stmt)
                    project_id_int = res.scalar_one_or_none()
                except ValueError:
                    pass

        if not project_id_int:
            draft_id = request.path_params.get("draft_id")
            if draft_id:
                from sqlalchemy import select

                from backend.database.model import GenerativeDraftModel
                stmt = select(GenerativeDraftModel.project_id).where(GenerativeDraftModel.draft_id == draft_id)
                res = await session.execute(stmt)
                project_id_int = res.scalar_one_or_none()

    async with llm_context_manager(user, session, project_id=project_id_int) as ctx:
        yield ctx
