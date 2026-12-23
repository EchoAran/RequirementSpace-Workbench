"""Shared runtime helpers for MCP capability adapters."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from backend.application.errors import ApplicationError
from backend.mcp.auth import MCPPrincipalContext, MCPToolError

_background_tasks: set[asyncio.Task] = set()


class MCPBackgroundTaskScheduler:
    """Queue background work and spawn it only after the caller commits."""

    def __init__(self) -> None:
        self._pending: list[tuple] = []

    def add_task(self, func, *args, **kwargs) -> None:
        self._pending.append((func, args, kwargs))

    def start(self) -> None:
        pending, self._pending = self._pending, []
        for func, args, kwargs in pending:
            task = asyncio.create_task(func(*args, **kwargs))
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)


@asynccontextmanager
async def llm_context_scope(
    context: MCPPrincipalContext,
    session,
    *,
    project_id: int | None = None,
    require_config: bool = True,
):
    """Resolve the same model credentials and locale context as HTTP requests."""
    from backend.api.modules.auth_account.public import user_llm_context

    try:
        async with user_llm_context(
            session,
            user_id=context.principal.user_id,
            project_id=project_id,
            require_config=require_config,
        ) as llm_context:
            yield llm_context
    except ApplicationError as error:
        detail = str(error.detail)
        raise MCPToolError(
            detail or error.code,
            error.status_code,
            detail or error.code,
        ) from error
